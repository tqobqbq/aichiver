# Unstructured

## Sources checked

- Official docs, document elements and metadata: <https://docs.unstructured.io/ui/document-elements>
- Official docs, open-source partitioning: <https://docs.unstructured.io/open-source/core-functionality/partitioning>

## Useful ideas for WebArchiver

- Unstructured partitions raw documents into typed elements such as titles, narrative text, list items and tables, rather than treating every source as one opaque text blob.
- Elements carry stable-ish identity, text and metadata. The important architectural idea for WebArchiver is not to copy all text into every review surface, but to preserve typed, compact evidence about what was extracted and where it came from.
- Partitioning lets downstream systems decide which element types are useful for a task. For generated crawlers, the analogous question is whether a run produced useful records, structured fields, readable low-noise text, useful-text digests and stable record identity evidence.

## WebArchiver mapping

- `saved_information_summary.profile=generated-crawler-saved-information-summary-v1` remains the per-run compact review surface for useful generated-crawler output.
- `GET /api/generated-scripts/saved-information-scorecard` now returns `unstructured-inspired-generated-saved-information-profile-v1`, aggregating recent run summaries into counts and profiles for saved records, structured fields, readability signals, useful-text digests, near-duplicate fingerprints, record identity evidence, failed quality metrics and failed schema fields.
- The scorecard intentionally reads existing summaries, not raw trial payloads. It does not return raw URLs, raw saved values, raw text, provenance blobs or document elements.

## Boundaries

- Unstructured is a document ingestion and preprocessing library/service. WebArchiver is not embedding Unstructured or adopting its element schema here.
- The new profile is a compact review and runtime-learning signal. It is not an element store, entity resolver, template deduplication decision or automatic generated-script promotion gate.
- Summed unique digest counts are per-run summary counts. Because raw digest values are not copied into the aggregate, the scorecard does not claim global unique digest cardinality.
