# Trial Worker DB Role Isolation Design

## Goal

Make route-package trial execution use a separate worker process and a restricted PostgreSQL database role, so unreviewed package code cannot write formal production tables through the project database path before review and promotion.

## Product Direction

WebArchiver remains script-first. Reviewed/manual packages and promoted AI-generated packages may have broad capability. Unconfirmed packages still run real trial executions, but their persistence boundary must be enforced below normal application helpers.

The current application-level trial guard is useful but insufficient as a hard boundary: it sets a fail-closed `search_path`, clones script-writable tables into trial schemas, and blocks explicit `public.*` writes through SQLAlchemy. That does not stop arbitrary in-process Python from using the main process credentials or constructing a separate engine. This design moves trial execution into a worker process that receives restricted trial credentials.

## Scope

This design covers one bounded sub-project:

- route-package trial capture execution
- restricted trial worker database connections
- per-trial-schema grants for the restricted role
- structured trial worker success and failure results
- optional PostgreSQL integration tests for permission enforcement

This design does not include:

- container sandboxing
- network egress policy
- OS-level process resource limits beyond existing worker timeouts
- durable worker job tables
- selected row-level promotion
- artifact namespace migration
- changing trusted/active package capability

## Recommended Approach

Use the existing process worker layer as the execution boundary and add a database role boundary under it.

The FastAPI/control-plane process continues to use `WEBARCHIVER_DATABASE_URL`. It owns route/package lookup, quota claims, trial schema creation, grants, promotion, rejection, and formal metadata.

Trial package routing and capture execution go through `WorkerExecutionService`. The worker subprocess opens its own session using `WEBARCHIVER_TRIAL_DATABASE_URL`, binds the trial schema, resolves the package router, validates that the selected script is in the parent-provided package-local whitelist, and executes the selected script. The restricted trial database user can create and mutate objects only in the assigned trial schema and cannot write `public`.

Trusted active package execution keeps using the normal connection path.

## Configuration

Add settings:

- `trial_database_url: str | None = None`
- `enable_trial_db_role_isolation: bool = False`
- `trial_db_role_name: str | None = None`

Behavior:

- If `enable_trial_db_role_isolation` is false, current application-level trial isolation remains active.
- If it is true, `trial_database_url` is required for trial worker execution.
- If `trial_db_role_name` is present, the control plane grants schema/table/sequence privileges to that role when creating a trial schema.
- If `trial_db_role_name` is absent but `trial_database_url` is configured, worker execution still uses the restricted URL; grant management is considered operator-managed.

The implementation should not create PostgreSQL roles in Alembic migrations. Roles are cluster-level resources and deployment-specific. The application may grant privileges to an existing role when configured.

## Database Permission Model

For each trial schema, the control plane:

- creates the trial schema and cloned tables using the main/control-plane connection
- creates trial-local sequences for cloned table primary keys
- grants `USAGE` and `CREATE` on the trial schema to the trial role
- grants `SELECT`, `INSERT`, `UPDATE`, `DELETE` on all current tables in the trial schema
- grants `USAGE`, `SELECT`, `UPDATE` on all current sequences in the trial schema
- sets default privileges in the trial schema for future tables and sequences created by package code

The control plane does not grant write privileges on `public` to the trial role. Existing production deployments should configure the trial role so it has no inherited broad privileges.

If PostgreSQL permission enforcement is unavailable, the current SQLAlchemy guard still blocks common `public.*` writes through the project engine, but docs and runtime status must not describe that as hard isolation.

## Execution Flow

Trial routed URL execution:

