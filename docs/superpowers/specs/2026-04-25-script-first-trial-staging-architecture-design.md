# Script-First Trial Staging Architecture Design

## Goal

Reframe WebArchiver as a script-first archival crawler where reviewed script packages can have full capability, while AI-generated or unconfirmed script packages run through an isolated trial stage before promotion.

## Confirmed Product Direction

WebArchiver should use a **script-first + trust-promotion** architecture.

The platform is intentionally small. It acts as the entry kernel: routing entrypoint, package registry, execution context provider, artifact/database/session/audit/logging infrastructure, version switcher, rollback coordinator, and observability surface.

Script packages are the main capability unit. A reviewed package may own routing, capture, Playwright/browser behavior, POST/GET flows, schema creation, domain-specific persistence, frontier policy, rendering, templates, tests, and helper code. The platform should not force all site behavior into a narrow DSL or platform-owned scheduler.

AI-generated packages start as unconfirmed packages. They can be routed to and trial-run, but their effects stay isolated until human review promotes them. After promotion, they receive the same capability level as manually written and reviewed packages.

## Architecture Principles

### Platform Kernel

The platform owns shared infrastructure and global invariants:

- route/package registry and active-version selection
- execution entrypoints from API, UI, plugin, scheduler, or manual run
- database connection provisioning
- artifact storage provisioning
- workspace, user, session, and audit context
- package trust state and promotion records
- trial quota enforcement and blocked-URL staging
- observability and rollback metadata

The platform should not own domain-specific crawl strategy, render composition, extraction policy, or schema design once a package is trusted.

### Script Package

A package is a domain application, not a small plugin.

A package may contain:

- `router.py`
- capture scripts
- Playwright/browser flows
- render logic
- domain-specific schema and migration code
- domain-specific frontier/discovery policy
- templates and static assets
- tests and sample fixtures
- package-local helper modules

Trusted packages can create and mutate their own database structures through reviewed package code. Platform-owned core tables remain the platform's responsibility.

### Trust Layer

Trust controls when a package receives full authority.

Recommended package lifecycle:

- `draft` — generated or authored but not trialed
- `trial` — routeable for bounded trial execution
- `reviewed` — human-reviewed and ready for promotion
- `active` — trusted and selected for production routing
- `disabled` — no longer selected, retained for rollback/audit
- `rejected` — failed review; trial data may be retained or cleaned up

Trial packages are not permanently sandboxed as weak scripts. Trial is a promotion stage. Once reviewed and active, a package becomes a full-capability execution unit.

## Trial Execution Model

Unconfirmed packages can receive routed URLs while in trial state.

Each package version has a trial quota, such as `max_trial_urls`. The platform allows execution for URLs within that quota and blocks additional URLs that route to the package.

Quota-exhausted URLs are not discarded. They enter a staged blocked state tied to the package version, for example `blocked_trial_quota`. When the package is promoted, those URLs are released for normal processing by the newly active package. If the package is rejected, blocked URLs can fall back to the previous active package, baseline package, or operator-selected handling.

Trial execution should be real enough to verify:

- capture behavior
- parsing behavior
- script-created schema behavior
- render behavior
- discovered URL behavior
- failure modes
- evidence quality

Trial execution must not pollute formal production data.

## Trial Persistence Model

Do not write unconfirmed package results into production tables as normal rows.

PostgreSQL transactions, `ROLLBACK`, savepoints, and temporary tables are useful for short-lived validation, but they are not sufficient for this workflow because trial results must survive long enough for human review and default promotion.

Use committed but isolated staging instead.

### Trial Schema

Each trial run or package version receives an isolated PostgreSQL schema, for example:

```text
trial_pkg_{package_id}_run_{run_id}
```

The execution context for a trial package sets the database `search_path` to the trial schema only. It intentionally does not include a `public` fallback, so writes to tables not present in the trial schema fail instead of silently becoming production rows. The platform's SQLAlchemy execution path also rejects explicit `public.*` writes while a trial schema is bound.

The package may freely create tables and write data inside that schema during trial. The platform records the schema name, package version, run metadata, quota usage, and review state. Script-writable platform tables needed for capture evidence are cloned into the trial schema with trial-local primary-key sequences; platform control-plane lookups such as script selection happen before entering the trial schema.

This isolation prevents normal helper/ORM execution from mutating formal archive tables during trial. It is not a hostile-code sandbox by itself; preventing arbitrary Python from bypassing the platform engine requires a separate worker sandbox or database role strategy.

