# Fetch-Escalation / Anti-Bot Pipeline — Design

- **Date:** 2026-06-05
- **Status:** Proposed (design; not yet built)
- **Scope:** Six requested capabilities delivered as one apex-keyed escalation pipeline:
  (1) cookie reuse, (2) login detection + auto-login, (3) proxy pool with auto-try +
  per-apex assignment, (4) runtime "need Playwright?" detection, (5) Cloudflare
  detection + bypass, (6) captcha auto-solve with human fallback.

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

Every script (seed, AI-generated, baseline) overrides only `capture_transport()`.
`fetch()` is defined **exactly once** (`scripts/system/baseline_script_base.py:169`)
and never overridden. So we insert the pipeline there — once — and every capture
path (single-URL `capture_url` **and** frontier `run_next`) gets it for free:

```
script.capture_url            # baseline_script_base.py:230 (unchanged)
  └ self.fetch(url)           # MODIFIED: delegate to orchestrator, pass own transport
     └ CaptureOrchestrator.capture(url, requests_transport=self.capture_transport)
        ├ own short DB session; load ApexSession (cookies, sticky proxy, learned flags)
        ├ pick/rotate proxy → use_capture_proxy(picked)        # nested over existing ctx
        ├ run escalation LADDER (tiers below)
        ├ persist learned state + cookies to ApexSession        # best-effort, separate commit
        └ return CaptureResult (or 'blocked'/'pending_human' sentinel)
  └ save_data / discover_urls / record_trial                    # unchanged
```

- Orchestrator uses its **own** short-lived session so apex-session learning never
  rolls back the script's request-scoped transaction (mirrors today's db-free transports).
