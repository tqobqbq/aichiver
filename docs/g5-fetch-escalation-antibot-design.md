# Fetch-Escalation / Anti-Bot Pipeline — Design

> **2026-07-11 取代注**：human handoff tier（capability #6 的人工兜底）、`PendingHumanChallenge`、`/api/handoff/*` 路由与浏览器扩展已随 POST fire-once 重构整体删除（`docs/2026-07-10-get-post-split-and-sweep-frontier-design.md` §5）。升级链路无法通过时以 `blocked` 结果收尾；POST 为 fire-once（只发一次、失败不自动重放）。下文对 handoff 的描述仅作历史保留。

- **Date:** 2026-06-05
- **Status:** Implemented (unit-tested; gaps from the first audit closed — see
  *Resolution* and *Honest limitations* at the end).
- **Scope:** Six requested capabilities delivered as one apex-keyed escalation pipeline:
  (1) cookie reuse, (2) login detection + auto-login, (3) proxy pool with auto-try +
  per-apex assignment, (4) runtime "need Playwright?" detection, (5) Cloudflare
  detection + bypass, (6) captcha auto-solve with human fallback.

## Status Summary

| Target State | Landed Now | Missing / Still To Verify |
|---|---|---|
| Escalation is one apex-keyed pipeline, inert unless configured | Capture orchestrator, session/proxy/login/challenge models, detector tests, handoff server routes, fallback metadata, and opt-in live smoke for requests, Playwright, static site, Cloudflare/captcha/login simulation are present | third-party live targets and provider-backed solvers still need operator validation |
| Solver adapters are pluggable and default-off | Cloudflare/captcha settings, registry/status output, and handoff fallback exist; unavailable solvers do not change default flow | provider-backed solvers still need operator validation on real targets |
| Credentials and proxies are operator-visible without leaking secrets | encrypted credential settings, proxy health fields, readiness status output, sanitized output patterns, and Operator Dashboard runtime/security surfacing exist | third-party proxy pools and provider-backed credentials still need operator validation on real targets |

## Context

WebArchiver can only fetch the "easy" web today. The capture layer is minimal:
`fetch_url()` (httpx, **a fresh client per call → cookies dropped every fetch**),
`capture_with_playwright()`, and a proxy that the **caller must pass in by hand**
(`proxy_url` in the API body / CLI). There is **no** cookie store, **no** login
handling (`auth/` is empty), **no** proxy pool, **no** runtime browser-escalation
(the policy exists but is advisory-only), and **no** Cloudflare/captcha awareness.

We want six capabilities so the crawler can reach gated/protected pages and keep
going. These are **not six subsystems** — they are **one escalation pipeline keyed by
apex domain**: resolve a session (cookies + proxy + auth) → attempt → inspect the
result → escalate down a ladder → remember what was learned per apex.

**Locked decisions:** build all six now; Cloudflare/captcha solvers are **pluggable
adapters, OFF by default** (Playwright best-effort is the default path); human handoff =
a **pending-challenge queue + a companion browser extension** that auto-opens the parked
URL in a human's real browser and auto-posts the solved cookies back to resume the crawl;
auto-login submits a form using **per-apex credentials stored encrypted (Fernet) in the DB**.

**Mandate fit:** the whole pipeline is gated by `escalation_enabled` (and each
adapter/pool by its own flag), so it is **inert until configured** — no behavior change
for existing flows, respecting the 2026-05 simplification mandate.

## Architecture: one insertion point

Every routed script normalizes GET and POST inputs into one
`ScriptRequestSpec`. `ScriptBase.request_transport(spec)` is the sole transport
extension point; generated and requests-baseline scripts inherit the platform HTTP
implementation, while the Playwright baseline overrides that same typed contract and
rejects non-GET requests. Every capture path therefore enters the same provider pipeline:

