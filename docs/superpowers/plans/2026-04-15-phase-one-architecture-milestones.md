# Phase One Architecture Milestones Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Define a concrete Phase 1 architecture delivery sequence for WebArchiver that establishes the three foundational platform layers required before any full rule/DSL/compiler specialization platform is introduced.

**Architecture:** Phase 1 should build shared platform boundaries in dependency order: first an evidence-interpretation layer between raw artifacts and render, then a governance/trust control plane, then a scheduler control plane that separates URL identity, scheduled attempts, crawl jobs, and worker executions. The output of this plan is not code; it is a milestone plan that can be used to scope and staff the first implementation wave without prematurely pulling Phase 2 DSL/compiler work into the initial delivery.

**Tech Stack:** Markdown planning documents, existing WebArchiver architecture docs, benchmark roadmap analysis

---

## Scope Note

This is a milestone-planning document, not an implementation task list. It is intended for architecture review, sequencing decisions, and project scoping. It deliberately does not include low-level TDD steps or file-by-file coding tasks because the user asked for a milestone plan that is ready for discussion and decision-making.

## File Structure

### Modified files

- `docs/superpowers/plans/2026-04-15-phase-one-architecture-milestones.md`
  - the Phase 1 milestone plan itself

### Existing files to inspect during planning

- `docs/competitive-benchmark-and-improvement-roadmap.md`
  - source of the Phase 1 dependency order and architectural recommendations
- `docs/architecture.md`
  - current target architecture summary
- `docs/crawler-engine.md`
  - current crawler execution and frontier model
- `docs/script-authoring.md`
  - current script surface and where it should stop owning platform concerns

## Recommended Phase 1 Sequence

The recommended Phase 1 implementation order is:

1. **Milestone 1 — Evidence Interpretation Layer MVP**
2. **Milestone 2 — Governance / Trust Control Plane MVP**
3. **Milestone 3 — Scheduler Control Plane Skeleton**
4. **Milestone 4 — Cross-layer Observability and Readiness Review**

This sequence follows the dependency order established in `docs/competitive-benchmark-and-improvement-roadmap.md:430-446`: evidence surfaces first, governance/trust second, scheduler control plane third, and only then a transition toward reviewed specs/IR in later phases.

## Milestone 1: Evidence Interpretation Layer MVP

**Purpose**

Create the missing middle layer between raw capture evidence and `script_render(capture_id)` so that render, QA, dedupe, and archival export no longer compete for the same boundary.

**Why this comes first**

The benchmark document treats this as the first foundational layer because governance decisions, scheduler diagnostics, and later structured extraction products all need a richer, stable evidence record than raw artifacts alone. If this layer is not established first, later review/trial systems and DSL/spec work will attach to an unstable representation boundary.

**Core deliverables**

- A first-class evidence interpretation layer above raw artifacts and below render
- A minimal `page_manifest` concept describing a captured page’s evidence set and dependencies
- A minimal `artifact_dependency_index` concept for locating related artifacts needed for replay or render
- A first explicit `dedupe_lineage` surface rather than bare hash-reuse behavior
- A minimal `render_input_manifest` so `script_render(capture_id)` consumes declared inputs rather than reconstructing them ad hoc
- A placeholder-but-real `replay_qa_result` surface where later fidelity checks can attach
- A design decision on whether WARC/WACZ stays Phase 2 export work while still leaving clear hooks in the interpretation layer

**Non-goals**

- Building a generic Wayback-style replay system
- Making WARC or WACZ the internal source of truth
- Replacing `script_render(capture_id)` with a generic replay surface
- Implementing full archival export workflows in Phase 1
- Designing the final rule/DSL/compiler representation

**Dependencies**

- No Phase 1 dependency before this milestone
- Requires agreement that documentation vision, not current code layout, is authoritative

**Completion standard**

Milestone 1 is complete when:

