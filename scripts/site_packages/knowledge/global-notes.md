# Global Site-AI authoring notes

Supplemental cross-site lessons beyond `script-design-principles.md`, the quickstart, and `--api`.

## Meaning and evidence

- **Namespace-scoped identity**: Key entities by the source's own namespace rather than URL path shape or host layout; identity, content, versions, observations and availability can have distinct lifetimes, and authoritative parent/index relations stay useful even when child details are missing.
- **Check excluded fields before dropping them**: Trace omitted fields (revision tokens, totals, cursors, dimensions, status flags) for dependency or integrity meaning before discarding them as presentation noise.
- **Surface attributes do not prove usability**: HTTP 200, filenames, dimensions, or declared MIME types do not guarantee a usable or equivalent payload. Derive integrity checks from the *selected* representation's own contract (not a parent or sibling view's metadata), and validate every independently fallible component before marking a composite object complete.
- **Generalize invariants beyond one sample**: One agreeing sample does not establish a universal invariant across layouts, archives, or representations. Before adding a strict runtime assert—or when repairing a failed one—check legitimate source variations (empty archive slices, user-customized layouts, external redirects/media, alternate page states, legacy templates) rather than exempting one failing URL at a time.
- **Stale cross-view mismatch vs corruption**: Differently timed views (list vs detail, cache vs live, pagination snapshots) legitimately disagree on mutable facts; treat mismatch as staleness requiring reassessment rather than an integrity failure unless both share the same authoritative snapshot.
- **Negative observation is not source absence**: Unknown is not absent. Failure of an inferred URL or representation proves only that request hypothesis failed—confirm via accessible source relations before downgrading quality or declaring a content class unavailable.
- **Distinguishable retry state**: When two valid histories (e.g., never-fetched vs refreshing an older complete version, or confirmed-empty vs unfinished) collapse into the same persisted row state, a retriable entry cannot pick the right next action; persist the distinguishing state explicitly (neither a due timestamp nor missing partial data proves completion).

## Changes and storage

- **Premise-aware reuse and invalidation**: Record the premises an observation proved, not only identity and age. When requirements, policy, or relationships change (even within a freshness window or with unchanged bytes), invalidate affected cached decisions instead of relabeling old observations as valid—without unnecessarily invalidating unaffected children when only parent metadata changes.
- **Order-independent relation updates**: Incoming authoritative evidence may reveal relationships absent during earlier observations; recompute affected decisions from both incoming and stored facts, and reassess blocking premises on deferred retries rather than blindly replaying a stale action.
- **Wrapper-level physical duplication**: Deduplication follows the retained representation, not business identity: a changing HTTP envelope or metadata wrapper can silently recopy unchanged bytes in another store even when extracted-content versions deduplicate them. Compare physical rows and bytes across all persistent stores (tables, Artifacts, Capture bodies, files) across unchanged rechecks, metadata edits, and rollbacks to prior content; do not store volatile observations, aliases, or derived views as independent content without an independent consumer.

## Coverage and progress

- **Verify pagination and filter contracts**: Confirm that server filters or date ranges are actually honored before using them to partition a capped listing. Never treat an unexplained empty or repeated page as authoritative exhaustion.
- **Scope before reconciling removals or edits**: Reconcile removals only against a completed, comparable replacement scope (visibility and time window established first). A listing hint may reveal membership changes without reflecting edits inside listed items; check whether content updates need a separate observation path.
- **Avoid head-of-line blocking**: When one dependency fails or is backed off, keep independent pending work progressing rather than stalling the queue. Judge progress and capacity against backlog, bursts, and time to commit—not request counts or averages alone.

## Composed validation

- **Silent-skip blind spots**: Skipped or unscheduled work often produces neither a request nor an error; always trace producer state transitions through the actual consumer's selection query. Verification of a fresh path does not certify a reuse/recheck path (or vice versa) unless they share the exact code path and invariant.
- **Deployment transformations and bypassed paths**: Include deployment transformations (path/base rewriting, CSP, proxy routing) when they affect consumers; a substitute test path cannot certify connections it bypasses, so record those limits explicitly.
- **Async ordering and superseded views**: In async consumers or concurrent updates, bind results to the request intent and snapshot that triggered them so delayed completion never overwrites a newer selected view. Verify superseded states no longer leak into current consumer queries while intentionally selected historical snapshots retain their own scopes.
