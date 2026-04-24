# Scheduler Control Plane Skeleton Design

## Goal

Define the first implementation slice of WebArchiver’s scheduler control plane so that URL identity, latest execution state, runtime frontier selection, and runtime crawl-job context are separated clearly without introducing a heavy persistent queue or persistent worker-execution model.

This design intentionally does **not** build a durable frontier queue, durable crawl-job checkpoint store, or persistent worker-execution record. Instead, it upgrades `urls` into the primary persistent URL identity + latest-state table, keeps `captures` and `apex_domains` as supporting truth sources, and lets the scheduler project frontier items dynamically at runtime.

## Scope

This design covers one bounded sub-project:

- `urls` as the persistent URL identity + latest execution state surface
- `captures` as the historical execution fact surface
- `apex_domains` as the host/domain cooldown and budget surface
- runtime frontier items as non-persistent scheduler selections
- runtime crawl-job context as a non-persistent scheduler configuration object
- path-heuristic evaluation as a shared runtime module for selection and suppression decisions
- one-time migration away from persistent `crawl_frontier` and `crawl_jobs`

This design explicitly does **not** include:

- a persistent frontier queue
- a persistent crawl-job table
- a persistent worker-execution table
- exact recovery of in-flight frontier state after process restart
- a distributed multi-worker scheduler design
- a final crawl-budget optimization formula
- the future AI strategy engine beyond a narrow hook point

## Confirmed Constraints

The user explicitly confirmed:

- this phase should be relatively complete within the chosen lightweight architecture, not just a placeholder boundary split
- database schema changes are acceptable where necessary
- `crawl_frontier` should be removed rather than kept as a deprecated table
- `crawl_jobs` should also be removed rather than retained as a durable table
- `worker execution` should **not** be persisted in this phase
- `urls` and `url_state` should be implemented as a single physical table rather than separate tables
- the `urls` table should persist identity plus **latest execution state only**
- fields like a durable `last_result_kind` should **not** be added in this phase
- scripts may continue to emit discovered URLs while processing captures, but they should no longer directly create durable frontier attempts
- path heuristics should be a shared runtime module, not just a suppression helper
- path heuristics in this phase should use **rules + light statistics**
- future AI-generated strategy should only be a hook point, not a first-class implementation in this phase
- the migration should be a one-time cutover rather than a long-lived dual system

## Current State Summary

Today the project still carries a heavier durable scheduler shape than the desired Phase 1 direction:

- `urls` mainly stores URL identity
- `crawl_frontier` stores durable queued/claimed/fetched/failed attempt state
- `crawl_jobs` stores a small durable crawl-job shell
- `FrontierRunner` both selects and executes work
- scripts can insert directly into `crawl_frontier`

This leads to the familiar overloading problem:

- URL identity is mixed with queue semantics
- retry and revisit logic have no distinct persistent home
- durable attempt state lives in `crawl_frontier`, even though the user is willing to accept queue-state loss after restart
- path-based selection logic and suppression policy are not centralized as a shared scheduler capability

## Recommended Approach

Use a **lightweight persistent-state scheduler** rather than a durable-queue scheduler.

Concretely:

- keep `urls` as the single durable URL identity + latest-state table
- keep `captures` as the durable history of what actually happened
- keep `apex_domains` as the durable host/domain budget and cooldown table
- remove `crawl_frontier`
- remove `crawl_jobs`
- let the scheduler rebuild a candidate set from `urls` + `captures` + `apex_domains` at runtime
- represent frontier items and crawl-job context as in-memory runtime objects only
- route all discovered URLs through a shared ingest/normalize/update path rather than direct frontier insertion

This approach was chosen because it matches the user’s explicit tolerance for partial state loss while still giving retry, revisit, suppression, and host-budget logic a clean place to live.

## Architecture

### URL Identity + Latest State Layer (`urls`)

`urls` becomes the primary persistent scheduler state surface.

It answers two questions together:

1. what resource identity is being tracked
2. what is the platform’s most recent known scheduling-relevant state for that URL

#### Identity responsibilities

The table should continue to own:

- domain association
- scheme
- method
- path
- original URL form
- first seen / last seen timestamps

#### Latest execution state responsibilities

