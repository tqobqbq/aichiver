# Scheduler Next-Eligible-At Policy MVP Design

## Goal

Make `next_eligible_at` a clearer scheduler-computed result so blocked domain candidates expose not only why they are blocked, but also the earliest time they may re-enter the candidate pool.

## Scope

This MVP covers one bounded scheduler policy slice:

- keep hard-block semantics
- compute `next_eligible_at` from scheduler policy rather than leaving it partial or reason-specific
- support two policy sources:
  - domain cooldown
  - domain quota window release time
- expose the resulting time in frontier projection and diagnostics

This design explicitly does **not** include:

- adaptive or learned next-contact policies
- per-host and per-domain dual-layer scheduling
- latency/error-budget-derived contact times
- new persistence tables
- distributed multi-worker coordination

## Policy Semantics

Blocked candidates should carry a scheduler-computed `next_eligible_at` with hard semantics:

- if only cooldown applies, `next_eligible_at = cooldown_until`
- if only quota applies, `next_eligible_at = quota release time`
- if both apply, `next_eligible_at = max(cooldown_until, quota release time)`

This value is the earliest time the candidate may become eligible again.

## Data Sources

Do not add a new table.

Use existing durable sources:

- `apex_domains.cooldown_until`
- recent attempt timestamps already available through current scheduler state inputs

The quota release time should be computed from the fixed rolling window logic already introduced for domain quota fairness.

## Frontier Output

Runtime frontier items should expose:

- `status`
- `eligible_by_domain`
- `next_eligible_at`
- quota/cooldown reason through `suppression_hint` / `reason_tags`

Examples:

- cooldown-only block → `status=blocked`, `next_eligible_at=cooldown_until`
- quota-only block → `status=blocked`, `next_eligible_at=<quota release time>`, `reason=domain-quota-window`
- both → blocked with the later release time

## Recommended Implementation Shape

Keep this as a small `FrontierRunner` follow-up.

Add a helper such as:

- `_domain_quota_release_time(...)`, or
- `_domain_next_eligible_at(...)`

That helper should compute:

- whether domain policy currently blocks scheduling
- the earliest release time
- the dominant or combined reason tags needed by diagnostics

## Testing Strategy

Required coverage:

- cooldown-only block keeps `next_eligible_at = cooldown_until`
- quota-only block computes a release time inside the fixed window policy
- combined cooldown + quota block picks the later timestamp
- `run-next` still skips blocked candidates
- diagnostics expose the computed `next_eligible_at`

## Completion Standard

This MVP is complete when:

- blocked scheduler candidates expose a scheduler-computed `next_eligible_at`
- cooldown and quota both feed the result
- the result is visible in projection / diagnostics
- hard-block semantics remain unchanged
