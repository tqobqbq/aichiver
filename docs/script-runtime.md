# Script Runtime

Routed crawlers subclass `scripts.system.script_base.ScriptBase`. The base has
three independent public operations and an optional dispatcher:

```python
receive_url(url, ...)   # admission decision
capture_url(script_id, url, ...)
render_url(url, ...)    # HTML or byte-faithful resource response
run(action, url, ...)   # optional, fully overridable dispatcher
```

Each operation is a complete default implementation. Scripts may override the
whole operation or only a narrow hook such as `request_transport`,
`capture_providers`, `decide_capture`, `render_html`, or `render_raw`.

HTML link discovery is source-page work and has its own layered hooks:

```python
extract_url_candidates(context)              # HTML -> structured candidates
evaluate_url_candidate(candidate, context)   # one candidate + page/DOM evidence
discover_urls(ctx, url, capture_result, ...)  # orchestration + batch admission
```

`HtmlDiscoveryContext` exposes the source URL, raw HTML, a lazily parsed
`document`, source-page topic score, topic profile, and URL policy. Each
`UrlCandidate` carries the local evidence: raw attribute value, DOM-extracted
anchor text, surrounding text, bounded DOM context, and source selector. `title`,
`aria-*`, host, path, and query text are not topic evidence. A site
script normally overrides `evaluate_url_candidate`, calls `super()`, then
rejects or adjusts the returned candidate. It can override
`extract_url_candidates` when the site has nonstandard link markup.

Page text uses a static structural rule: `head/script/style/noscript/template`
and their descendants contribute no text. The extractor deliberately does not
evaluate CSS, `hidden`, `aria-hidden`, or computed style; an `<a>` carrying those
attributes behaves like any other anchor. This is the complete product contract,
not an approximation to a future rendered-visibility filter.

This source-side evaluation is deliberately separate from `receive_url`.
`receive_url` belongs to the target routed script and answers whether an
externally submitted URL is owned/accepted by that route; it has no source
HTML context. Page-global canonical dedup (after evaluation, retaining the
strongest HTML occurrence), probabilistic bands, quotas, domain gates,
persistence, and fast-feedback selection remain in `discover_urls`, because
those decisions require the complete candidate set rather than one link at a
time.

## Script API

Scripts initiate routed work through ordinary functions:

```python
from webarchiver.script_api import (
    FetchResponse,
    capture_routed_url,
    fetch_http,
    fetch_playwright,
    lookup_url,
    network_gateway,
    plan_progress,
    require_rate_limit,
    reserve_rate_limit,
    render_routed_url,
    store_artifact,
    submit_url,
)
```

These functions use the runtime bound to the current script execution. They do
not expose a database session or application object. `submit_url` resolves the
target apex, loads `site_packages/<route_script_id>/router.py`, calls the target
script's `receive_url`, and buffers an accepted URL for persistence. Scripts
must not import another numbered crawler directly.

`network_gateway()` is an optional platform-managed network client.
`fetch_http` performs one plain HTTP GET or POST, while
`fetch_playwright` explicitly renders one GET in Playwright. Both return the
same `FetchResponse`: `body` is always `bytes`, while
`status_code`, `content_type`, and normalized `cookies` expose the common response
metadata without publishing the full header map. They use an active plan's
slice budget and are sent only after the PostgreSQL-coordinated global per-apex
limiter admits them. A rate-limit policy is a group of AND-ed
`(duration_seconds, capacity)` windows. Pass `rate_limit_windows=...` directly
to a fetch helper to tighten an existing duration or add another window
atomically; the platform default remains a mandatory floor. Do not manually
reserve before a gateway fetch, because that would charge the request twice.
`reserve_rate_limit(url, windows=..., cost=...)` is the explicit tool for a
direct third-party network client.
When `cost` is omitted, the active API uses the same pre-send URL classification
as passive capture: document/HTML or unknown intent costs 10, while a known
non-document costs 1. An explicit positive integer overrides that classification.
A cost larger than any selected window capacity is invalid and raises
`ValueError`, because waiting cannot make such a request admissible. The helpers
and limiter do not create apex, URL, capture, artifact, or escalation-learning
rows.
Use `require_rate_limit(decision)` immediately after a reservation when the
request is required: a denied decision raises the platform's deferred-plan
signal so prior durable progress is committed and the next slice is scheduled;
do not turn denial into an empty successful result.
The HTTP transport does not auto-escalate to a browser; the Playwright
transport fails if Playwright is unavailable instead of silently becoming an
HTTP fetch. `store_artifact` is a separate explicit persistence choice.
Passive routed capture is the one exception: the platform settles exactly one
source-response Capture Artifact and its provenance. It does not create a
derived useful-payload or batch Artifact. Site-AI code may keep complete
`record_json`, JSON/JSONB/TEXT custom-table content (including raw HTML), or call
`store_artifact` for additional objects; the runtime does not impose a semantic
payload restriction or mandatory indirection among those choices.
For rendered HTML, Playwright's `page.content()` is encoded as UTF-8 and the
returned `content_type` is normalized to the same `charset=utf-8`; non-HTML
responses retain their original response bytes and content type.
Scripts are not prohibited from using another network library; those requests
do not receive gateway budget accounting or a platform rate-limit guarantee.
They consume the shared policy only when the script explicitly reserves first.