The same table should additionally own:

- `last_attempted_at`
- `last_success_at`
- `last_capture_id`
- `last_http_status`
- `last_error_kind`
- `consecutive_failures`

This is intentionally a **latest-state** model, not a full attempt-history model.

#### Explicit exclusions

`urls` should **not** store:

- durable frontier attempt rows
- claim or lease state
- runtime worker ownership
- durable queue position
- durable single-attempt reason history
- durable crawl-job metadata

### Capture History Layer (`captures`)

`captures` remains the durable record of what actually happened.

It continues to answer:

- when a fetch or post happened
- whether it succeeded
- what artifact or response resulted
- what the final URL and content type were

The scheduler uses captures as supporting historical evidence, not as the queue itself.

### Host / Domain Budget Layer (`apex_domains`)

`apex_domains` remains the durable host/domain scheduler state surface.

It should continue to own at least:

- `cooldown_until`
- success/failure counters

Future latency/error budget expansion can stay attached here without polluting URL identity state.

### Runtime Frontier Projection

Frontier items become runtime objects rather than durable rows.

A runtime frontier item should answer:

- which URL was selected
- why it was selected
- what selection kind it belongs to
- what its current priority is
- whether render is desired for this execution
- when the selection happened

A minimal runtime frontier item should contain:

- `url_id`
- `original_url`
- `selection_kind` (`new`, `retry`, `revisit`)
- `priority`
- `should_render`
- `selected_at`
- optionally `source_capture_id`, `reason_tags`, and `depth_hint` when available at runtime

This object is **not persisted**.

### Runtime Crawl-Job Context

Crawl job also becomes a runtime object rather than a durable table.

It should act as the runtime configuration context for one scheduler run, including:

- scope or root domain / root URL
- max depth
- max URLs
- traversal policy
- retry/revisit policy knobs

It is not persisted in this phase.

### Path Heuristic Module

Introduce a shared runtime path heuristic module.

This module is not just a suppression filter; it is a scheduler interpretation component.

It should take:

- URL/path
- light recent state
- light derived statistics

It should return:

- `path_class`
- `priority_hint`
- `revisit_hint`
- `suppression_hint`
- `should_render_hint`
- `reason_tags`

This same module can later grow a future AI strategy hook, but in this phase it is strictly rules + light statistics.

## Candidate Sources

The scheduler should consider at least four candidate sources:

1. seed or manual URLs
2. URLs emitted by script processing during capture handling
3. retry candidates
4. revisit candidates

### Script-emitted URLs

Scripts may continue to recommend URLs while processing captures.

However, in this design they should no longer create durable frontier rows. Instead they should:

1. pass discovered URLs through a shared ingest/normalize/update path
2. update `urls` identity/state
3. let the runtime scheduler decide later whether a given URL becomes a candidate

This preserves script specialization while removing direct script control over durable scheduling attempts.

## Data Flow

The recommended scheduler runtime flow is:

1. load the scheduler run context
2. read candidate URLs from `urls`
3. filter out candidates blocked by domain cooldown or obvious invalid state
4. classify candidates as new / retry / revisit
5. run shared path heuristics
6. suppress or score candidates using heuristic outputs plus latest URL state
7. construct runtime frontier items
8. execute selected items
9. write results back to `urls`, `captures`, and `apex_domains`

In shorthand:

`urls + captures + apex_domains` -> runtime candidate set -> heuristic evaluation -> runtime frontier item -> execution -> state writeback

## Retry / Revisit / Suppression Boundaries

### Retry

Retry is a short-horizon failure-recovery concern.

It should be computed from:

- `last_attempted_at`
- `last_error_kind`
- `consecutive_failures`
- host/domain cooldown state

Retry should not be conflated with revisit.

### Revisit

Revisit is a longer-horizon successful-recrawl concern.

It should be computed from:

- `last_success_at`
- recent capture history
- current revisit rules
- heuristic revisit hints

Revisit should not reuse the same state semantics as retry.

### Suppression

Suppression is runtime decision logic in this phase, not a durable queue state.

The first version should support:

- domain cooldown suppression
- failure-based temporary suppression
- path-heuristic suppression for obvious trap/low-yield patterns

