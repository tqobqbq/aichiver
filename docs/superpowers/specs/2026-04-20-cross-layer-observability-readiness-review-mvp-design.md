# Cross-layer Observability and Readiness Review MVP Design

## Goal

Define the first implementation slice of WebArchiver’s Milestone 4 so operators can inspect the scheduler and governance control planes through stable backend diagnostics and determine whether Phase 1 is ready to hand off into Phase 2 specialization work.

This design intentionally does **not** build a final operator dashboard, final observability stack, or any Phase 2 DSL/spec/compiler implementation. Instead, it adds a minimal readiness aggregation surface on top of the existing Phase 1 APIs and services, preserves the current detailed diagnostic routes, and returns a soft readiness conclusion with human-readable reasons.

## Scope

This design covers one bounded sub-project:

- a new read-only readiness aggregation route
- a lightweight service layer that aggregates scheduler and governance readiness signals
- minimal compatibility-preserving enhancements to existing overview/frontier/execution or governance-adjacent routes where needed for better diagnostics
- a soft Phase 2 handoff conclusion model: `ready`, `not_ready`, or `needs_review`
- a documented set of named readiness checks

This design explicitly does **not** include:

- a new operator UI or dashboard page
- metrics pipelines, tracing infrastructure, or alerting integrations
- evidence/render as a first-class deep diagnostic block in this phase
- automatic remediation or mutating control actions
- final Phase 2 route/frontier/extraction/render spec families
- compiler or IR execution work
- a hard pass/fail gate enforced everywhere in the system

## Confirmed Constraints

The user explicitly confirmed:

- the next step after Milestone 3 should be the **extreme-minimal** version of Milestone 4
- this phase should deliver **documentation plus backend diagnostics**, not documentation only and not a dashboard-heavy slice
- the minimum required diagnostic priority is **scheduler + governance**
- the shape should be **both**:
  - preserve and improve existing detailed APIs
  - add a new aggregated readiness summary entry point
- the readiness conclusion should be a **soft outcome**, not a hard enforcement gate
- the soft outcome should return one of:
  - `ready`
  - `not_ready`
  - `needs_review`

## Current State Summary

After Milestones 1, 2, and 3, the project now has the main Phase 1 seams, but the operator-facing diagnostic picture is still fragmented:

- `src/webarchiver/api/routes_overview.py`
  - high-level counts and recent activity
- `src/webarchiver/api/routes_frontier.py`
  - runtime frontier listing and per-item diagnosis
- `src/webarchiver/api/routes_executions.py`
  - recent captures/trials and runtime frontier trace
- `src/webarchiver/api/routes_scripts.py`
  - script summaries, trials, review action, DDL enable action
- `src/webarchiver/api/routes_review_dashboard.py`
  - one-script governance view

This is useful, but it does not yet answer the Milestone 4 question directly:

> Are the scheduler and governance layers observable enough, and are their attachment points stable enough, to begin Phase 2 specialization work?

Today an operator or architect still has to manually combine several endpoints and interpret the result themselves.

## Recommended Approach

Add a **thin readiness aggregation layer** on top of the current APIs and service/data surfaces.

Concretely:

- keep the existing detailed routes as the source of drill-down diagnostics
- add one new read-only route dedicated to cross-layer readiness
- implement the aggregation in a service/helper layer that reads directly from the database and existing service objects rather than calling internal HTTP endpoints
- compute a small set of named checks for scheduler and governance visibility
- derive a soft readiness conclusion plus short reasons from those checks

This approach was chosen because it matches the user’s requested shape: no dashboard, no large observability program, no Phase 2 work yet, but enough structure to make Phase 1 handoff explicit and inspectable.

## Architecture

### Readiness Route Boundary

Add a new read-only route module:

- `src/webarchiver/api/routes_readiness.py`

Recommended route surface:

- `GET /api/readiness`

This route should be the single aggregated Phase 1 readiness entry point.

It should not:

- mutate scheduler state
- trigger captures
- change governance state
- perform rollout or approval actions