- the architecture explicitly separates raw evidence, interpreted evidence objects, and user-facing render
- `script_render(capture_id)` has a declared contract for what it may consume from the interpretation layer
- dedupe, dependency lookup, and replay QA have named attachment points that do not live inside render logic
- the team can explain where future export bundles, fidelity measurements, and structured outputs will attach without changing the render boundary again

**What gets deferred to Phase 2**

- full WARC/WACZ export implementation
- generalized replay pipeline and replay rewriting
- advanced replay QA automation
- multi-format export packaging and interoperability tooling

## Milestone 2: Governance / Trust Control Plane MVP

**Purpose**

Turn trial, review, approval, capability unlock, and rollback from scattered workflow behavior into platform-level control-plane objects.

**Why this comes second**

The benchmark roadmap treats governance as foundational, not optional cleanup. Browser/session actions, live trials, policy escalation, and later restricted runtimes all require a platform-owned trust model before the system can safely expand capability.

**Core deliverables**

- An `approval_ledger` concept that records who approved what and when
- A `capability_policy` model defining which site logic versions can request or use which capability classes
- A `trial_evidence` model recording what was run, against what evidence, and what happened
- A `review_record` model for human-readable decision history
- A `promotion_decision` model that moves versions through trust states
- A `rollback_selection` model that can revert active versions or permissions without erasing trial history
- A documented trust ladder for Phase 1, for example:
  - draft
  - schema-valid or structurally-valid
  - trial-approved
  - production-approved
  - privileged-capability-approved

**Non-goals**

- Full DSL/spec lifecycle management
- Final capability lattice for every future browser/session or schema mutation feature
- Fine-grained compiler/runtime security model
- Automatic policy inference from historical executions

**Dependencies**

- Depends on Milestone 1, because review and trial evidence should attach to stable evidence objects
- Should precede any serious session-bearing or privilege-bearing execution expansion

**Completion standard**

Milestone 2 is complete when:

- review, trial, approval, rollback, and capability grant are represented as platform objects rather than hidden workflow assumptions
- production selection and rollback are possible without deleting trial history or flattening evidence provenance
- the team can describe how a future site-spec version would move from draft to approved execution without referencing unrestricted generated code as the primary review object
- browser/session or elevated actions cannot be added later without passing through a named capability policy surface

**What gets deferred to Phase 2**

- final promotion pipeline for compiled route/frontier/extraction/render specs
- automated policy recommendation systems
- advanced reviewer UX and dashboard work
- complete privilege matrix for all future runtime capabilities

## Milestone 3: Scheduler Control Plane Skeleton

**Purpose**

Break the current overloaded frontier model into distinct platform layers for URL identity, persistent URL state, scheduled attempts, crawl jobs, and worker executions.

**Why this comes third**

The roadmap places this alongside the other foundations because scheduler policy is a control plane, not just a queue table. However, it should come after evidence and governance so that trial policies, diagnostics, and future capability-aware execution all have stable neighboring surfaces.

**Core deliverables**

- A clearly defined `url_identity` layer
- A persistent `url_state` layer for revisit demand, signatures, and suppression facts
- A `frontier_attempt` or equivalent scheduled-attempt layer distinct from URL identity
- A stronger `crawl_job` layer carrying traversal policy, scope, checkpoints, and operator intent
- A `worker_execution` layer representing one leased attempt and its outcome
- A minimum viable lease/reclaim model
- A minimal distinction between retry state and revisit state
- A minimum host/domain budget surface that is owned by the scheduler, not scripts
- A first checkpoint/resume concept for long-running crawl jobs

**Non-goals**

- Full crawl-budget optimization formulas
- Sophisticated fairness or latency-adaptive policy tuning
- Final branch-yield or trap suppression algorithms
- Distributed scheduler scaling design
- Full worker runtime redesign

**Dependencies**

