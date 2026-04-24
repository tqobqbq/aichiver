# Governance / Trust Control Plane MVP Design

## Goal

Define the first implementation slice of WebArchiver’s governance and trust control plane so that trial recording, review, DDL gate checks, rollback, and trust-state queries move from scattered workflow code into one platform-owned service boundary.

This design intentionally does **not** build the final approval-ledger schema, full capability-policy system, or compiled-spec promotion pipeline. Instead, it creates a minimal `GovernanceService` that consolidates the current trial/review/DDL-gate behavior without changing the current database schema or API route surfaces.

## Scope

This design covers one bounded sub-project:

- a new `GovernanceService` service layer
- consolidation of existing trial/review/DDL-gate logic behind that service
- a minimal rollback action that downgrades trust state without deleting history
- a trust-state query surface
- `ScriptContext` delegation to the new service

This design explicitly does **not** include:

- new database tables
- changes to existing API routes in this phase
- a new capability-type system
- an explicit approval ledger
- a full trust state machine beyond current status values
- automatic policy inference
- the Phase 2 compiled-spec promotion workflow

## Confirmed Constraints

The user explicitly confirmed:

- Milestone 2 should focus on **consolidating existing mechanisms**, not introducing a new capability-type system yet
- this phase should **not change the database schema**
- this phase should **not change API routes yet**; routes can continue calling current helpers until a later phase
- rollback should be **minimal**: downgrade trust state by switching the active script state back to `TRIAL`, without building a multi-version rollback chain
- the immediate problem is architectural sprawl: trial/review/DDL-gate logic is scattered and should become a reusable platform service

## Current State Summary

Today WebArchiver already has governance-related behavior, but it is split across multiple locations:

- `src/webarchiver/script_helpers.py`
  - `record_script_trial()`
  - `count_successful_validated_trials()`
  - `recent_script_trials()`
  - `meets_trial_gate()`
  - `can_enable_real_ddl()`
  - `get_script_trial_summary()`
  - `review_script()`
- `src/webarchiver/script_context.py`
  - thin delegation methods such as `record_trial()`, `trial_summary()`, and `can_enable_real_ddl()`
- `src/webarchiver/api/routes_scripts.py`
  - direct helper usage for review, trial summary, trial batch, and enable-ddl operations
- `src/webarchiver/api/routes_review_dashboard.py`
  - direct helper usage for the review dashboard

The database already contains governance seeds:

- `CrawlerScript.status`
- `CrawlerScript.reviewed_at`
- `CrawlerScript.review_note`
- `ScriptTrial` records with success and self-validation fields

The current DDL gate is also already defined:

- at least 10 successful validated trials
- human review metadata recorded on the script row

This is a useful starting point, but it leaves trust decisions embedded inside helper functions and workflow routes rather than exposing a clear platform-owned control plane.

## Recommended Approach

Introduce a **minimal GovernanceService** that becomes the single service-layer owner of:

- trial recording
- trial summary and trust-state queries
- human review actions
- DDL gate checks
- minimal rollback

This service should wrap the current logic with as little behavioral change as possible.

This approach was chosen because it improves architecture immediately without forcing new tables, new API surfaces, or a premature capability lattice before the current trust model is even centralized.

## Architecture

### Governance Service Boundary

Add a new platform-owned service boundary named `GovernanceService`.

This service is the only new architectural seam in Milestone 2.

It should become the single internal entry point for trust-governance behavior.

### What GovernanceService owns

`GovernanceService` is responsible for:

- recording a script trial result
- summarizing trial status for one script
- executing human review
- checking whether DDL can be enabled
- exposing a normalized trust-state snapshot
- performing minimal rollback to `TRIAL`

### What GovernanceService does not own

`GovernanceService` must **not** own:

- script generation
- script loading or execution
- capture or artifact lookup
- render behavior
- frontier or scheduler policy
- future capability-type definitions in this phase
- API route handling

This keeps the service narrowly aligned with the approved phase scope.

## Core Service Interface

The recommended service surface is:

```python
class GovernanceService:
    def record_trial(
        self,
        db,
        script_id: int,
        *,
        capture_kind: str,
        capture_id: int | None,
        success: bool,
        self_validation_passed: bool,
        validation_report_json: dict | None,
    ) -> object: ...

    def get_trial_summary(self, db, script_id: int) -> dict[str, object]: ...

    def review_script(
        self,
        db,
        script_id: int,
        *,
        review_note: str | None,
        activate: bool,
    ) -> dict[str, object]: ...

    def can_enable_ddl(self, db, script_id: int) -> bool: ...

    def rollback_to_trial(self, db, script_id: int) -> dict[str, object]: ...

    def get_trust_state(self, db, script_id: int) -> dict[str, object]: ...
```

## Method Semantics

### `record_trial(...)`

Purpose:

- record one trial result for a script
- preserve the existing `ScriptTrial` record behavior

Behavior:

- inserts one `ScriptTrial`
- does not change script status directly
- leaves all promotion or rollback decisions to explicit higher-level actions

### `get_trial_summary(...)`

Purpose:

- return the current trial summary for one script
- remain behaviorally equivalent to the current helper summary

Behavior:

- returns reviewed state, note, trial counts, threshold, eligibility, and recent trials
- serves as the main read model for current trust status in this phase

### `review_script(...)`

