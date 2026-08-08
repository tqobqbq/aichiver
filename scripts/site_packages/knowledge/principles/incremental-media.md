# Incremental collections with media

- Probe the newest boundary cheaply on every cycle while a separate durable cursor resumes historical backfill; for numbered newest-first listings this means page 1 every cycle, not the current backfill page.
- Classify a backfill page against terminal metadata, final URL, the same cycle's newest signature, and a queried bounded seen-signature set before persistence. An empty page without explicit terminal evidence is ambiguous: do not persist it or advance.
- Use stable version or manifest fingerprints to skip unchanged detail and media work.
- Prove semantic media type from source discriminators and exact cardinality from independent evidence; member MIME or a local constant is not type evidence. Checkpoint large units and remove or version stale members only after a complete replacement.
- Implement valuable source-exposed variants that are retrievable within platform limits; an easy subset is not collection coverage. Invalidate stale completeness before deferring changed type/count/version evidence.
- Before catching a unit failure, ensure every artifact already created has an explicit durable incomplete reference; bind archive-capture results before response validation or fail the invocation, and prove the stored artifact is non-empty before completion.
- Budget cumulative serialized crossings and the whole invocation, not only raw bytes or one call. Trial each claimed semantic variant rather than the smallest example.
- A per-response cap is not a cumulative bound; cap encoded bytes or media units across loops, and keep body/media limits internally consistent.
- Apply fetch and time budgets through parsing, persistence, and verification, retain cleanup margin, and fail visibly when all attempted collections fail.
- Persist failure class and a finite attempt ceiling; capped backoff is not bounded retry, and exhausted work stays visibly incomplete but out of normal selection until its source changes or an operator resets it.
- Use evidence-backed listing carriers per collection instead of selecting an arbitrary largest nested array, and persist reason codes that distinguish expected failure modes.
- Classify explicit non-entity sentinel or placement rows before entity validation; ignore only rows with no claimed identity, while rejecting malformed entity-shaped rows.
- Bind a parser to the caller's requested collection identity as well as page evidence; do not trust page self-report alone or overfit a sentinel to one exact observed mapping.
- When shared byte/time budget is exhausted, a terminal state must stop every later helper, artifact, and DB call without defer/counter/cursor writes. Repeated one-, two-, and three-fetch runs must rotate surplus and make both probes and later work progress.
- Candidate writes roll back when an invocation raises. Do not claim that an all-failed raising path durably increments candidate-owned retry state; use compatible platform failure state or different commit semantics.
- Persist only evidence-observed source fields. Treat a missing key differently from explicit null; inspect every current reader-facing media carrier, preserve primary text/relations when media is unsupported, and keep that media incomplete. Retry ceilings span all phases.
- A too-small share must not repeatedly refetch an uncheckpointed prefix or suppress newest discovery forever. Two binary RPC crossings cost `2 * 4 * ceil(N / 3)` plus envelopes; do not double that estimate twice.