- `escalation_enabled=False` → `fetch()` calls `self.capture_transport(url)` directly (today's behavior).
- An explicit `proxy_url` from `archive_service` stays a hard override (sticky-proxy skipped).

## Data model (`db/models.py` + migration `0100`)

`create_tables()` is `Base.metadata.create_all` so tests pick these up automatically;
add a matching handwritten `migrations/versions/0100_escalation_pipeline.py`.
Apex count ≪ URL count, so per-apex rows are cheap; **no new per-URL tables**.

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
- **`settings.py`** (all default-off): `escalation_enabled=True`, `escalation_max_tiers=4`,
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
- `detect_cloudflare` — `server: cloudflare`, `cf-mitigated`, `cf-ray`, `__cf_chl*`;
  403/429/503 + body `just a moment`/`cf-chl`/`challenge-platform`/`attention required`.
- `detect_captcha` — `g-recaptcha`/`recaptcha/api.js`, `h-captcha`/`hcaptcha.com`,
  `cf-turnstile`/`challenges.cloudflare.com/turnstile`; returns `{kind, sitekey}`.
- `detect_login_required` — 401/403; `final_url` ~ `/login|/signin|?next=|?redirect=`;
  body `type="password"`/`name="login|username"`/"sign in"; or sticky `requires_login`.
- `detect_needs_browser` — empty 200 / JS-required marker / `<noscript>`+tiny DOM;
  **wires the existing advisory policy into runtime**: builds the `signals` dict and
  calls `script_runtime/capabilities.decide_browser_escalation`, treating
  `decision=="escalate"` as "go browser".

**Sticky learning** persisted to `ApexSession` (`tier_floor`, `flags`) so the next
crawl skips wasted tiers. **Decay**: K clean requests-tier successes reset
`consecutive_block` and lower `tier_floor` back to `requests` (no permanent escalation
from a transient block).

**Reuse frontier retry, don't reinvent it:** a non-success escalation returns a
sentinel; `run_next` maps it onto the **existing** `_record_failure(error_kind=...)`
which already drives `crawl_status` → `retry`/`revisit` + backoff
(`application/frontier.py:252`). Human resolution re-queues by flipping
`TopicFrontierState.crawl_status="retry"`.

## Cookies / proxy / login mechanics

- **httpx**: add optional `cookies: httpx.Cookies | None = None` to `fetch_url`
  (default `None` = today). Orchestrator passes the apex jar and reads Set-Cookie back.
- **Playwright**: add optional `storage_state: dict | None = None` to
  `capture_with_playwright` → `browser.new_context(storage_state=...)`; read back
  `context.storage_state()`. `capture/escalation/cookies.py` does the jar↔json↔storage_state conversions.
- **Proxy pool** (`capture/escalation/proxy_pool.py`): sticky per-apex selection,
  rotate on failure, skip dead/cooldown, weighted choice; updates health/cooldown.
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
  `solved`, **re-queue** the URL (`crawl_status="retry"`). Resume = next `run_next`.
- `GET /api/handoff/pending` → operator/debug list (token-gated).

Companion extension `extension/` (manifest v3 — server side is the focus, extension is thin):
`background.js` polls `/next` on an alarm → on a claim **auto-opens the URL in a tab**;
`content.js` watches that tab for challenge-cleared (turnstile/recaptcha success,
redirect, expected marker) → tells background; background `chrome.cookies.getAll` →
**auto-POSTs cookies to `/cookies`** with the bearer token → closes the tab. `popup`/`options`
hold API base + token in `chrome.storage.local`. This is exactly the "auto-open, human
solves, cookies auto-return, crawl resumes" flow requested.

## Files

**New package `src/webarchiver/capture/escalation/`**: `orchestrator.py`, `ladder.py`,
`detect.py`, `tiers.py`, `cookies.py`, `proxy_pool.py`, `apex_session.py`, `login.py`,
`crypto.py`, `credentials.py`, `adapters/{base,noop,registry,flaresolverr,twocaptcha,capsolver}.py`.

**Modify**: `scripts/system/baseline_script_base.py` (`fetch()` delegation + off-switch);
`capture/requests_capture.py` (`cookies=` param + read-back);
`capture/playwright_capture.py` (`storage_state=` param + read-back);
`db/models.py` (+4 tables); `db/enums.py` (+3 statuses); `settings.py` (new settings);
`api/app.py` (register router); `pyproject.toml` (pin `cryptography`).

**Add**: `api/routes_human_handoff.py`; `migrations/versions/0100_escalation_pipeline.py`; `extension/` (manifest v3 companion).

## Build sequence (TDD; no commits unless asked)

1. Models + enums + migration + settings + `crypto.py` → `test_escalation_crypto.py`, `test_models_escalation.py`
2. `cookies.py` + transport jar/storage_state params → `test_escalation_cookies.py`
3. `detect.py` (wraps `decide_browser_escalation`) → `test_escalation_detect.py`
4. Adapters + registry (noop default) → `test_escalation_adapters.py`
5. `proxy_pool.py` + `apex_session.py` → `test_escalation_proxy_pool.py`
6. `login.py` + `credentials.py` → `test_escalation_login.py`
7. `ladder.py` + `orchestrator.py` + wire `fetch()` → `test_escalation_ladder.py`, `test_escalation_orchestrator.py`
8. Handoff router + app register + frontier re-queue → `test_human_handoff_api.py`
9. `extension/` companion artifact (manual smoke only)

## Verification

- `make test` stays green at every milestone; new `tests/unit/test_escalation_*.py` +
  `test_human_handoff_api.py` cover detection, ladder transitions, cookie round-trips,
  proxy rotation, **adapter gating (noop → tiers 2/3 never entered, no network)**, login
  + credential encryption round-trip, and the handoff API contract (claim/submit/re-queue).
  **All external services, real proxies, the browser, and the codex LLM are mocked/stubbed.**
- Inert-by-default check: with no new env set, a normal capture must behave exactly as
  today (assert `fetch()` falls through to `capture_transport`).
- Manual e2e (optional, off by default): set `WEBARCHIVER_escalation_enabled` + a proxy +
  `human_handoff_token`, capture a JS-only page (→ browser escalation) and a captcha page
  (→ pending_human → extension solve → resume).

## Honest limitations (set expectations)

- "Cloudflare bypass" and "captcha auto-solve" are **best-effort**: headless Playwright
  will **not** reliably pass managed challenges / Turnstile without a paid solver. That is
  precisely why the solver adapters and the human-handoff path exist. Default behavior
  detects-and-escalates; it does not promise to defeat every challenge.
- Anti-bot evasion can conflict with site ToS — this pipeline is for the operator's own
  authorized archival use; per-apex enablement keeps it deliberate, not blanket.