- Should consume governance policy from Milestone 2 where capability or trial status affects scheduling behavior
- Should use interpretation-layer artifacts from Milestone 1 when scheduling decisions depend on dedupe or prior evidence state

**Completion standard**

Milestone 3 is complete when:

- `crawl_frontier` is no longer treated as the sole owner of crawl state
- URL identity, scheduled attempt, crawl job, and worker execution are distinct concepts with different responsibilities
- retry and revisit are no longer the same conceptual state
- host/domain cooldown or budget is computed from scheduler policy rather than implied by queue ordering or script behavior
- the system has a clear place to add future crawl-budget, fairness, trap suppression, and diagnostics without redesigning the state model again

**What gets deferred to Phase 2**

- advanced crawl-budget scoring and fairness tuning
- trap suppression heuristics beyond the first structural hooks
- full job diagnostics UI and deep scheduling analytics
- broader distributed leasing/execution infrastructure

## Milestone 4: Cross-layer Observability and Readiness Review

**Purpose**

Before Phase 2 begins, verify that the three new foundations actually interlock cleanly and expose enough operational visibility to support reviewed site-spec/IR work later.

**Why this is a separate milestone**

The benchmark roadmap says observability should land early once evidence, governance, and scheduler layers emit first-class records. Without this readiness pass, the team could technically finish the three foundations but still lack enough visibility to safely begin the next specialization phase.

**Core deliverables**

- A readiness review document answering whether evidence, governance, and scheduler layers are stable enough for Phase 2
- A minimal operator-facing diagnostic surface for:
  - queue depth
  - host cooldown or budget state
  - suppression reasons
  - trial outcomes
  - capability grants
  - active version selection
  - replay-QA outputs if available
- A dependency check confirming where future route/frontier/extraction/render specs will attach
- A list of Phase 2 entry contracts for reviewed specialization artifacts

**Non-goals**

- Building the final dashboards or operator console
- Implementing Phase 2 spec/IR/compiler work
- Designing every future UI flow

**Dependencies**

- Depends on Milestones 1, 2, and 3 all being in place

**Completion standard**

Milestone 4 is complete when:

- operators can inspect the major platform state transitions without reading raw database rows or script internals
- the team can point to the stable attachment points for future site profiles, route specs, frontier specs, extraction specs, and render specs
- there is a documented go/no-go decision for entering Phase 2 specialization work

**What gets deferred to Phase 2**

- polished operational dashboards
- high-cardinality metrics and trend analysis
- full user-facing review workflow UX

## Phase 1 Success Criteria

Phase 1 is successful if, at the end of Milestone 4, all of the following are true:

- raw evidence, interpreted evidence, and render are distinct architectural layers
- review, trial, approval, capability grant, and rollback are platform-level concepts
- URL identity, scheduled attempt, crawl job, and worker execution are distinct scheduler concepts
- future route/frontier/extraction/render specs have clear attachment points even though Phase 2 has not started yet
- the system no longer depends on direct generated Python as the only meaningful specialization object for future design

## Explicitly Deferred to Phase 2

Phase 2 should pick up the work intentionally left out of Phase 1:

- site profile as a first-class authored artifact
- route/frontier/extraction/render spec families
- semantic validators for spec combinations
- compile/planning steps that lower specs into executable plans
- restricted runtime contracts for generated or authored specialization
- typed extraction surfaces, fallback ladders, and richer structured-output products
- advanced crawl-budget and fairness logic beyond the Phase 1 scheduler skeleton
- generalized browser workflow DSLs and session-bearing action plans under capability policy

## Decision Recommendation

If the team wants the lowest-risk, highest-leverage Phase 1, the recommendation is:

1. build the evidence interpretation layer first
2. build governance/trust as the second platform control plane
3. build the scheduler control plane skeleton third
4. run a cross-layer readiness review before starting any major Phase 2 specialization work

This keeps the first phase focused on platform boundaries rather than prematurely optimizing the eventual DSL/compiler path before stable attachment points exist.