Passive routed captures use `ScriptBase.rate_limit_windows`. `None` or `()`
keeps the operations default. An explicit tuple may lower the capacity at an
existing duration or add another AND-ed duration; it cannot loosen or disable
the platform floor.

Production active-plan entry points run each slice in a killable subprocess.
The supervisor enforces a wall-clock timeout and an optional no-progress
timeout. Gateway start/completion, successful table/artifact writes, and
explicit `plan_progress()` calls refresh progress; process liveness alone does
not. Plan children, trial workers, API workers, and passive crawl workers
coordinate by canonical apex hostname through the same PostgreSQL table and
database clock. Lock/database/commit uncertainty fails closed before transport.

The three URL choices are intentionally distinct:

- `fetch_http` / `fetch_playwright`: retrieve now, with no `get_urls` row;
- `capture_routed_url`: run the target crawler's routed capture path; the
  default `ScriptBase` implementation creates the capture's URL identity, but
  an overriding script may intentionally store nothing;
- `submit_url`: add the URL to the passive frontier for later processing.

Nested routing is synchronous and returns a typed result. The runtime detects
route cycles and enforces a maximum depth. Nested captures use a database
savepoint, so a child failure does not roll back the parent capture.

Apex-to-package routing reads the committed `ApexDomain.route_script_id` on
every routing decision; it has no TTL cache. Package publication closes a
shared routing gate before replacing files, so external requests wait instead
of observing an uncommitted mix of `manifest.json`, `router.py`, and crawler
registrations. The publishing database Session may read its own version. After
commit/rollback the gate reopens and the next decision loads the selected
router immediately. Loaded old crawler frames are not interrupted. Module
cache identity includes device, inode, mtime, ctime, and size, so an atomic
same-size router replacement is visible while old frames retain their module.

## URL Operation Pool

Accepted URLs enter an execution-scoped operation pool. The pool:

- merges duplicate URL writes;
- provides read-your-writes behavior;
- caches URL reads by TTL, entry count, and byte size;
- flushes by pending row count, byte size, elapsed time, or capture completion;
- performs batched conflict-safe inserts and coalesced updates;
- restores its pending state when a nested capture rolls back.

Merge behavior is explicit: `first_seen_at` keeps the earliest value,
`last_seen_at` keeps the latest value, scores keep their maximum, and
uncertainty keeps the latest value. Capture/artifact rows, routing governance,
credentials, and challenge state bypass this pool and remain strongly
transactional.

Configuration uses the `WEBARCHIVER_SCRIPT_URL_*` settings declared in
`webarchiver.settings.Settings`.

## Capture Reuse

`ScriptBase.decide_capture` reads the URL state before a GET. Successful HTML
and asset captures use separate freshness windows; recent failures use bounded
exponential backoff. A script can override `decide_capture`,
`capture_ttl_seconds`, or `failure_backoff_seconds`, and callers can force a
network request with `force=True`.

When the runtime supplies a `capture_record_writer` (the SiteAI execution
path), GET capture reuse is disabled for that execution. The script performs a
fresh capture and sends its current record view through the writer; an older
capture may not stand in for the record/capture pair being atomically
validated and persisted.

## Rendering

`render_url` can return HTML or exact resource bytes. Raw images, scripts,
stylesheets, fonts, and other assets preserve their original bytes and content
type by default. HTML is also byte-faithful unless a subclass overrides
`render_html`; `render_raw` can replace non-HTML behavior.
