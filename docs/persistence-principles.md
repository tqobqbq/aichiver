# Persistence Principles

WebArchiver keeps PostgreSQL as the system record source, but it does not turn every runtime decision into a table. The current schema is intentionally small: durable rows are for archived evidence, reviewable domain knowledge, replay lookup, and compact learning facts. Transient scheduling mechanics stay in memory or are recomputed from persisted facts.

## What Stays Durable

- Archived URL identity and capture evidence: `urls`, domain rows, artifact rows, captures, and route package trial records.
- Compact topic state: `topic_frontier_states`, `frontier_attempts`, topic labels, current term candidate decisions, scorer versions, and compact link graph edges.
- Generated crawler registry and payloads: `generated_site_crawlers` and `generated_site_crawler_payloads`; due work is read directly from crawler rows.
- Replay lookup: `replay_urlkey_capture_index`, because Memento/Wayback-style URL key plus timestamp lookup needs a stable disk index.
- Codebooks: `scheme_codes`, `request_method_codes`, and `content_type_codes`. These are shared canonical vocabularies and must survive process restarts. A table is acceptable; another disk-backed representation would also be acceptable if it remains explicit and queryable.

## What Does Not Get A Table

- Network response reuse between requests or workers. A needed resource can be requested again; response bodies are not parked in a short-lived reuse table.
- Body/content search documents. Search remains metadata-only unless a future product requirement explicitly changes that.
- Payload digest lookup beyond artifact identity and replay needs. Digest values can live on the artifact/capture facts that already own the payload.
- Frontier execution queues or coordination rows. `FrontierRunner` may keep a process-local queue of URL ids, filled from runtime projection/keyset batches, but that queue is never a table. Before execution, the URL id is reloaded into the current DB session and eligibility is recalculated; the durable fact is only the resulting `frontier_attempts` row.
- Frontier crawl jobs, durable strategy-version rows, and scheduler control sessions. A crawl run is the live process consuming the runtime queue; the persistent execution fact is `frontier_attempts`, with compact decision audit in `result_json`. The active frontier strategy is code/configured runtime policy, not a database table.
- Separate frontier attempt selection columns. Priority, topic score, uncertainty, status, and reason are part of the bounded decision audit payload; duplicating them into first-class columns makes the table wider without adding a new durable fact.
- Host or domain short-term control rows. Any per-run pacing, delay, fairness, limit, or wait state belongs in process memory and can be rebuilt from current rows and recent attempts.
- Generated crawler work queues. Schedule workers scan due crawler rows directly and advance the crawler cursor after work completes.
- Route package trial parking rows. Trial capacity blocks are immediate runtime outcomes, not a separate persistent URL parking state.
- Topic term approval history rows. The current term decision lives on `topic_term_candidates.status`; reviewer/time context is compact metadata on the candidate, not a separate append-only table.
- Topic learning run rows. Training is an immediate operation that creates a durable `topic_scorer_versions` row plus evaluation metadata and learning events. There is no separate run table unless a future requirement needs resumable offline training.

## Design Rule

Before adding a table, ask whether the data is a durable fact a human or replay path must inspect later. If the answer is only “it helps this worker coordinate the next action,” keep it in memory, recompute it, or derive it from existing durable facts.

For scheduler internals, prefer the tightest process-local structure that works: queues, short-term pacing, delays, priority windows, and fairness counters may exist in memory, but they must be rebuildable from `urls`, domain rows, `topic_frontier_states`, and recent attempts. Do not add compatibility tables, fake rows, or migration-era facades for removed scheduler concepts.

When removing a table, also remove its route surface, service methods, tests, and docs. Do not keep placeholder APIs or compatibility helpers that only translate old concepts into the new model; update the flow so callers use the new durable fact directly.
