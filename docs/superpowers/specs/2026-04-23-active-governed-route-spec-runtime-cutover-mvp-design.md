# Active-governed Route Spec Runtime Cutover MVP Design

## Goal

Define the first Phase 2 reviewed specialization artifact for WebArchiver so that route resolution stops treating generated Python and implicit router state as the primary runtime object for configured domains.

This MVP introduces an active-governed `route spec` bundle, makes it the primary route-resolution object for configured domains, and keeps capture, render, frontier execution, and script generation on their current downstream paths.

## Scope

This design covers one bounded sub-project:

- a versioned, apex-domain-scoped `RouteSpecBundle` artifact
- a rule model inside the bundle for path and method matching
- a minimal validation boundary for review and activation
- active-governed runtime selection for route resolution
- a thin runtime adapter that converts a matched route-spec rule into the current script selection result
- an explicit compatibility strategy for the current `scripts/router.py` and `ScriptRoute` surfaces
- focused tests proving that runtime route resolution now prefers the governed artifact for configured domains

This design explicitly does **not** include:

- `frontier spec`, `extraction spec`, or `render spec` families
- a site-profile generation pipeline
- a compiler or IR bundle system
- a new review UI or operator console
- a broad generic artifact-governance platform for all future spec families
- a frontier-path cutover or render-path cutover in this phase

## Confirmed Constraints

The user explicitly confirmed:

- the next specialization artifact should start with **`route spec`**
- the minimum success standard should be **runtime cutover**, not artifact-only modeling
- the first cutover target should be **route resolution**
- the first MVP should **not** simultaneously cut over frontier, extraction, or render
- `route spec` should immediately connect to **existing governance / active selection** rather than using a temporary non-governed pointer
- the design should stay minimal and avoid dragging in a larger Phase 2 compiler/generation program
- for architecture analysis in this repo, documentation is the source of truth and unfinished code should only be used as current-state reference

## Current State Summary

The roadmap already says the next major move after the Phase 1 foundations is to shift the primary reviewed object away from generated Python and toward reviewed specialization artifacts such as route, frontier, extraction, and render specs.

Two route-related runtime surfaces exist today:

1. **Generated Python router path**
   - `src/webarchiver/script_service.py`
     - `ScriptExecutionService.execute_url()` calls `resolve_script_for_url(url)`
   - `src/webarchiver/script_loader.py`
     - `resolve_script_for_url()` loads `scripts/router.py` and calls `route_url(url)`
   - `scripts/router.py`
     - uses `DOMAIN_SCRIPT_MAP` plus a default baseline fallback

2. **DB-backed active route surface**
   - `src/webarchiver/db/models.py`
     - `ScriptRoute` stores apex-domain-to-script mappings with `draft` / `active`-like state fields
   - `src/webarchiver/routes/repository.py`
     - `ScriptRouteRepository` manages active route rows
   - `src/webarchiver/routes/resolver.py`
     - `RouteResolver` loads active `ScriptRoute` rows into a cache and resolves by apex domain

However, these two surfaces do **not** yet produce a reviewed specialization artifact with rule-level validation and active-governed runtime ownership:

- the generated Python router remains executable output rather than the primary reviewed object
- the DB-backed `ScriptRoute` model is domain-level and too narrow to represent a real route-spec bundle with path/method rules
- governance Phase 1 intentionally deferred compiled-spec promotion and generic artifact governance, so the project still lacks a bounded reviewed object for specialization work
- the M4 readiness MVP documented Phase 2 attachment points, but it intentionally did not implement any Phase 2 spec artifact

The result is that route resolution still depends on implicit or transitional state rather than a first-class reviewed artifact.

## Recommended Approach

Introduce an **active-governed `RouteSpecBundle`** as the first reviewed specialization artifact and make it the runtime authority for configured domains.

Concretely:

- add a new apex-domain-scoped bundle artifact with ordered route rules
- validate that bundle before it can become `reviewed` or `active`
- allow only one active bundle per apex-domain scope
- cut over `ScriptExecutionService.execute_url()` so that it resolves through the active route-spec bundle when one exists for the requested domain
- keep downstream execution unchanged by adapting the matched rule into the current `script_id` / script-selection result
- preserve legacy router behavior only as a transitional compatibility path for domains that do **not** yet have an active route-spec bundle

This approach gives the project a genuine Phase 2 reviewed artifact without forcing frontier, render, or generation systems to change at the same time.

## Architecture

### Route-spec bundle boundary

The core reviewed object in this MVP should be a new durable bundle model rather than an extension of `ScriptRoute`.

Recommended top-level object:

- `RouteSpecBundle`

Recommended scope:

- one bundle represents the active routing policy for **one apex domain**
- multiple historical bundles may exist for the same apex domain
- at most one bundle may be `active` for a given apex domain at a time

This apex-domain scope is recommended because it matches the current route surfaces and keeps the first cutover aligned with current runtime assumptions.

### Rule boundary inside the bundle

Each bundle owns an ordered set of rules:

- `RouteSpecRule`