### Trial Artifacts

Artifact writes from trial packages go to a staging namespace, for example:

```text
trial-artifacts/{package_id}/{run_id}/...
```

Trial artifact metadata should be tied to the trial run and schema. Artifacts are not formal archive evidence until promotion.

### Trial Evidence

The platform keeps enough metadata to review a trial:

- package id/version
- trial run id
- trial schema name
- trial artifact namespace
- routed URLs executed
- successes and failures
- render previews
- discovered URLs
- validation reports
- operator review notes

## Promotion Model

Default promotion behavior is **promote all**.

When a package is reviewed and promoted:

- all trial data is promoted by default
- operators may optionally choose `promote_selected`
- selected or all trial artifacts become formal artifacts
- selected or all trial captures become formal captures
- selected or all discovered URLs become formal queued or discovered URLs
- package-created trial schema objects move into the trusted package schema or are copied into it
- quota-blocked URLs are released for normal execution under the active package

Manual selection is an override, not the default. This preserves useful trial work and avoids refetching after approval.

## Promotion Mechanics

Two promotion strategies are allowed.

### Promote Whole Trial Schema

If all package-created tables should become canonical, the platform can move the trial schema to a package-owned trusted schema or copy its objects there.

Example target:

```text
pkg_{package_id}_v{version}
```

This is best when the trial package created coherent domain-specific tables and the default `promote_all` policy is accepted.

### Promote Selected Data

If the operator chooses selective promotion, the platform copies only selected captures, artifacts, discovered URLs, and package-owned rows into the trusted schema and formal storage namespace.

This is best when some trial outputs are useful but others should be discarded.

## Rejection and Cleanup

If a trial package is rejected:

- blocked URLs can be returned to the previous active package, baseline package, or operator queue
- trial schema can be dropped immediately or retained for audit for a configured retention period
- trial artifact namespace can be deleted immediately or retained for audit for a configured retention period
- package state moves to `rejected`
- review notes record the reason

Rejected trial data does not become production archive evidence.

## Routing Behavior

Route packages remain central.

When a URL routes to an active trusted package, it executes normally and writes formal data.

When a URL routes to a trial package:

- if quota remains, the platform executes it in the trial context
- if quota is exhausted, the URL is blocked/staged rather than dropped
- a successful trial capture returns `trial_captured` evidence but does not update formal URL fields such as `last_success_at` or `last_capture_id`
- trial capture, trial failure, and trial quota blocking do not increment formal domain success/failure counters before promotion
- formal production queries do not see trial outputs unless an operator explicitly asks for trial evidence

This allows AI-generated packages to prove themselves on real routed URLs without corrupting production state.

## Security and Capability Model

The system should not treat all generated code as permanently weak.

Instead:

- unconfirmed AI packages run in trial context with isolated persistence and quota limits
- reviewed packages can receive full capability
- manually authored or manually reviewed packages can be trusted
- promotion records explain who reviewed the package, what trial evidence was reviewed, and what was promoted

Runtime sandboxing may still exist for operational safety, but it is not the core abstraction. The core abstraction is trust promotion plus isolated trial persistence.

## Documentation Updates Needed

The following documentation should be updated after this design is accepted:

- `docs/architecture.md` should describe the platform as an entry kernel and script packages as the authoritative execution unit.
- `docs/requirements-and-framework.md` should replace strong-platform wording with script-first trust-promotion wording.
- `docs/security.md` should replace permanent generated-script restrictions with the trial-to-trusted promotion model.
- `docs/rollout.md` should be renamed or reframed away from extractor-only rollout toward package trust promotion.
- `docs/crawler-engine.md` should clarify that platform scheduler/frontier features are shared infrastructure, not the only allowed crawl policy.
- route package docs should be promoted from follow-up feature to central architecture.

## Non-Goals

This design does not implement:

- a DSL-first or manifest-first execution model
- permanent sandboxing for all generated packages
- a platform-owned domain-specific scheduler that overrides trusted package behavior
- code changes
- database migrations
- exact API request/response schemas

Those belong in later implementation plans.

## Open Questions

- Should trial schemas be per run or per package version by default?
- What is the default trial quota for AI-generated packages?
- How long should rejected trial schemas and artifacts be retained?
- Should promotion copy package-created tables or rename whole schemas by default?
- What is the fallback target for quota-blocked URLs when a package is rejected?
