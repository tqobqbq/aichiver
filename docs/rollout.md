# Package Trust Promotion Strategy

## Package trust promotion

The rollout unit is a route package, not only an extractor.

Unconfirmed AI-generated packages start as trial packages. They can execute a bounded number of routed URLs and write into isolated trial schemas; trial runs record artifact namespace metadata for storage-path isolation work. Trial execution uses a fail-closed trial schema search path rather than a `public` fallback, rejects explicit `public.*` writes through the platform SQLAlchemy path, and returns successful trial captures as review evidence without updating formal URL success/capture fields or formal domain success/failure counters. This MVP implements `promote_all` whole-schema promotion; selected promotion is reserved for a later phase.

Quota-exhausted URLs are staged as `blocked_trial_quota` and released when the package is promoted. If a package is rejected, blocked URL rows are marked `fallback` for later handling and their frontier suppression marker is cleared.

## Goals

Extractor rollout must allow fast iteration without letting bad generated code silently corrupt extraction quality.

Validation is necessary for v1 activation. The preferred direction is strong automatic progression after self-validation, but the system must still preserve explicit approval metadata, human review capability, and the ability for reviewers to stop or override rollout.

## Lifecycle states

- `draft`
- `validated`
- `active`
- `disabled`
- `rolled_back`

Approval may be represented either as a separate state such as `approved` or as explicit approval metadata attached to a `validated` version. The key requirement is the review gate, not the exact encoding.

## Validation gate

Before activation:
- static safety checks pass
- schema validation passes
- sample execution succeeds
- field fill rate is acceptable for key fields
- output quality is acceptable for the selected rollout scope
- approval metadata and a human review path remain available

## Activation

v1 should prefer automatic progression only after strong self-validation and evidence capture.

Required flow:

- validation completes first
- validation evidence is stored for later audit and review
- automatic progression, when enabled, must still enter controlled and limited rollout
- a human reviewer can approve, reject, pause, or stop a candidate or active rollout
- approval state is represented as explicit metadata attached to a `validated` version

## Rollout dimensions

A rollout record should capture:
- extractor version
- rollout scope
- rollout limit
- failure threshold
- current rollout status

Typical scope examples:
- first N captures for a domain
- limited page types only
- limited workspace/domain combinations

## Circuit breaking

Activated extractors must be rolled back when quality degrades.

Rollback triggers may include:
- repeated execution failures
- schema mismatch
- excessive empty fields
- drift versus expected output shape
- reviewer-detected semantic breakage after limited rollout

## Rollback behavior

On rollback:
- stop using the failing extractor version
- restore the last stable active version when available
- keep crawl/archive flow running
- emit audit log entries
- preserve enough metadata for later investigation

## Review requirements

Minimum review checklist:

- safety validation results are understood
- sample outputs match the intended schema
- representative pages are manually checked for obvious semantic errors
- differences from the previous active extractor are reviewed
- the reviewer, time, and decision rationale are audited

## Delete semantics

Rollout-related cleanup should support:
- soft delete for operator review
- hard delete when sensitive data must be purged
