# Application Boundary Cutover Design

## Goal

Tighten the phase 2 orchestration boundary so repository-internal code treats
`src/webarchiver/application/` as the default implementation entry point.

The current code already has application-layer implementations for archive
service, script execution, frontier execution, and generated workflow. The
remaining problem is that many tests and compatibility modules still make the
old root-level modules look like the primary API. This change makes the
application layer the visible default without removing the old import paths.

## Scope

This design covers:

- Migrating internal imports and primary unit tests from root-level
  compatibility modules to `webarchiver.application.*`.
- Keeping `webarchiver.service`, `webarchiver.script_service`,
  `webarchiver.frontier_runner`, and `webarchiver.generated_workflow` as
  compatibility surfaces.
- Making compatibility modules thin re-export or subclass facades that do not
  drive new internal composition.
- Preserving API route composition through `webarchiver.api.runtime`.
- Updating architecture and boundary tests so the desired import direction is
  enforced.
- Updating current-state documentation where it describes this boundary.

This design does not cover:

- Retiring `script_routes`.
- Removing `scripts/router.py`.
- Adding a route package manifest.
- Expanding placeholder product APIs such as `sites`, `sessions`, or
  `crawl-jobs`.
- Removing the root-level compatibility import paths.

## Current State

The target boundary is already documented:

- New orchestration belongs in `src/webarchiver/application/`.
- HTTP route modules should share service instances from
  `src/webarchiver/api/runtime.py`.
- Root-level modules such as `service.py`, `script_service.py`,
  `frontier_runner.py`, and `generated_workflow.py` are compatibility facades.

The code is partially aligned:

- `ArchiveService`, `ScriptExecutionService`, `FrontierRunner`, and
  `GeneratedScriptWorkflow` have application-layer implementations.
- API routes already import shared objects from `webarchiver.api.runtime`.
- Some root-level modules still instantiate other root-level compatibility
  classes as defaults.
- Many unit tests still import the old root-level modules as the primary test
  subject.

This makes the old import paths continue to dominate the repository reading
experience even though the target implementation boundary has moved.

## Recommended Approach

Use the more aggressive internal cutover:

1. Move repository-internal primary imports and tests to
   `webarchiver.application.*`.
2. Keep root-level modules for backward-compatible imports.
3. Make compatibility modules delegate directly to application-layer
   implementations and low-level dependencies, not to each other as primary
   composition points.
4. Add boundary tests that make this import direction explicit.

This approach is more disruptive than only thinning facades, but it better
matches the phase 2 implementation-plan goal. It also avoids the higher-risk
step of deleting public compatibility paths.

## Architecture

### Application Layer

The application layer is the canonical implementation layer for orchestration:

- `webarchiver.application.archive_service.ArchiveService`
- `webarchiver.application.script_execution.ScriptExecutionService`
- `webarchiver.application.frontier.FrontierRunner`
- `webarchiver.application.generated_workflow.GeneratedScriptWorkflow`

Tests that validate orchestration behavior should import these classes
directly unless the test is explicitly verifying legacy compatibility.

### API Runtime

HTTP route modules keep importing shared service instances from
`webarchiver.api.runtime`.

The runtime module may instantiate application-layer classes directly. Route
modules should not instantiate orchestration services themselves.

### Root-Level Compatibility

The root-level modules remain importable:

- `webarchiver.service`
- `webarchiver.script_service`
- `webarchiver.frontier_runner`
- `webarchiver.generated_workflow`

They are compatibility surfaces. Their job is to preserve old imports and any
legacy constructor injection shapes that tests or downstream callers still use.
They should not become the default path for new repository code.

Compatibility-specific tests should remain, but their names and assertions
should make it clear that they cover legacy import behavior.

## Data Flow

The normal routed execution flow stays unchanged:

1. API route receives a request.
2. Route calls the shared object from `webarchiver.api.runtime`.
3. Runtime object delegates to an application-layer orchestration service.
4. Application service selects route package or fallback script path.
5. Script or route package performs capture, persistence, discovery, or render.
6. Application service returns structured result to the API layer.

No database schema or route package selection behavior changes in this work.

## Error Handling

Error behavior should not change.

The implementation must preserve existing exceptions and response shapes for:

- script not found
- trial quota blocked
- trial execution failed
- capture not found
- unsupported route package selection status

Where tests move from root-level imports to application-layer imports, they
should assert the same behavior rather than changing semantics.

## Testing Strategy

The test changes should do three things:

1. Move primary behavior tests for archive service, script execution, frontier
   runner, and generated workflow to application-layer imports.
2. Keep a small compatibility test set proving old root-level imports still
   expose working classes and compatibility aliases.
3. Add or tighten boundary tests that verify:
   - API route modules import shared services from `webarchiver.api.runtime`.
   - Application-layer modules do not import orchestration classes from
     root-level compatibility modules.
   - Root-level compatibility behavior is tested as compatibility, not as the
     main implementation path.

The relevant verification slice should include:

- Application service tests.
- Legacy compatibility import tests.
- API runtime alias tests.
- Existing script execution, frontier runner, service, and generated workflow
  behavior tests after import migration.

## Completion Criteria

This subproject is complete when:

- Repository-internal orchestration tests default to application-layer imports.
- Root-level compatibility tests are explicitly scoped to compatibility.
- No application-layer module imports orchestration classes from root-level
  compatibility modules.
- API route modules still share objects from `webarchiver.api.runtime`.
- Existing behavior tests pass for archive service, script execution, frontier
  runner, generated workflow, and API runtime aliasing.
- Documentation no longer describes the root-level orchestration modules as
  equally primary implementation locations.

## Deferred Work

The following remain separate decisions:

- Whether `script_routes` becomes a compatibility bridge or is retired.
- Whether route packages get an explicit manifest.
- Whether placeholder API surfaces become real product features.
- Whether root-level compatibility import paths eventually emit deprecation
  warnings or are removed.