The MVP rule model should stay intentionally small.

Recommended fields:

- `bundle_id`
- `order_index`
  - stable secondary ordering inside the bundle
- `match_kind`
  - one of:
    - `exact`
    - `prefix`
    - `regex`
- `pattern`
  - the path-matching expression for the selected `match_kind`
- `methods_json`
  - allowed HTTP methods for the rule
- `priority`
  - stable primary ordering for conflicts
- `target_script_id`
  - the script chosen when the rule matches
- `is_terminal`
  - whether resolution stops after this rule matches
- `note`
  - short human-readable review context

Recommended semantics:

- bundle scope handles the apex domain
- rule matching operates on normalized request path and method within that apex-domain scope
- exact, prefix, and regex are enough for the first MVP
- more advanced match semantics should be deferred

### Validation boundary

The MVP should validate route specs before review or activation.

#### Bundle-level validation

Bundle-level validation should check:

- the bundle has at least one rule
- ordering is deterministic
- duplicate or obviously overlapping rules are explainable by priority and order
- the bundle scope is well-formed

#### Rule-level validation

Rule-level validation should check:

- `match_kind` and `pattern` are compatible
- `methods_json` contains only supported methods
- `target_script_id` exists
- `priority` and `order_index` satisfy the minimal ordering rules
- regex rules compile successfully

The MVP does **not** need a highly sophisticated semantic analyzer. It only needs a validation boundary strong enough that `reviewed` and `active` bundles are structurally inspectable and runtime-explainable.

### Runtime adapter boundary

The runtime adapter should stay narrow.

Its job is to convert:

- current request URL + method
- active `RouteSpecBundle`
- matched `RouteSpecRule`

into the current runtime script-selection result.

Recommended internal output shape:

```python
{
    "bundle_id": int,
    "rule_id": int,
    "script_id": int,
    "apex_domain": str,
    "match_kind": str,
    "priority": int,
}
```

This adapter should **not**:

- execute captures
- render content
- own frontier policy
- mutate governance state
- generate Python code as the public reviewed artifact

It is a compatibility seam that allows route specs to become the primary runtime object while the rest of the execution chain stays intact.

## Governance Integration

This MVP should immediately integrate route specs with active-governed selection.

### Governance model

`RouteSpecBundle` becomes a new governed artifact type with the smallest useful trust ladder:

- `draft`
- `reviewed`
- `active`
- `disabled`

This does **not** require introducing a broad generic governance platform for all spec families in the same phase.

Instead, the MVP should:

- reuse the Phase 1 governance semantics and review/activation shape
- add route-spec-specific storage and service boundaries
- keep the governance surface narrow and explicit

### Active selection

For the MVP:

- only **one active bundle per apex domain** is allowed
- activation is a governed pointer switch
- previously active bundles for that apex domain become non-active when a new one is activated

This is intentionally simpler than multi-bundle overlays, gray rollout, or weighted routing.

### Promotion rules

Recommended rules:

- `draft` bundles may be created and edited
- only validated bundles may become `reviewed`
- only `reviewed` bundles may become `active`
- only `active` bundles participate in runtime route resolution

### Rollback model

Rollback should be explicit and governed.

Recommended rollback action:

- move the active pointer back to a previous `reviewed` bundle for the same apex domain

Rollback should:

- preserve review history
- preserve activation history
- avoid deleting prior bundles
- avoid rewriting runtime state outside the active pointer change

This keeps rollback aligned with the user’s requested minimal but real governance connection.

## Runtime Resolution Flow

The cutover seam should be the current route-resolution path used by `ScriptExecutionService.execute_url()`.

Recommended runtime flow:

1. `ScriptExecutionService.execute_url(db, url)` receives a request
2. the route-spec resolver extracts apex domain, path, and method
3. the resolver checks whether an active `RouteSpecBundle` exists for that apex domain
4. if an active bundle exists:
   - load the bundle
   - evaluate rules in stable order
   - select the matching rule
   - adapt it into the current script-selection result
   - continue through `execute_with_script()` unchanged
5. if no active bundle exists for that apex domain:
   - use the legacy router path during transition
6. capture execution, render, and downstream script behavior remain unchanged

### Stable ordering

The resolver should apply a deterministic order such as:

1. `priority` descending
2. `order_index` ascending
3. rule `id` ascending

This is required so review, debugging, and runtime behavior all agree on why a rule won.

### No-match behavior

For a domain that **has** an active bundle:

- if no rule matches, resolution should fail unless the bundle contains an explicit catch-all rule
- the resolver should **not** silently fall back to legacy router behavior for that configured domain

For a domain that **does not** have an active bundle yet:

- transitional legacy router behavior may still be used

This keeps governed domains fully governed while allowing incremental rollout across domains.

## Compatibility Strategy

This MVP should be explicit about what becomes authoritative and what remains transitional.

### Authoritative for configured domains

For apex domains with an active `RouteSpecBundle`:

- the active bundle is the runtime route-resolution authority
- `scripts/router.py` is no longer authoritative for that domain
- route selection should not silently consult the legacy path once the governed bundle exists