Purpose:

- perform the human review action for a script

Behavior:

- updates `reviewed_at`
- updates `review_note`
- sets status to `REVIEWED` or `ACTIVE` depending on `activate`
- returns an updated summary/trust-state view

### `can_enable_ddl(...)`

Purpose:

- answer whether the script currently satisfies the DDL gate

Behavior:

- preserves the current rule:
  - successful validated trials >= threshold
  - human review metadata present

### `rollback_to_trial(...)`

Purpose:

- provide the first explicit rollback operation in the governance layer

Behavior:

- downgrades script status from `ACTIVE` or `REVIEWED` back to `TRIAL`
- does not delete any `ScriptTrial`
- does not clear review history
- acts as a trust downgrade, not historical erasure

If the script is already `TRIAL`, it should return the current state without error.

### `get_trust_state(...)`

Purpose:

- expose a normalized, platform-facing trust-state snapshot

Recommended output includes:

- script id
- current script status
- reviewed_at
- review_note
- successful validated trial count
- trial threshold
- can_enable_ddl
- recent trial summary

This is not yet a separate stored object; it is the current governance read model.

## Relationship to Existing Code

### `script_helpers.py`

The current functions there should become the internal implementation basis for `GovernanceService`.

This phase does **not** require deleting them, but it should stop treating them as the public governance interface.

### `ScriptContext`

`ScriptContext` should delegate its trust-related calls to `GovernanceService`.

That means methods like:

- `record_trial()`
- `trial_summary()`
- `can_enable_real_ddl()`

should stop directly importing helper functions and instead call the service.

### API routes

API routes intentionally remain unchanged in this phase.

That means:

- `routes_scripts.py`
- `routes_review_dashboard.py`

may continue using the current helper layer until a later phase explicitly migrates them.

This is a deliberate scope limit, not an omission.

## Rollback Model for Phase 1

Phase 1 uses the smallest rollback model that is still meaningful.

### Supported rollback action

- downgrade one script from `ACTIVE` or `REVIEWED` to `TRIAL`

### Unsupported rollback actions in this phase

- rollback to arbitrary historical versions
- rollback chains
- multi-step rollback history modeling
- deleting or rewriting trial evidence

This keeps rollback aligned with the approved scope: trust downgrade only.

## Error Handling Strategy

The service should normalize a small set of governance failures.

### Script not found

If a target script does not exist:

- raise the existing governance/helper error type already used in this area
- do not silently succeed

### DDL gate not met

If `can_enable_ddl()` is false:

- return `False` from the check
- leave it to callers to reject enable actions as they already do

### Redundant rollback

If `rollback_to_trial()` is called for a script already in `TRIAL`:

- return the current trust state
- do not raise an error

### Invalid transition attempts

If future callers attempt unsupported state changes through this minimal service:

- reject them explicitly
- keep transition handling narrow and predictable in Phase 1

## Testing Strategy

The MVP should be tested as a service-boundary refactor, not as a new workflow product.

### Required test coverage

1. **Trial recording**
   - `record_trial()` writes the expected trial row

2. **Trial summary**
   - `get_trial_summary()` returns correct counts and review metadata

3. **Review action**
   - `review_script()` updates review fields and status as expected

4. **DDL gate check**
   - `can_enable_ddl()` returns false below threshold or without review
   - `can_enable_ddl()` returns true when both conditions are met

5. **Minimal rollback**
   - `rollback_to_trial()` moves `ACTIVE` or `REVIEWED` back to `TRIAL`
   - `rollback_to_trial()` leaves existing trial history intact
   - `rollback_to_trial()` is idempotent for a script already in `TRIAL`

6. **Trust-state query**
   - `get_trust_state()` returns the expected governance snapshot

7. **ScriptContext delegation**
   - trust-related `ScriptContext` methods delegate through `GovernanceService`

### Explicitly deferred tests

This phase does not require:

- API route migration tests
- capability-policy matching tests
- version-chain rollback tests
- approval-ledger persistence tests
- final compiled-spec governance tests

## Why This Design Is Worth Doing

This MVP does **not** exist because the current project lacks any trust model. It exists because the current trust model is fragmented across helpers, contexts, and routes, which makes later governance work harder to extend consistently.

This design gives WebArchiver three benefits at low cost:

1. it centralizes trust-governance behavior behind one service boundary
2. it preserves current behavior and schema while making future extension easier
3. it creates a stable place for later capability-policy, approval-ledger, and promotion work to attach

## Phase 1 Completion Criteria for This Subproject

The Governance / Trust Control Plane MVP is complete when:

- trial, review, DDL-gate checks, rollback, and trust-state reads are available through one service boundary
- `ScriptContext` no longer directly owns trust helper wiring
- rollback exists as an explicit trust downgrade instead of only implicit workflow behavior
- current API behavior can remain intact even though the internal governance boundary has improved
- the team has a clear path to later add approval-ledger, capability-policy, and richer promotion semantics without rediscovering where governance should live

## Deferred to Later Phases

The following remain explicitly outside this design and should be addressed only in later milestones or Phase 2:

- API route migration to `GovernanceService`
- approval-ledger persistence
- capability-type taxonomy and policy matching
- explicit trust state machine beyond current statuses
- multi-version rollback chains
- automatic policy recommendation
- compiled-spec promotion and governance