It is a diagnostic read model only.

### Readiness Aggregation Service

Add a lightweight internal service/helper boundary that owns the aggregation logic for the route.

Recommended shape:

- a small service in `src/webarchiver/readiness.py`, or
- a similarly narrow module under `src/webarchiver/api/` if the project wants the logic kept close to route serialization

This service should:

- query the current scheduler projection
- query current governance/trial state
- assemble named readiness checks
- compute the soft readiness status
- return a single normalized payload for the route

This service should **not** own:

- detailed frontier execution logic
- governance actions like review or rollback
- evidence interpretation or render logic
- future Phase 2 compilation logic

## Aggregated Payload Shape

The readiness route should return three top-level blocks:

1. `scheduler`
2. `governance`
3. `readiness_summary`

A minimal payload shape is:

```python
{
    "scheduler": {...},
    "governance": {...},
    "readiness_summary": {
        "status": "ready" | "not_ready" | "needs_review",
        "reasons": [str, ...],
        "checks": {
            "scheduler_projection_available": bool,
            "scheduler_domain_budget_visible": bool,
            "governance_trial_surface_available": bool,
            "governance_active_selection_visible": bool,
            "phase2_attachment_points_documented": bool,
        },
    },
}
```

The payload should stay intentionally small and operator-readable.

## Scheduler Readiness Block

The `scheduler` block should summarize the minimum scheduler facts needed for Milestone 4.

Recommended contents:

- frontier item count from runtime projection
- status distribution across projected items, at least for:
  - `queued`
  - `blocked`
  - `retry`
  - `revisit`
- suppression-reason distribution when available
- count of apex domains currently under cooldown
- whether runtime frontier projection succeeds at all
- whether domain budget/cooldown information is visible through the available data surface

A representative structure is:

```python
"scheduler": {
    "frontier_item_count": int,
    "status_counts": {
        "queued": int,
        "blocked": int,
        "retry": int,
        "revisit": int,
    },
    "suppression_counts": {
        "terminal-http": int,
        "non-html-asset": int,
        ...,
    },
    "cooldown_domain_count": int,
    "projection_available": bool,
    "domain_budget_visible": bool,
}
```

This block is not a replacement for `/api/frontier`. It is the readiness summary of scheduler visibility, not the full scheduler drill-down surface.

## Governance Readiness Block

The `governance` block should summarize the minimum trust/governance facts needed for Milestone 4.

Recommended contents:

- total script count
- active script count
- script status distribution, especially:
  - `TRIAL`
  - `REVIEWED`
  - `ACTIVE`
- recent trial totals and basic success/failure summary
- count of scripts currently eligible for DDL enable
- whether trial evidence is visible
- whether active script selection is visible through current state
- whether there are suspicious gray-zone cases, such as active scripts with weak recent trial/review evidence

A representative structure is:

```python
"governance": {
    "script_count": int,
    "active_script_count": int,
    "status_counts": {
        "trial": int,
        "reviewed": int,
        "active": int,
    },
    "recent_trial_summary": {
        "total": int,
        "successful": int,
        "failed": int,
        "validated": int,
    },
    "ddl_ready_script_count": int,
    "trial_surface_available": bool,
    "active_selection_visible": bool,
    "gray_zone_count": int,
}
```

This block is not a replacement for `/api/scripts/{id}/trials` or `/api/review-dashboard/{id}`. It summarizes governance readiness, not full script review detail.

## Readiness Summary Block

`readiness_summary` is the cross-layer output that answers the Milestone 4 question directly.

It should contain:

- `status`
- `reasons`
- `checks`

### Named checks

The initial required checks are:

- `scheduler_projection_available`
  - true when runtime frontier projection can be produced successfully
- `scheduler_domain_budget_visible`
  - true when apex-domain cooldown/budget state is surfaced by the available diagnostics
- `governance_trial_surface_available`
  - true when current trial summaries are inspectable through the platform-owned data surface
- `governance_active_selection_visible`
  - true when operators can tell which scripts are active from stable state
