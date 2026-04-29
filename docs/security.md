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

## AI package safety

Generated packages are not capped at a lower capability level forever. They begin with restricted trust, generate review evidence, and can become trusted packages after successful trial and human review.

### Trial packages

An unconfirmed AI-generated package runs in trial state. It may receive routed URLs up to its trial quota, but normal helper/ORM writes use an isolated trial schema. The trial database context is fail-closed: it does not include a `public` search-path fallback, script-writable platform tables are cloned into the trial schema, and platform SQLAlchemy execution rejects explicit `public.*` writes while trial is bound. Trial runs also record artifact namespace metadata for storage-path isolation work. Trial results are review evidence, not formal production archive state, and trial capture, failure, or quota-blocking outcomes do not update formal URL success/capture fields or formal domain success/failure counters before promotion.

This is an application-level isolation guard for the platform execution path, not a full hostile-code sandbox. Hard isolation for arbitrary Python still requires a separate worker sandbox or restricted database role design.

When quota is exhausted, additional routed URLs are staged with `blocked_trial_quota` instead of being discarded.

### Trusted packages

After human review, a package may be promoted to trusted active state. A trusted package can receive the same capability level as a manually authored and reviewed package.

Promotion records currently capture the reviewed trial run, `review_note`, review timestamp, and `promotion_policy`. This MVP records `promote_all`; selected promotion and reviewer identity fields are reserved for a later phase.

## Trial DB Role Isolation

When `WEBARCHIVER_ENABLE_TRIAL_DB_ROLE_ISOLATION=true`, route-package trial routing and capture execution run in a worker subprocess with `WEBARCHIVER_DATABASE_URL` replaced by `WEBARCHIVER_TRIAL_DATABASE_URL`.

The trial URL should authenticate as a restricted PostgreSQL role. The control plane still uses the normal database role to create the trial schema, clone script-writable tables, and grant access to `WEBARCHIVER_TRIAL_DB_ROLE_NAME` when that role name is configured. The restricted PostgreSQL role receives `USAGE` and `CREATE` on the assigned trial schema plus table and sequence privileges inside that schema. It must not receive write privileges on `public`.

This mode provides database write isolation for package router/capture code and project database helpers when the trial role is correctly restricted. The parent process does not execute trial package router code in this mode and does not expose child-selected capture IDs, capture kinds, script IDs, or script paths as trial success output. It is not a container sandbox, not a network egress policy, and not an OS-level resource boundary beyond the worker timeout.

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
