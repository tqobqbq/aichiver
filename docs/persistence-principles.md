# Persistence Principles

WebArchiver keeps PostgreSQL as the system record source, but it does not turn every runtime decision into a table. The current schema is intentionally small: durable rows are for archived evidence, reviewable domain knowledge, replay lookup, and compact learning facts. Transient scheduling mechanics stay in memory or are recomputed from persisted facts.

## What Stays Durable

- Archived URL identity and capture evidence: `get_urls` / `post_urls`, domain rows, artifact rows, captures, and route package trial records. `sweep_state` remains the frontier completion watermark; `crawl_plans` is the separate durable active-plan schedule (`next_run_at`, status, failure/degraded facts).
- Compact topic state: frontier facts live directly on `get_urls` (score, topic_score, uncertainty, content signature, latest fetch summary — no state machine columns), plus topic labels and current term candidate decisions. Scorer weights/thresholds are code constants, not versioned rows.
- Online-model weights: a single binary WAFT file on disk (`frontier_model_path`), written atomically by the single frontier-loop writer; losing it means retraining from zero, which is acceptable.
- AI-generated script facts: registered script rows, script trial results, capture facts, route-package governance, and artifacts. Generation summaries are immediate response data, not a separate persistence family.
- Replay lookup: `replay_urlkey_capture_index`, because Memento/Wayback-style URL key plus timestamp lookup needs a stable disk index.
- Codebooks: `scheme_codes` and `content_type_codes`. These are shared canonical vocabularies and must survive process restarts. A table is acceptable; another disk-backed representation would also be acceptable if it remains explicit and queryable. (There is no `request_method_codes` codebook: method is carried by table name, `get_urls` vs `post_urls`.)

## What Does Not Get A Table

- Network response reuse between requests or workers. A needed resource can be requested again; response bodies are not parked in a short-lived reuse table.
- Body/content search documents. Search remains metadata-only unless a future product requirement explicitly changes that.
- Payload digest lookup beyond artifact identity and replay needs. Digest values can live on the artifact/capture facts that already own the payload.
- Frontier execution queues or coordination rows. `FrontierRunner` keeps a process-local queue (plus a fast-feedback lane) refilled by the sweep's cursor scan over `get_urls`, but that queue is never a table and there are no claim leases. Fast-lane ids are re-validated against the same row and apex gates before execution; the durable outcome is the updated `get_urls` row (attempt stamps, error kind) and the capture facts it points to, with only the `sweep_state` watermark persisted for restart. Active plans are the deliberate exception: `crawl_plans` stores their durable schedule, but currently has no cross-process claim lease.
- Frontier attempt/decision-audit tables. Execution history is the capture rows plus process logs; per-run selection evidence is immediate response data, not a persistence family. The active frontier strategy is code/configured runtime policy, not a database table.
- Host or domain short-term control rows. Per-apex request limits are explicitly process-local fixed-window LRU state: eviction, subprocess boundaries, and restarts may reset counts, so no throttle table or compatibility row belongs in the schema.
- AI generation logs, generated crawler registries, and generated payload stores. The generation flow returns its evidence directly; durable follow-up uses script rows, trial/capture facts, route-package governance, and artifacts.
- Route package trial parking rows. Trial capacity blocks are immediate runtime outcomes, not a separate persistent URL parking state.
- Route package trial limits or promotion policy switches. Trial URL limits are process-local service policy; promotion currently has one explicit path: accepted trial schema promoted as a whole. The database records the resulting trial facts, not the runtime limit or a configurable policy placeholder.
- Crawl proxy secrets and per-action routing state. The g5 escalation proxy pool is a deliberate durable exception: `proxy_endpoints` stores the reviewed pool with health/weight facts, `apex_sessions.sticky_proxy_id` pins the session proxy, and each capture row records the proxy actually used via `get_captures.proxy_endpoint_id` / `post_captures.proxy_endpoint_id` (NULL = no proxy). What stays out of the database is any transient per-request proxy negotiation state beyond those facts.
- Topic term approval history rows. The current term decision lives on `topic_term_candidates.status`; reviewer/time context is compact metadata on the candidate, not a separate append-only table.
- Topic learning event rows. Decision evidence belongs on the fact that produced it: topic label evidence on the label row. Training is an immediate in-place FTRL update persisted to the single model file (the `topic_scorer_versions` table and its training pipeline were deleted; rule weights are code constants); there is no separate event/run table unless a future requirement needs resumable offline training.

## Design Rule

Before adding a table, ask whether the data is a durable fact a human or replay path must inspect later. If the answer is only “it helps this worker coordinate the next action,” keep it in memory, recompute it, or derive it from existing durable facts unless the product explicitly requires coordination across killable processes/Pods and no existing durable fact can enforce it. Such an exception should persist the minimum coordination value, not grow into an execution-history family.

For frontier scheduler internals, prefer the tightest process-local structure that works. Queues and fairness state must be reconstructible from `get_urls`, the `sweep_state` watermark, and domain rows; ephemeral rate-limit windows and delay clocks may instead reset safely on eviction or process restart. Active crawl plans are a separate explicit product feature and use `crawl_plans`; do not add compatibility tables, fake rows, or migration-era facades for removed scheduler concepts.

For AI generation, do not preserve a deleted persistence concept as an ORM-like dataclass, empty service, or placeholder API. If a generated-script flow needs reviewable state, attach it to the real durable object: script registration, script trials, captures, route packages, or artifacts.

When removing a table, also remove its route surface, service methods, tests, and docs. Do not keep placeholder APIs or compatibility helpers that only translate old concepts into the new model; update the flow so callers use the new durable fact directly.
