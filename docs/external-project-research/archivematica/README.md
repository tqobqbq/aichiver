# Archivematica / PREMIS

## Basic Information

- Type: digital preservation workflow / AIP metadata packaging
- Mainline: 1, Wayback-like preservation and replay evidence
- Official docs: <https://www.archivematica.org/docs/latest/user-manual/metadata/premis/>
- PREMIS standard: <https://www.loc.gov/standards/premis/>

## Why It Matters

WebArchiver already has content-addressed artifacts, WARC/WACZ export descriptors, payload digest lookup, fixity sampling, storage inventory audit, OCFL-inspired lifecycle planning, and LOCKSS-inspired replica quorum planning. The missing preservation layer is an explicit audit trail for actions taken on preserved objects: ingestion, fixity checks, format identification, replication, repair, deletion approval, WARC export, WACZ export, and revisit reference selection.

Archivematica is useful because it treats PREMIS preservation metadata as operational evidence rather than prose. PREMIS separates object, event, agent, and rights entities; preservation events carry identifiers, type, datetime, outcome, detail, and links to affected objects and responsible agents. Archivematica packages that preservation metadata into AIP metadata, commonly through METS with PREMIS event and agent evidence.

## WebArchiver Decision

WebArchiver should not put a full PREMIS/METS object model into hot capture tables. The immediate integration is a capacity and row-contract plan for a compact append-only event ledger:

- `capture_preservation_event_log_capacity_plan()`
- `GET /api/captures/preservation-event-log-capacity-plan`
- `premis-archivematica-inspired-preservation-event-log-capacity-plan-v1`
- `event_log_model=append_only_compact_preservation_event_ledger`

The plan sizes `estimated_annual_event_count`, `estimated_retained_event_count`, retained event log bytes, `daily_event_window`, hot partitions, `event_type_registry`, `agent_registry`, and shard pressure. Sharding uses `event_day_plus_object_digest_prefix` so future writes can append by event day and object identity without exposing raw URLs, payloads, or artifact paths.

## Row Contract

`premis_entity_mapping` maps PREMIS-inspired object, event, agent, and rights concepts:

- object: payload, WARC, WACZ, or manifest object digest
- event: append-only preservation action
- agent: software, operator role, or storage backend identifier
- rights: compact access, retention, and deletion policy reference

`event_row_shape` keeps only compact evidence: preservation event id, event day, object digest prefix, object identifier digest, event type, event datetime, event outcome, event detail bucket, linking agent identifier, linking object identifier, related capture kind/id, artifact kind/id, payload digest prefix, and object size bucket.

`preservation_event_boundaries.reference_model=premis_object_event_agent_rights` and `preservation_event_boundaries.implementation_reference=archivematica_premis_event_agent_metadata`. Event types are controlled through `event_type_registry`; agents are controlled through `agent_registry`.

## Boundaries

- `capacity_plan_only`
- `contract_plan_only`
- `not_runtime_event_writer`
- `not_full_premis_store`
- `not_mets_writer`
- `not_format_registry`
- `not_rights_management_system`
- `not_payload_fixity_verifier`
- `not_repair_execution`
- `not_access_control_decision`
- `raw_urls_not_returned`
- `payload_bytes_not_returned`
- `artifact_paths_not_returned`
- `raw_event_detail_not_returned`
- `operator_identity_not_returned`

The endpoint does not write PREMIS XML, METS, AIPs, a format registry, a rights system, fixity verification, repair execution, or access-control decisions. It also does not return raw URL, payload bytes, artifact paths, raw event details, or operator identity.

## Recommended Borrowing Order

1. Keep PREMIS Object / Event / Agent / Rights as the reference vocabulary.
2. Start with an append-only compact ledger sized by expected object count, events per object per year, retention years, row bytes, event type count, agent count, hot partition days, and shard count.
3. Preserve event/agent evidence with stable identifiers and low-cardinality event outcome values.
4. Defer full PREMIS XML, METS writing, format registry integration, rights enforcement, and repair execution to separate runtime slices.

## References

- <https://www.archivematica.org/docs/latest/user-manual/metadata/premis/>
- <https://www.loc.gov/standards/premis/>
