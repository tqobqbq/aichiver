# Topic Relevance Learning Loop v1 Design

Date: 2026-05-16

## Context

WebArchiver has three connected product lines:

- A script-governed archival system where AI-generated scripts decide what useful evidence or structured data to persist.
- A search-engine-like frontier that continuously discovers and prioritizes URLs.
- An AI-assisted crawler-script system that should improve from runtime evidence.

The first 5.3 implementation narrowed topic relevance learning to a no-schema-change loop: export labeled training examples, create a snapshot, attach a lightweight evaluation report, and append an unreviewed `frontier_learning_events` row. The expanded v1 should make scorer parameters, learning runs, and branch yield metrics first-class enough to be versioned, compared, activated, and reviewed later.

## Goals

- Turn topic review labels, link context, attempt outcomes, and branch yield into versioned learning inputs.
- Keep the first implementation rule-based and deterministic, without introducing an external ML framework.
- Allow low-risk scorer and branch-yield updates to take effect automatically when evaluation thresholds pass.
- Preserve append-only evidence for automatic changes and later human review.
- Keep high-risk execution changes, including scripts, DDL, and capability expansion, outside this automatic loop.

## Non-Goals

- Train neural or external ML models.
- Build a full model registry with binary artifacts.
- Replace route package trial, review, and release governance.
- Solve perfect attribution from one source page to every downstream capture.
- Make branch yield the only scheduling signal.

## Architecture

The v1 learning loop adds three first-class model groups and continues using `frontier_learning_events` as the audit ledger.

### Topic Scorer Versions

Add `topic_scorer_versions` for parameterized scorer definitions.

Core fields:

- `version`
- `status`: `candidate`, `active`, `inactive`, `rejected`
- `base_version`
- `scorer_kind`: initially `rule_weighted_topic_link`
- `weights_json`
- `thresholds_json`
- `evaluation_report_json`
- `created_by_event_id`
- `activated_at`
- `metadata_json`

The initial active version should represent the current `topic-link-rule-v1` behavior. Candidate versions are produced by learning runs. Activation can happen automatically when thresholds pass, or manually through an API.

### Topic Learning Runs

Add `topic_learning_runs` for each training/evaluation pass.

Core fields:

- `status`: `created`, `evaluated`, `auto_activated`, `rejected`, `failed`
- `base_scorer_version`
- `candidate_scorer_version`
- `training_snapshot_json`
- `evaluation_report_json`
- `auto_activation_decision_json`
- `created_event_id`
- `finished_at`
- `error_json`

The training snapshot should include stable IDs and feature payloads, not only aggregate counts. The evaluation report should compare baseline and candidate scoring on the same examples.

### Branch Yield Metrics

Add `branch_yield_metrics` for source and path-shape yield aggregation.

Core fields:

- `scope_type`: `source_url`, `host`, `path_signature`
- `scope_key`
- `source_url_id`
- `host_key`
- `path_signature`
- `selected_count`
- `success_count`
- `failure_count`
- `strong_label_count`
- `weak_label_count`
- `irrelevant_label_count`
- `average_topic_score`
- `yield_score`
- `last_observed_at`
- `scorer_version`
- `metadata_json`

The first version should compute branch yield from `topic_link_observations`, `topic_page_labels`, `topic_frontier_states`, and `frontier_attempts`. Attribution can be approximate: source URL, target host, and target path signature are enough for the first scheduling feedback loop.

### Learning Events

Continue using `frontier_learning_events` as the append-only event stream.

New event types:

- `topic_learning_run_created`
- `topic_learning_run_evaluated`
- `topic_scorer_candidate_created`
- `topic_scorer_auto_activated`
- `topic_scorer_manually_activated`
- `branch_yield_metrics_updated`

Automatic changes should set `reviewed=false`. Manual activation should set `reviewed=true` with reviewer metadata.

## Data Flow