Because suppression is not durably stored in this phase, it should be treated as a projection over current URL state and heuristic results.

## One-Time Cutover Semantics

This design assumes a one-time cutover.

After the cutover:

### New durable truth sources

- `urls`
- `captures`
- `apex_domains`

### Removed durable scheduler objects

- `crawl_frontier`
- `crawl_jobs`

### Runtime-only objects

- frontier item
- crawl-job context
- worker execution

This is intentionally not a long-lived dual system.

## Schema Direction

### `urls` changes

Keep the current identity fields and add latest-state fields for:

- `last_attempted_at`
- `last_success_at`
- `last_capture_id`
- `last_http_status`
- `last_error_kind`
- `consecutive_failures`

No `last_result_kind` is added in this phase.

### `crawl_frontier` removal

The table should be removed as part of the cutover.

### `crawl_jobs` removal

The table should also be removed as part of the cutover.

## Error Handling Strategy

Because frontier and job are runtime-only in this phase, failure handling is mostly expressed through state writeback rather than durable attempt records.

### Failed execution

On failure, the scheduler should update at least:

- `last_attempted_at`
- `last_error_kind`
- `consecutive_failures`
- domain cooldown or counters

### Successful execution

On success, the scheduler should update at least:

- `last_attempted_at`
- `last_success_at`
- `last_capture_id`
- `last_http_status`
- `consecutive_failures = 0`
- domain success/cooldown state

### Process restart

On restart, the scheduler should accept that in-flight frontier state is lost and reconstruct the next candidate set from durable URL/domain/capture state.

This is an accepted tradeoff in this phase.

## Testing Strategy

The MVP should be tested as a lightweight scheduler architecture change, not as a durable queue product.

### Required test coverage

1. **`urls` state update behavior**
   - successful execution updates latest success state correctly
   - failed execution updates retry-related state correctly

2. **retry vs revisit classification**
   - failed recent URLs classify into retry candidates
   - successful older URLs classify into revisit candidates

3. **path heuristic behavior**
   - heuristic outputs influence suppression and priority consistently
   - script-emitted URLs still enter the candidate pool through shared ingest/update logic

4. **runtime frontier projection**
   - frontier items are built from `urls` + scheduler inputs, not from durable frontier rows

5. **domain cooldown enforcement**
   - URLs on cooling-down domains are excluded before frontier projection

6. **schema cutover behavior**
   - code paths no longer depend on `crawl_frontier` or `crawl_jobs`

### Explicitly deferred tests

This phase does not require:

- restart-perfect queue restoration
- durable lease/reclaim tests
- multi-worker concurrency correctness tests
- advanced crawl-budget tuning tests
- AI strategy engine tests

## Why This Design Is Worth Doing

This MVP does **not** exist because WebArchiver needs a heavy persistent queue immediately. It exists because the current durable scheduler objects mix identity, attempt state, and task context in ways that make later policy work harder.

This design gives WebArchiver three benefits at low cost:

1. it centralizes durable scheduler truth in the smallest persistent surfaces that matter now
2. it removes `crawl_frontier`/`crawl_jobs` as overgrown durable coordination surfaces
3. it creates a clean path toward a heavier scheduler later if future scale or observability needs justify it

## Phase 1 Completion Criteria for This Subproject

The Scheduler Control Plane Skeleton is complete when:

- `urls` is the durable identity + latest-state surface
- `captures` and `apex_domains` provide the durable historical and domain-budget context
- `crawl_frontier` and `crawl_jobs` are no longer part of the scheduler’s durable truth model
- runtime frontier items are generated from persistent state rather than read from a frontier table
- retry and revisit are distinct runtime policy paths
- scripts may still emit candidate URLs, but they no longer create durable frontier attempts directly
- path heuristics exist as a shared scheduler module rather than a buried suppression-only rule set

## Deferred to Later Phases

The following remain explicitly outside this design and should be addressed only in later milestones or Phase 2:

- persistent frontier attempts
- persistent crawl jobs
- persistent worker executions
- durable lease and reclaim tracking
- exact restart recovery of pending work
- full crawl-budget optimization formulas
- distributed scheduler execution
- AI-generated strategy engine beyond a hook point
