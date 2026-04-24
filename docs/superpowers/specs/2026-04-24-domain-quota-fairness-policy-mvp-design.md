# Domain Quota Fairness Policy MVP Design

## Goal

Add a minimal scheduler fairness policy that prevents one apex domain from consuming too many scheduling opportunities within a short rolling time window.

## Scope

This MVP covers one bounded scheduler policy slice:

- apex-domain-level quota fairness only
- fixed rolling time window
- fixed quota threshold
- hard blocking once quota is reached
- visibility of the block reason in scheduler diagnostics

This design explicitly does **not** include:

- soft deprioritization
- adaptive or learned quotas
- per-host and per-domain dual-layer quotas
- latency/error-budget integration
- distributed worker coordination
- quota persistence in a new table

## Policy Shape

For each apex domain:

- count scheduling-relevant attempts within the recent time window
- if the count is below the quota, candidates remain eligible
- if the count reaches the quota, candidates for that domain are blocked

Recommended initial semantics:

- quota is evaluated over a fixed recent window
- quota applies at the apex-domain level
- blocked candidates carry an explicit reason such as `domain-quota-window`

## Data Source

Do not add a new quota table in this phase.

Instead, compute the quota signal from existing scheduler-related state, using one of the current durable sources such as:

- recent captures, or
- URL latest-attempt timestamps

The implementation should choose the smallest source that already gives a reliable count of recent scheduling activity.

## Scheduler Effect

This is a **hard block** policy.

That means:

- candidates from a domain that has reached quota do not remain normally eligible
- frontier projection should expose them as blocked or suppressed with a clear reason
- `run-next` should not select them while the quota window is exceeded

## Observability

This policy should be visible through existing scheduler diagnostics.

At minimum:

- frontier projection should expose the quota-block reason
- diagnostics should let operators distinguish domain cooldown from domain quota blocking

## Testing Strategy

Required coverage:

- domain below quota remains eligible
- domain at quota becomes blocked
- candidates from another domain remain unaffected
- diagnostics surface the quota block reason
- `run-next` respects the block

## Completion Standard

This MVP is complete when:

- scheduler enforces a fixed apex-domain quota over a rolling time window
- over-quota domains are hard-blocked
- the block reason is visible in diagnostics
- the policy works without introducing a new durability layer
