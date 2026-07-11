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

## Script API

Scripts initiate routed work through ordinary functions:

```python
from webarchiver.script_api import (
    capture_routed_url,
    lookup_url,
    render_routed_url,
    submit_url,
)
```

These functions use the runtime bound to the current script execution. They do
not expose a database session or application object. `submit_url` resolves the
target apex, loads `site_packages/<route_script_id>/router.py`, calls the target
script's `receive_url`, and buffers an accepted URL for persistence. Scripts
must not import another numbered crawler directly.

Nested routing is synchronous and returns a typed result. The runtime detects
route cycles and enforces a maximum depth. Nested captures use a database
savepoint, so a child failure does not roll back the parent capture.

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

## Rendering

`render_url` can return HTML or exact resource bytes. Raw images, scripts,
stylesheets, fonts, and other assets preserve their original bytes and content
type by default. HTML is also byte-faithful unless a subclass overrides
`render_html`; `render_raw` can replace non-HTML behavior.