### Transitional compatibility surfaces

The following may remain temporarily during this MVP:

- `scripts/router.py`
- `router_admin.py`
- `routes_router.py`
- `ScriptRoute` / `ScriptRouteRepository` where still useful for observability or migration support
- generated-workflow and review-adjacent routes that still read the legacy router map

However, this phase should treat them as **compatibility or observability surfaces**, not as the primary reviewed routing object.

### Downstream systems intentionally unchanged

This phase should not redesign:

- capture execution
- render execution
- frontier scheduling behavior
- script generation workflow

The runtime cutover is specifically about changing the source of route-selection truth, not about rebuilding the entire execution pipeline.

## Error Handling Strategy

The MVP should normalize a small set of route-spec failures.

### Validation failure

If a bundle fails validation:

- it must not become `reviewed`
- it must not become `active`
- the validation result should clearly name blocking errors

### Missing target script

If validation finds a missing `target_script_id`:

- treat it as a blocking validation error
- do not allow activation

If a previously valid target becomes unavailable after activation:

- resolution should fail explicitly for that rule
- do not silently route to another script
- treat recovery as a governance / rollback action, not hidden runtime fallback

### Active bundle load failure

If the active bundle for a configured domain cannot be loaded:

- treat it as a route-spec release failure
- do not silently fall back to the legacy router for that configured domain
- recover through explicit rollback or operational repair

### Unconfigured domain

If no active bundle exists for the domain:

- transitional legacy router behavior is allowed in this MVP
- if legacy routing also fails, preserve the current `ScriptNotFoundError`-style failure behavior

## Testing Strategy

The MVP should be tested as a controlled runtime cutover, not as a full Phase 2 platform.

### Required test coverage

1. **Bundle persistence and activation**
   - one active bundle per apex domain
   - activating a new bundle deactivates the prior active bundle
   - rollback switches active selection back to the previous reviewed bundle

2. **Validation**
   - invalid `match_kind` / `pattern` combinations fail
   - invalid HTTP method declarations fail
   - missing target scripts fail
   - duplicate or conflicting rules are surfaced clearly
   - regex rules compile successfully when valid and fail when invalid

3. **Resolver behavior**
   - exact path match works
   - prefix match works
   - regex match works
   - method filtering works
   - priority and order produce deterministic winners
   - terminal rules stop further resolution
   - no-match behavior for configured domains is explicit

4. **Runtime adapter compatibility**
   - `ScriptExecutionService.execute_url()` uses active route-spec bundles for configured domains
   - `execute_with_script()` remains unchanged
   - downstream capture behavior does not need a new execution model

5. **Transition behavior**
   - unconfigured domains still use legacy routing during the MVP
   - configured domains no longer depend on `scripts/router.py` for runtime selection

### Explicitly deferred tests

This phase does **not** require:

- frontier cutover tests
- render cutover tests
- extraction-spec tests
- UI review workflow tests
- generator-to-route-spec tests
- compiler or IR bundle tests

## Non-goals Reaffirmed

To keep the scope aligned with the chosen first Phase 2 slice, this design must not expand into:

- simultaneous route/frontier/extraction/render spec rollout
- a generic specialization compiler framework
- a new operator dashboard
- full migration of legacy router-admin and observability routes
- a universal governance layer for all future artifact families
- site-profile generation or example-to-spec synthesis
- a frontier runtime cutover in the same phase

## Why This Design Is Worth Doing

This MVP gives WebArchiver a real Phase 2 starting point without turning the first reviewed artifact into a multi-subsystem rewrite.

It delivers four concrete benefits:

1. the primary reviewed routing object becomes a governed artifact instead of generated Python
2. route-selection behavior becomes inspectable and validator-backed
3. the project starts Phase 2 at the most central specialization seam without rebuilding downstream execution
4. the route-spec artifact creates a stable place for later frontier, extraction, render, and compiled-plan work to attach

## Completion Standard

This Route Spec Runtime Cutover MVP is complete when:

- a durable `RouteSpecBundle` artifact exists as the first reviewed specialization object
- only active-governed bundles participate in route resolution for configured domains
- `ScriptExecutionService.execute_url()` uses the active route-spec bundle as the primary route-resolution source for configured domains
- downstream execution still runs through existing script/capture paths
- unconfigured domains may continue using the transitional legacy router path
- validation, activation, rollback, and resolution behavior are covered by focused tests
- the team can explain that route resolution is now governed by a reviewed artifact rather than generated Python or implicit router state

## Deferred to Later Phases

The following remain explicitly outside this design and should be addressed only in later Phase 2 milestones:

- full migration away from `scripts/router.py`
- migration of legacy router-admin and router-observability surfaces
- generic artifact governance across all spec families
- `frontier spec`, `extraction spec`, and `render spec` artifacts
- generation or synthesis pipelines that produce route specs
- compiler / IR bundle design
- multi-domain bundles
- weighted rollout, shadow routing, or gray activation
- frontier-path and render-path runtime cutovers
