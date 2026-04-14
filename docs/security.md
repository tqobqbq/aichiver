# Security, Permissions, and Compliance

## Authentication

v1 uses local password-based user authentication.

Automation uses tokens for:
- API access
- browser plugin access

## User levels

- `viewer` — read-only access to results
- `operator` — create sites and submit crawl work
- `analyst` — use AI analysis and extractor workflows
- `manager` — manage workspace policies and other high-risk workspace operations
- `admin` — system-level administration

## High-risk operations

By default only `manager` and `admin` may perform:
- session import or session policy modification
- domain allowlist / denylist changes
- extractor activation policy or rollout policy changes
- destructive delete operations when such flows are later expanded
- retention/policy changes when introduced later

## Session reuse model

Authenticated session reuse must follow these rules:
- imported materials are encrypted at rest
- every session record is tied to one user and one workspace
- allowed domains/subdomains are explicitly user-controlled
- reuse outside the allowlist is blocked
- sessions are revocable and expirable
- session access is auditable

## Multi-user boundary

Inside a workspace:
- sites, crawl jobs, and results are shared
- session credentials, sensitive tokens, and certain risky actions remain user-scoped or privileged

## AI extractor safety

Generated extractor code must be treated as untrusted.

Required controls:
- AST/static validation before any execution
- sandboxed runtime
- no network or file I/O
- no subprocesses
- no dynamic imports or eval-like behavior
- CPU/time/resource limits
- failures cannot break the main crawl/archive flow

## Compliance controls

v1 includes:
- `robots.txt` handling
- crawl rate limits
- domain allowlists / denylists
- audit logs for sensitive actions

## Data deletion

v1 supports both:
- soft delete for recoverable workflows
- hard delete for sensitive/regulated data removal

Default behavior should prefer soft delete except where hard deletion is explicitly required.
