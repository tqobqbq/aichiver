# Search / Indexing v2 MVP Implementation Plan

> **For agentic workers:** This plan tracks the first implemented Search / Indexing v2 slice. Future work should continue with TDD and avoid DB migrations unless the schema decision is explicit.

**Goal:** Upgrade the basic capture search layer so indexed documents can carry readable text, structured fields, topic metadata, script-version metadata, result snippets, filters, topic-aware ranking, and content-signature deduplication while keeping existing search callers compatible.

**Architecture:** Reuse `capture_search_documents` and store v2 search metadata inside `indexed_fields_json` instead of changing DDL. Keep `document` as the broad full-text compatibility surface, while service-layer matching understands nested readable, structured, topic, and script metadata. Search filters are expressed through `SearchFilters` and currently applied in service code after indexed rows are loaded.

**Tech Stack:** Python 3.11, SQLAlchemy ORM query surface, pytest unit tests.

---

### Implemented Scope

- [x] Added `build_capture_search_document()` support for:
  - `readable_text`
  - `structured_fields`
  - `topics`
  - `script_version`
  - existing `content_hash` as the content signature.
- [x] Extended `SearchFilters` with:
  - `capture_kind`
  - `url_contains`
  - `url_id`
  - `script_version`
- [x] Extended indexed search serialization to:
  - match nested fields such as `structured_fields.title`
  - rank readable text and structured field matches separately from raw response body matches
  - add a topic score bonus when a topic is supplied
  - return bounded snippets from the first matched indexed field
  - optionally deduplicate sorted results by `content_hash`.
  - include `rank_diagnostics` with field weights, field score, topic bonus, and total rank.
  - include per-kept-result deduplication diagnostics with dropped duplicate capture ids/kinds/ranks when content-hash deduplication removes rows.
- [x] Preserved existing `search_captures(db, query_text)` behavior for current callers.
- [x] Added `/api/search` response audit echo for resolved v2 controls:
  - non-empty `filters` for `capture_kind`, `url_contains`, `url_id`, and `script_version`
  - `topic`
  - `deduplicate`.

### Key Decisions

- **No DDL in this slice.** The v2 payload is carried in `indexed_fields_json` because the user scope asked to avoid migrations unless necessary.
- **Readable text is distinct from raw response body.** `response_body` remains available for compatibility, while `readable_text` gets a stronger ranking weight than raw HTML/body text.
- **Structured fields stay nested.** Search result matched fields use dotted names such as `structured_fields.title`, making snippets and ranking explainable without a new table.
- **Topic-aware ranking is additive.** When a topic is supplied and indexed topic metadata has a numeric score, the rank receives a score-derived bonus and result metadata includes `topic` and `topic_score`.
- **Deduplication happens after sorting.** The highest ranked/newest result for a `content_hash` is kept, preserving compatibility for callers that do not request deduplication.

### Current Limitations

- The database still uses `document.ilike(...)` as the query prefilter. This is compatible but not a real full-text index.
- `script_version`, topic, and nested structured filters are service-layer filters, not database-indexed predicates.
- Script-owned structured result tables are not queried yet; this slice only indexes structured fields passed into the capture search payload.
- Topic selection, script-version filtering, URL filtering, capture-kind filtering, and deduplication are now exposed through the HTTP search route.
- The HTTP route now echoes resolved v2 controls in the response so callers and tests can audit which filters were applied.
- Deduplication uses `content_hash`; if a future content signature differs from artifact hash semantics, the schema/API should name that explicitly.
- Rank and deduplication diagnostics are result-level, not a separate aggregate report. Results expose `rank_diagnostics`; kept deduplicated rows expose `deduplication` only when duplicates were actually dropped.

### Next Steps

- [x] Add route/API support for `capture_kind`, `url_contains`, `url_id`, `script_version`, `topic`, and `deduplicate`.
- [x] Echo route-level v2 controls in `/api/search` responses for auditability.
- [ ] Promote frequently used v2 filters to DB-backed predicates or a proper full-text/search backend.
- [ ] Feed script-saved structured records into `build_capture_search_document()` from the script persistence layer.
- [ ] Define a stable content signature contract distinct from artifact storage hashes if needed.
- [x] Add search diagnostics explaining rank components and dedup decisions.

### Verification

- `pytest tests/unit/test_search_indexing_v2.py -q` passed.
- `pytest tests/unit/test_search_indexing.py tests/unit/test_search_service.py tests/unit/test_search_routes.py tests/unit/test_search_indexing_v2.py -q` passed.
- `pytest tests/unit/test_search_routes.py -q` passed after adding route response audit echo tests.
- `pytest tests/unit/test_search_indexing_v2.py::test_search_captures_filters_by_capture_url_script_and_deduplicates_content_hash -q` failed before diagnostics with `KeyError: 'rank_diagnostics'`, then passed after adding rank and dedup diagnostics.
- `pytest tests/unit/test_search_indexing_v2.py tests/unit/test_search_routes.py tests/unit/test_search_service.py tests/unit/test_search_indexing.py -q` passed after updating legacy exact-result assertions for `rank_diagnostics`.