1. Operators label uncertain pages through the existing topic review API.
2. Baseline and generated scripts record `topic_link_observations` with scorer version and link context.
3. Frontier attempts record selected URL, scores, status, and execution result.
4. `POST /api/topic-review/learning-runs` creates a learning run.
5. The learning service builds a training snapshot from labels, frontier state, link observations, and attempt evidence.
6. It generates a candidate rule scorer by adjusting weights and thresholds.
7. It evaluates baseline vs candidate on the same labeled examples.
8. If configured thresholds pass, the candidate scorer becomes active automatically.
9. The service recomputes branch yield metrics and records a learning event.
10. Frontier projection uses the active scorer version and branch yield adjustment when ranking future candidates.

## Rule Learning Strategy

The first scorer remains a weighted rule scorer. Candidate generation should adjust these parameters:

- anchor text match weight
- surrounding text match weight
- URL token match weight
- approved term match weight
- main region bonus
- footer penalty
- negative term penalty
- source page bonus cap
- trap penalty
- strong/weak/irrelevant thresholds

The learner should stay conservative:

- Keep weights bounded.
- Penalize false positives more than false negatives.
- Require a minimum labeled example count before auto-activation.
- Require candidate score separation to improve or stay neutral before activation.
- Preserve the current scorer as baseline and rollback target.

## Evaluation Report

Each learning run should report:

- example count
- label distribution
- baseline scorer version
- candidate scorer version
- per-label average scores
- confusion-style threshold counts for `strong`, `weak`, and `irrelevant`
- false-positive count
- false-negative count
- activation decision
- reasons for activation or rejection

The report can be JSON and deterministic. It does not need statistical significance testing in v1.

## API

Add or extend these routes:

- `GET /api/topic-review/scorer-versions`
- `POST /api/topic-review/scorer-versions/{scorer_version_id}/activate`
- `POST /api/topic-review/learning-runs`
- `GET /api/topic-review/learning-runs`
- `GET /api/topic-review/branch-yield-metrics`

The existing `POST /api/topic-review/training-examples/snapshot` remains useful as a lightweight data export and should not be removed.

## Frontier Integration

Frontier ranking should use:

- topic hit score from the active scorer version
- uncertainty score
- existing priority score
- branch yield adjustment
- trap or low-yield penalty
- host budget constraints

The first integration can be conservative: branch yield modifies priority by a bounded bonus or penalty rather than replacing topic score.

## Error Handling

- If no active scorer exists, fall back to the current `topic-link-rule-v1` constants.
- If a learning run has too few labels, finish it as `rejected` with a clear reason.
- If evaluation fails, store `failed` status and `error_json`, and do not modify active scorer state.
- If branch yield recomputation fails, keep the scorer result and record the branch-yield failure in the run report.
- Activation should be atomic: only one active scorer per scorer kind.

## Testing

Focused tests should cover:

- ORM metadata and migration order for the three new tables.
- Creating a learning run from labeled examples.
- Candidate scorer generation with bounded weight changes.
- Evaluation report comparing baseline and candidate.
- Auto-activation when thresholds pass.
- Rejection when sample count or evaluation thresholds fail.
- Manual activation API.
- Branch yield aggregation by source URL, host, and path signature.
- Frontier ranking applies bounded branch yield adjustment.
- Learning events are appended for candidate creation, activation, and branch yield updates.

## Rollout

1. Add schema and ORM models.
2. Introduce a parameterized scorer that can reproduce `topic-link-rule-v1`.
3. Add learning service and deterministic tests.
4. Add read and activation APIs.
5. Compute branch yield metrics without affecting ranking.
6. Add bounded branch yield adjustment to frontier ranking.
7. Update docs and operator quickstart.

## Open Follow-Ups

- Whether auto-activation thresholds should be configured globally or per crawl job.
- Whether branch yield metrics should expire or decay over time.
- Whether generated route packages should be able to emit richer topic relevance evidence beyond link observations.