1. Control plane resolves the route package and claims trial quota.
2. Control plane builds a package-local whitelist of registered script paths and IDs without executing package router code.
3. Control plane ensures the trial schema exists and grants are in place.
4. Control plane submits a `TrialCaptureRequest` to `WorkerExecutionService`.
5. Worker subprocess creates a session from `trial_database_url`.
6. Worker binds the trial schema, loads the route-package router, validates the selected script against the package-local whitelist, and executes `capture_url(workspace_id=0, script_id=..., url=...)`.
7. Worker returns a structured `WorkerResult` whose payload is not exposed as trial success output.
8. Control plane translates success into parent-known trial evidence containing status, package ID, and trial run ID.
9. Control plane translates failure into `TrialExecutionError`.
10. Frontier/API paths return trial evidence without mutating formal URL or domain success/failure state.

Active trusted package execution does not use `trial_database_url`.

## Component Changes

### Settings

Add trial isolation settings to `src/webarchiver/settings.py`.

Validation rules:

- `enable_trial_db_role_isolation=True` requires `trial_database_url`.
- worker timeouts remain positive as today.

### DB Session

Add a session factory helper that can create sessions for an explicit database URL.

The normal `SessionLocal()` remains unchanged for control-plane and trusted execution. Trial worker code should not reuse the global engine when hard isolation is enabled.

### Trial Staging

Extend `RoutePackageTrialStaging` with a grant helper:

- `grant_trial_schema_access(db, schema_name, role_name)`

It validates SQL identifiers and emits explicit PostgreSQL grant SQL. It is only called when a role name is configured.

### Worker Contracts

Extend worker contracts with trial capture metadata:

- `TrialCaptureRequest`
- `package_folder_id`
- `script_id_by_path`
- `trial_schema_name`
- `trial_database_url`

The worker request must carry only the data required to route and run package-local trial code. It should not carry the main database URL or child-selected output fields.

### Worker Runtime

Add a trial runtime entrypoint:

- binds `trial_schema_name`
- loads the package router inside the restricted worker process
- validates the selected script path against the parent-provided package-local whitelist
- runs the selected script with the whitelisted `script_id`

### Script Service

Refactor trial execution so the main process builds a package-local script whitelist without executing package router code, then delegates routing and capture to the trial worker path when hard isolation is enabled.

Fallback behavior:

- If hard isolation is disabled, keep the current in-process trial context.
- If hard isolation is enabled and trial worker execution fails, raise `TrialExecutionError`.

## Error Handling

Misconfiguration:

- `enable_trial_db_role_isolation=True` without `trial_database_url` is a configuration error.
- Invalid SQL role or schema identifiers raise `ValueError`.

Worker failure:

- timeout returns a failed worker result and becomes `TrialExecutionError`
- script exception returns a failed worker result and becomes `TrialExecutionError`
- DB permission failure returns a failed worker result and becomes `TrialExecutionError`

Trial failure remains review evidence and does not update formal production URL/domain success or failure state.

## Testing

Unit tests:

- settings validation for trial DB role isolation
- trial staging grant SQL generation
- trial worker service submits trial capture requests to process executor
- trial runtime uses the trial database URL, not the main global session
- script service delegates trial execution to the worker when hard isolation is enabled
- script service preserves current in-process path when hard isolation is disabled
- active package execution does not use trial worker credentials

Optional PostgreSQL integration tests:

- skipped unless `WEBARCHIVER_TEST_POSTGRES_URL` is set
- create a temporary schema and temporary restricted role
- prove the restricted role cannot write `public.urls`
- prove the restricted role can write the assigned trial schema table
- clean up role and schema

## Documentation

Update:

- `docs/security.md`
- `docs/architecture.md`
- `docs/script-authoring.md`
- `docs/operator-quickstart.md`

The docs should distinguish:

- application-level isolation when hard role isolation is disabled
- hard PostgreSQL write isolation when trial DB role isolation is enabled
- remaining non-goals such as container sandboxing and network restrictions

## Open Decisions Resolved

- Use worker process + DB role boundary for this phase.
- Do not create database roles from Alembic migrations.
- Keep trusted package capability broad after promotion.
- Keep render outside the trial worker path.
- Keep PostgreSQL permission tests optional because local unit tests use mocks and SQLite-compatible paths.