- `phase2_attachment_points_documented`
  - true when the Phase 2 attachment points are documented in the readiness review/spec work

These checks are intentionally narrow. They represent the minimum Milestone 4 gate, not the final observability program.

### Soft conclusion rules

The status should be computed as follows:

#### `not_ready`

Return `not_ready` when one or more critical checks are false, such as:

- frontier projection is unavailable
- domain budget/cooldown visibility is missing
- trial surface visibility is missing
- active selection visibility is missing

#### `needs_review`

Return `needs_review` when the critical checks are present but there are gray-zone conditions that need human judgment, such as:

- active scripts exist but recent governance signals are weak
- the data surface is present but one layer shows unusual ambiguity
- attachment-point documentation exists but a reviewer should confirm it before Phase 2

#### `ready`

Return `ready` when:

- all critical checks pass
- there is no obvious gray-zone condition requiring operator review
- the documented attachment points for later specialization are present

### Human-readable reasons

`reasons` should be short operator-facing strings such as:

- `frontier projection is available`
- `domain cooldown state is visible`
- `active scripts are visible through stable governance state`
- `some active scripts need stronger trial evidence review`
- `phase 2 attachment points are documented`

This list is the explanation layer for the soft conclusion.

## Existing Route Compatibility Strategy

The readiness route should not replace the current detailed routes.

Instead:

- keep `routes_frontier.py` as the detailed scheduler surface
- keep `routes_executions.py` as the detailed recent execution/trial surface
- keep `routes_overview.py` as the broad overview surface
- keep `routes_scripts.py` and `routes_review_dashboard.py` as script/governance drill-down surfaces

This phase may add **small compatibility-preserving fields** to those routes where useful for aggregation or operator understanding, but it should not redesign their purpose.

## Data Flow

The recommended data flow is:

1. `GET /api/readiness` enters the readiness route
2. the route calls the readiness aggregation service
3. the service queries current scheduler projection and governance state directly
4. the service builds `scheduler` and `governance` summary blocks
5. the service evaluates named checks
6. the service computes `status` and `reasons`
7. the route returns the normalized readiness snapshot

In shorthand:

`scheduler/governance current state` -> readiness aggregation -> checks -> soft conclusion -> `/api/readiness`

## Phase 2 Attachment-Point Check

This phase does not implement Phase 2 specialization artifacts.

However, Milestone 4 must still answer whether the system has stable places for later Phase 2 work to attach.

In this MVP, that requirement should be represented by:

- a documented check named `phase2_attachment_points_documented`
- explicit reference in the readiness review/spec to the future attachment points for:
  - route specs
  - frontier specs
  - extraction specs
  - render specs

This check is documentation-backed in this phase, not a dynamic code validator.

## Testing Strategy

The implementation should focus on minimal contract tests.

Required test coverage:

- the readiness route returns the expected top-level structure
- the scheduler block aggregates projected frontier information correctly
- the governance block aggregates script/trial state correctly
- soft conclusion logic returns:
  - `not_ready` when critical checks are missing
  - `needs_review` when gray-zone signals exist
  - `ready` when the minimum readiness conditions are satisfied
- existing route enhancements remain backward-compatible in meaning

This phase does **not** require:

- browser testing
- UI snapshot testing
- load testing
- metrics infrastructure tests

## Non-goals Reaffirmed

To keep the scope aligned with the user’s requested minimum slice, this design must not expand into:

- a readiness dashboard UI
- evidence/render deep diagnostics as a co-equal block
- automated promotion enforcement
- global hard gates for Phase 2 work
- a full observability platform
- Phase 2 DSL/compiler implementation

## Completion Standard

This Milestone 4 MVP is complete when:

- operators can call one aggregated backend route to inspect scheduler and governance readiness
- the route returns a soft readiness conclusion plus human-readable reasons
- the current detailed drill-down APIs remain available
- Phase 1 can answer the Phase 2 handoff question without requiring raw database inspection or script-internal reading
- the project has a documented, explicit readiness interpretation for entering the next specialization phase