```
script.capture_url
  └ request_spec(url, **capture_options)
     └ fetch_request(spec, db=ctx.db)
        └ CaptureOrchestrator.capture(spec, requests_transport=self.request_transport, db=ctx.db)
        ├ load ApexSession (cookies, sticky proxy, UA, learned flags) on the caller's session
        ├ pick/rotate proxy + bind cookies/UA via use_capture_session(...)
        ├ run escalation LADDER (tiers below)
        ├ persist learned state + cookies to ApexSession   # best-effort, wrapped
        └ return CaptureResult (tagged 'blocked'/'pending_human' in metadata when escalated)
  └ save_data / discover_urls / record_trial                    # unchanged
```

- Engages only for a real SQLAlchemy `Session` (`isinstance` gate) and when
  `escalation_enabled`; otherwise the orchestrator performs exactly one call to the
  typed requests transport. Trial-schema execution also takes this single-fetch path.
- Apex-session learning runs on the **caller's** session; the bookkeeping tail is wrapped
  best-effort so it never loses a capture (it is not rollback-isolated — accepted, since
  learning is idempotent and re-derived next capture; see *Resolution* #2).
- A transport/proxy error cools the proxy and fails over; with none left it re-raises
  (never an unproxied retry).

## Data model (`db/models.py`)

The repo uses squashed `0099_final_schema` (`Base.metadata.create_all` from the
models) as its full-schema baseline. This design's new tables are therefore built
by the models/0099 path. The repository later added the narrowly scoped
`0100_drop_crawl_plans_due_index` revision so already-deployed 0099 databases can
physically remove that unrelated index; it does not change this design's table
layout. Apex count ≪ URL count, so per-apex rows are cheap; **no new per-URL tables**.

- **`ApexSession`** (1/apex): `apex_domain_id` FK·unique, `cookies_json` JSONB (one
  jar per apex in **Playwright `storage_state` shape** so httpx + Playwright share it),
  `sticky_proxy_id` FK, `auth_state` (`unknown|anonymous|logged_in|login_failed`),
  `tier_floor` (`requests|browser`, sticky), `flags_json`
  (`behind_cloudflare,requires_login,needs_browser,captcha_provider,consecutive_block`).
- **`ApexCredential`** (TimestampMixin+SoftDelete): `apex_domain_id`, `login_url`,
  `login_kind` (`form_post|browser`), form-field selectors, `username_enc`/`secret_enc`
  (**Fernet ciphertext, never plaintext**), `success_markers_json`.
- **`ProxyEndpoint`**: `proxy_url` (secret — never logged), `enabled`, `weight`,
  `health` (`unknown|healthy|degraded|dead`), success/failure counts, `cooldown_until`.
- **`PendingHumanChallenge`**: `url_id`, `apex_domain_id`, `challenge_kind`
  (`cloudflare|turnstile|recaptcha|hcaptcha|login|unknown`), `status`
  (`pending|claimed|solved|expired`), `claim_token`, `expires_at`, `final_url`, `detail_json`.
- **`CaptureStatus`** enum (`db/enums.py`): add `BLOCKED`, `CHALLENGED`, `PENDING_HUMAN`.
- **`settings.py`** (escalation on by default; solver/proxy/handoff features inert until configured): `escalation_enabled=True`, `escalation_max_tiers=4`,
  `proxy_pool_enabled=False`, `flaresolverr_endpoint=None`, `twocaptcha_api_key=None`,
  `capsolver_api_key=None`, `human_handoff_token=None`, `credential_encryption_key=None`.

## The escalation ladder (deterministic, bounded loop — no recursion)

Pure detection fns + a driver capped at `escalation_max_tiers`. Tiers in order:

0. **requests** — `fetch_url(url, cookies=jar)` with sticky proxy.
1. **browser** — `capture_with_playwright(url, storage_state=jar)`; entered on
   needs-browser / interactive-CF signals **or** sticky `tier_floor=browser`.
2. **cloudflare_adapter** — only if `behind_cloudflare` **and** a CF adapter is configured.
3. **captcha_adapter** — only if captcha detected **and** a solver is configured.
4. **login** (interleaved) — logged-out detected at any tier + creds exist → run login, retry that tier once.
5. **pending_human** (terminal) — park to `PendingHumanChallenge`, return sentinel.

Detection (`capture/escalation/detect.py`, case-insensitive over first N KB + lowercased headers):
- `detect_cloudflare` — `server: cloudflare`, `cf-mitigated`, challenge **cookies**
  (`__cf_chl*`/`cf_chl_*`); 403/429/503 + body `just a moment`/`cf-chl`/`challenge-platform`/
  `attention required`. `cf-ray` is intentionally NOT a signal (it is on every
  Cloudflare-fronted response, so it would false-positive on normal pages); `cf_clearance`
  means already cleared, not a challenge.
- `detect_captcha` — `g-recaptcha`/`recaptcha/api.js`, `h-captcha`/`hcaptcha.com`,
  `cf-turnstile`/`challenges.cloudflare.com/turnstile`; returns `{kind, sitekey}`.
- `detect_login_required` — 401; login-ish `final_url`/query; a login form (password field
  paired with a username/login/email field **or** a sign-in phrase — a lone password field,
  e.g. change-password, does not trigger); and 403 as a last-resort signal. Sticky
  `requires_login` is combined in the orchestrator (gated by `auth_state != logged_in`) so
  a learned login requirement proactively drives a login attempt.
- `detect_needs_browser` — empty 200 / JS-required marker / `<noscript>`+tiny DOM, **gated to
  HTML responses** (a short JSON/JS 200 is not an empty shell); **wires the existing advisory
  policy into runtime** via `script_runtime/capabilities.decide_browser_escalation`.

**Sticky learning** persisted to `ApexSession` (`tier_floor`, `flags`) so the next
crawl skips wasted tiers. **Decay**: K clean requests-tier successes reset
`consecutive_block` and lower `tier_floor` back to `requests` (no permanent escalation
from a transient block).

**Reuse frontier retry, don't reinvent it:** a non-success escalation returns a
sentinel; `run_next` maps it onto the **existing** failure/parked recording,
which drives the projected `retry`/`revisit` statuses. Human resolution
re-queues by flipping `Url.state="queued"`.

## Cookies / proxy / login mechanics

- **httpx**: add optional `cookies: httpx.Cookies | None = None` to `fetch_url`
  (default `None` = today). Orchestrator passes the apex jar and reads Set-Cookie back.
- **Playwright**: add optional `storage_state: dict | None = None` to
  `capture_with_playwright` → `browser.new_context(storage_state=...)`; read back
  `context.storage_state()`. `capture/escalation/session.py` does the jar↔json↔storage_state conversions.
- **Proxy pool** (`capture/escalation/proxy_pool.py`): sticky per-apex selection,
  rotate on failure, skip dead/cooldown, weighted choice; updates health/cooldown.
  The proxy actually used is stamped into `CaptureResult.metadata["proxy_endpoint_id"]`
  and persisted on the capture row (`get_captures.proxy_endpoint_id` /
  `post_captures.proxy_endpoint_id`, NULL = no proxy).
- **Login** (`capture/escalation/login.py`): `form_post` (httpx POST with the apex jar
  → session cookie persists) or `browser` (Playwright fill+submit, read storage_state);
  verify via `success_markers_json`; set `auth_state`. Creds via
  `capture/escalation/crypto.py` (Fernet; key = `credential_encryption_key` if set,
  else derived from `secret_key` for hermetic tests).

## Adapters — pluggable, OFF by default (`capture/escalation/adapters/`)

`Protocol`s `CloudflareSolver`/`CaptchaSolver` returning `SolveOutcome(solved, cookies, token)`.
`noop.py` always returns `solved=False` (**default; used in all tests; no network, no deps**).
`flaresolverr.py`/`twocaptcha.py`/`capsolver.py` are **config-gated stubs** that import
httpx lazily inside `solve()` and are constructed only when their key/endpoint setting is
set. `registry.py` returns the configured adapter or the noop; the ladder enters tiers
2/3 **only** when a real adapter is returned — so no external calls ever happen in tests.

## Human handoff + browser extension

Server: queue table + new router `api/routes_human_handoff.py` (prefix `/api/handoff`,
registered in `api/app.py` alongside the others), bearer-token auth via
`human_handoff_token` (`hmac.compare_digest`). **Poll-based** (restart-robust; `expires_at`
reclaims abandoned claims):
- `GET /api/handoff/next` → atomically claim oldest `pending` (set `claimed`,
  `claim_token`, `expires_at`); return `{challenge_id,url,final_url,challenge_kind,claim_token}` or 204.
- `POST /api/handoff/{id}/cookies` → validate token, **merge cookies into
  `ApexSession.cookies_json`**, update `auth_state`/clear `behind_cloudflare`, mark
  `solved`, **re-queue** the URL (`url.state="queued"`, `escalation/handoff.py`). Resume = next `run_next`.
- `GET /api/handoff/pending` → operator/debug list (token-gated).

Companion extension `extension/` (manifest v3 — server side is the focus, extension is thin):
`background.js` polls `/next` on an alarm → on a claim **auto-opens the URL in a tab**;
`content.js` watches that tab for challenge-cleared (turnstile/recaptcha success,
redirect, expected marker) → tells background; background `chrome.cookies.getAll` →
**auto-POSTs cookies to `/cookies`** with the bearer token → closes the tab. `popup`/`options`
hold API base + token in `chrome.storage.local`. This is exactly the "auto-open, human
solves, cookies auto-return, crawl resumes" flow requested.

## Files (as built)

**Package `src/webarchiver/capture/escalation/`**: `orchestrator.py` (the ladder),
`detect.py`, `session.py` (apex session state + cookie helpers), `proxy_pool.py`,
`login.py`, `credentials.py` (Fernet + repo), `captcha.py` (token injection),
`handoff.py` (queue ops), `adapters.py` (solver protocols + noop + FlareSolverr/
2Captcha/CapSolver + registry, all in one module).

**Modified**: `scripts/system/baseline_script_base.py` (`fetch()` delegation +
capture-status mapping); `capture/requests_capture.py` (`cookies`/`proxy`/`user_agent`
params + cookie read-back); `capture/playwright_capture.py` (`storage_state`/`proxy`/
`user_agent` + read-back); `capture/proxy_context.py` (`use_capture_session` binds
proxy+cookies+storage_state+UA); `db/models.py` (+4 tables, `ApexSession.user_agent`);
`db/enums.py` (+3 statuses); `settings.py`; `application/frontier.py` (park/blocked
outcomes); `api/app.py`; `pyproject.toml` (pin `cryptography`).

**Added**: `api/routes_human_handoff.py`; `extension/` (manifest v3 companion).

## Build sequence (TDD; no commits unless asked)

1. Models + enums + migration + settings + `crypto.py` → `test_escalation_crypto.py`, `test_models_escalation.py`
2. session cookie conversions (`session.py`) + transport jar/storage_state params → `test_escalation_cookies.py`
3. `detect.py` (wraps `decide_browser_escalation`) → `test_escalation_detect.py`
4. Adapters + registry (noop default) → `test_escalation_adapters.py`
5. `proxy_pool.py` + `apex_session.py` → `test_escalation_proxy_pool.py`
6. `login.py` + `credentials.py` → `test_escalation_login.py`
7. escalation ladder (lives inside `orchestrator.py`; no separate ladder.py) + wire `fetch()` → `test_escalation_orchestrator.py`
8. Handoff router + app register + frontier re-queue → `test_human_handoff_api.py`
9. `extension/` companion artifact (manual smoke only)

## Verification

- `make test` stays green at every milestone; new `tests/unit/test_escalation_*.py` +
  `test_human_handoff_api.py` cover detection, ladder transitions, cookie round-trips,
  proxy rotation, **adapter gating (noop → tiers 2/3 never entered, no network)**, login
  + credential encryption round-trip, and the handoff API contract (claim/submit/re-queue).
  **All external services, real proxies, the browser, and the codex LLM are mocked/stubbed.**
- Inert-by-default check: with no new env set, a normal capture performs exactly one
  typed HTTP transport call and does not enter an escalation tier.
- Manual e2e (optional, off by default): set `WEBARCHIVER_escalation_enabled` + a proxy +
  `human_handoff_token`, capture a JS-only page (→ browser escalation) and a captcha page
  (→ pending_human → extension solve → resume).

## Resolution — 2026-06-05

The first audit's open gaps were then closed (or consciously accepted). Status:

1. **Migration — resolved as baseline convention.** `0099`'s `create_all` builds
   the 4 new tables + the enum with all values from the models. The later
   `0100_drop_crawl_plans_due_index` is an unrelated physical index removal for
   existing databases, not a missing migration for these escalation tables.
2. **Transaction isolation — accepted tradeoff.** The orchestrator uses the caller's
   session and the bookkeeping tail is wrapped best-effort (a learning/persist error
   never loses the capture). Apex learning therefore shares the capture transaction; it
   is **not** rollback-isolated. Accepted because learning is idempotent and re-derived
   on the next capture, and sharing the session keeps the design simple and testable.
3. **Captcha token application — implemented.** `capture/escalation/captcha.py`
   `apply_captcha_token` injects a solver token into the standard response field and
   submits via a browser; the orchestrator applies it and absorbs the cleared cookies.
   Best-effort and browser-shaped (not unit-verified against live captchas).
4. **Proxy auto-try within a capture — implemented.** A transport failure cools the
   proxy down and rotates to the next within the bounded ladder; with no proxy left it
   re-raises rather than silently fetching unproxied (no IP leak).
5. **Detection coverage — implemented.** CF challenge cookies + 403 + login
   username/email fields + sticky `requires_login` now covered; `cf-ray` intentionally
   excluded (see above).
6. **Atomic handoff claim — implemented.** `claim_next` uses
   `with_for_update(skip_locked=True)` (row-locked on Postgres; a no-op on the sqlite
   test bind).
7. **Files section — updated** to the real module layout (above).

Also added beyond the original audit: full cookie fidelity (secure/expires/httpOnly +
localStorage origins), CSRF-aware form login (the login page is fetched and hidden
fields scraped before POST), and a per-apex `User-Agent` (pinned from config or the
human-handoff browser) so cleared/login cookies stay valid across tiers.

## Honest limitations (set expectations)

- **Local live smoke exists, but third-party targets are still unverified.** Most escalation
  tests still use mocks/stubs/fakes and sqlite, but the opt-in smoke suite now exercises real
  HTTP fetch, browser launch, and login/challenge flows against a local server. Real external
  sites, proxies, Cloudflare, captcha providers, and loaded extension behavior still need
  operator validation. The control-flow and DB logic are tested; real-world efficacy is only
  partially established.
- **Browser-dependent paths are unit-tested at the orchestration layer only.** Captcha
  token injection (`captcha.py`), browser login, and the Playwright tier are `pragma: no
  cover` — the orchestrator's *use* of them is tested with fakes, the browser code itself is
  not run here.
- **Cloudflare/captcha auto-solve is best-effort.** Headless Playwright will not reliably
  pass managed challenges / Turnstile without a configured external solver. Even with the
  human handoff, `cf_clearance` is bound to UA **and IP**: the UA is now pinned from the
  solver's browser, but if the human solves on a different network than the crawler's proxy,
  the cleared cookie may still be rejected. Login cookies transfer far more reliably.
- **Detection is heuristic.** Marker/header/URL based; it will drift as sites and Cloudflare
  change, and can false-positive/negative. The ladder is bounded and degrades to a human.
- Anti-bot evasion can conflict with site ToS — this pipeline is for the operator's own
  authorized archival use; per-apex enablement keeps it deliberate, not blanket.
