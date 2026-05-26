from __future__ import annotations

import argparse
import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
import hashlib
import os
import json
from pathlib import Path
import re
import secrets
import sys
import time
from urllib.parse import ParseResult, quote, urlparse

import httpx
from sqlalchemy import text
from sqlalchemy import text as sa_text  # alias for new G2 CLI subcommands
import uvicorn

from webarchiver.ai.providers.claude import ClaudeProvider, ai_response_cache_maintenance_profile
from webarchiver.api.app import app
from webarchiver.api.runtime import archive_service
from webarchiver.application.storage_lifecycle import (
    approve_artifact_storage_deletion_plan,
    apply_artifact_storage_cost_allocation_rules,
    artifact_payload_contract_profile,
    artifact_storage_backend_capability_profile,
    artifact_storage_billing_reconciliation_profile,
    artifact_storage_cost_allocation_rule_profile,
    artifact_storage_cost_allocation_profile,
    artifact_storage_cost_observation_profile,
    artifact_storage_deletion_approval_status,
    artifact_storage_deletion_plan,
    artifact_storage_deletion_plan_page,
    artifact_storage_immutable_write_policy_audit,
    artifact_storage_immutable_write_policy_audit_page,
    artifact_storage_inventory_manifest_ledger_reconciliation_profile,
    artifact_storage_inventory_manifest_profile,
    artifact_storage_inventory_audit_plan,
    artifact_storage_invoice_line_summary_profile,
    artifact_storage_missing_reference_profile,
    artifact_storage_object_lock_readiness_profile,
    artifact_storage_object_lock_verification_profile,
    artifact_storage_ocfl_lifecycle_plan,
    artifact_storage_payload_fixity_sample_profile,
    artifact_storage_payload_fixity_work_item_liveness_profile,
    artifact_storage_payload_fixity_verifier_profile,
    artifact_storage_price_table_profile,
    artifact_storage_reference_profile,
    audit_artifact_storage,
    cleanup_orphan_artifacts,
    cleanup_orphan_artifacts_for_deletion_plan_page,
    enqueue_artifact_storage_payload_fixity_work_items,
    heartbeat_artifact_storage_payload_fixity_work_item,
    record_artifact_storage_billing_reconciliation,
    record_artifact_storage_cost_allocation,
    record_artifact_storage_cost_allocation_rule,
    record_artifact_storage_invoice_line_summary,
    record_artifact_storage_payload_fixity_result_ledger,
    record_artifact_storage_price_version,
    record_artifact_storage_inventory_manifest_run,
    reclaim_expired_artifact_storage_payload_fixity_work_items,
    repair_missing_artifact_storage_references,
    renew_artifact_storage_payload_fixity_work_item_claim,
    verify_next_artifact_storage_payload_fixity_work_item,
)
from webarchiver.db.session import SessionLocal
from webarchiver.readiness import build_ai_provider_status, build_readiness_snapshot
from webarchiver.search.indexing import (
    acquire_search_index_worker_lease,
    claim_next_search_index_worker_fleet_target,
    claim_next_search_index_work_item,
    complete_search_index_worker_fleet_target,
    deliver_next_search_index_work_item_alert_notification,
    deliver_search_index_work_item_alert_webhook,
    enqueue_missing_capture_search_index_work_items,
    enqueue_capture_search_index_work_item,
    enqueue_search_index_work_item_alert_notification,
    expire_stale_search_index_worker_leases,
    heartbeat_search_index_work_item,
    process_claimed_search_index_work_item,
    process_next_search_index_work_item,
    reclaim_expired_search_index_worker_fleet_targets,
    reclaim_expired_search_index_work_items,
    rebuild_capture_search_documents,
    rebuild_search_documents,
    release_search_index_worker_lease,
    renew_search_index_work_item_claim,
    renew_search_index_worker_lease,
    record_search_index_work_item_worker_fleet_recommendation,
    record_search_index_worker_fleet_target,
    search_index_alert_notification_queue_profile,
    search_index_worker_fleet_recommendation_profile,
    search_index_worker_fleet_target_profile,
    search_index_worker_lease_liveness_profile,
    search_index_work_item_prometheus_alert_rules,
    search_index_work_item_prometheus_metrics,
    search_index_work_item_liveness_alert_profile,
    search_index_work_item_liveness_profile,
    search_index_work_item_runbook_profile,
    search_index_work_item_slo_profile,
    search_index_work_item_worker_fleet_profile,
    search_index_work_queue_alert_profile,
    search_index_work_queue_lag_profile,
)
from webarchiver.settings import get_settings

_SENSITIVE_KEY_MARKERS = ("api_key", "secret", "token", "password")
_SENSITIVE_CONFIG_FIELDS = {
    "database_url",
    "trial_database_url",
    "secret_key",
    "s3_access_key_id",
    "s3_secret_access_key",
}
_SECRET_VALUE_PATTERN = re.compile(
    r"(sk-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35})"
)
_AI_PROVIDER_SMOKE_SNAPSHOT = {
    "url": "https://example.com/webarchiver-smoke",
    "title": "WebArchiver AI provider smoke",
    "text": "A small deterministic page snapshot used to verify the configured LLM provider path.",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="WebArchiver CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve_parser = subparsers.add_parser("serve", help="Run the API server")
    serve_parser.add_argument("--host", default=None)
    serve_parser.add_argument("--port", type=int, default=None)

    subparsers.add_parser("print-config", help="Print resolved configuration")
    subparsers.add_parser("ai-provider-status", help="Print sanitized AI provider configuration status")
    subparsers.add_parser("ai-provider-smoke", help="Call the configured AI provider with a small smoke prompt")
    ai_response_cache_parser = subparsers.add_parser(
        "ai-response-cache-maintenance",
        help="Inspect and optionally remove invalid local JSON AI response cache entries",
    )
    ai_response_cache_parser.add_argument("--cache-dir", default=None)
    ai_response_cache_parser.add_argument("--ttl-seconds", type=int, default=None)
    ai_response_cache_parser.add_argument("--max-entry-bytes", type=int, default=None)
    ai_response_cache_parser.add_argument("--limit", type=int, default=100)
    ai_response_cache_parser.add_argument("--apply", action="store_true")
    subparsers.add_parser("productization-gate", help="Run the productization release gate checks")
    subparsers.add_parser("generate-secret-key", help="Generate a WEBARCHIVER_SECRET_KEY value")
    subparsers.add_parser("readiness-snapshot", help="Print readiness snapshot from the configured database")
    subparsers.add_parser(
        "bootstrap",
        help="Create tables, seed codebooks, and register baseline scripts",
    )
    archive_url_parser = subparsers.add_parser(
        "archive-url",
        help="Archive a single URL end-to-end (capture + persist + render readiness)",
    )
    archive_url_parser.add_argument("url", help="URL to archive")
    archive_url_parser.add_argument(
        "--proxy-id",
        type=int,
        default=None,
        help="Optional crawl_proxy id to route the capture through",
    )
    archive_url_parser.add_argument(
        "--save-render",
        default=None,
        help="If set, render the resulting capture and save the HTML to this path",
    )
    replay_capture_parser = subparsers.add_parser(
        "replay-capture",
        help="Render a stored capture and print or save the resulting HTML",
    )
    replay_capture_parser.add_argument(
        "--kind",
        default="get",
        choices=("get", "post"),
        help="Capture kind (default: get)",
    )
    replay_capture_parser.add_argument("--id", dest="capture_id", type=int, required=True)
    replay_capture_parser.add_argument(
        "--output",
        default=None,
        help="If set, write the rendered HTML to this file path instead of stdout",
    )
    seed_topic_parser = subparsers.add_parser(
        "seed-topic",
        help="Archive every seed_url from the active topic profile (config/topic-profile.json)",
    )
    seed_topic_parser.add_argument(
        "--reset",
        action="store_true",
        help="Truncate topic_frontier_states, frontier_ready_queue, and frontier_attempts before seeding",
    )
    frontier_loop_parser = subparsers.add_parser(
        "frontier-loop",
        help="Run FrontierRunner.run_next() in a loop with simple progress output",
    )
    frontier_loop_parser.add_argument(
        "--max-iterations",
        type=int,
        default=200,
        help="Stop after this many successful run_next() calls (default 200)",
    )
    frontier_loop_parser.add_argument(
        "--max-seconds",
        type=float,
        default=600.0,
        help="Stop after this many seconds (default 600 = 10 min)",
    )
    frontier_loop_parser.add_argument(
        "--progress-every",
        type=int,
        default=10,
        help="Print a one-line progress digest every N iterations (default 10)",
    )
    frontier_loop_parser.add_argument(
        "--idle-sleep-seconds",
        type=float,
        default=2.0,
        help="Sleep this long when run_next returns no candidates before retrying (default 2s)",
    )
    subparsers.add_parser(
        "topic-summary",
        help="Print frontier topology and topic score distribution for the active topic profile",
    )
    generate_extractor_parser = subparsers.add_parser(
        "generate-extractor",
        help="Use the configured AI provider to analyze sample captures and generate a site-specific extractor script",
    )
    generate_extractor_parser.add_argument(
        "--apex",
        dest="apex_domain",
        default=None,
        help="Apex hostname this extractor targets (e.g. baka-tsuki.org). Used for router registration.",
    )
    generate_extractor_parser.add_argument(
        "--capture-id",
        dest="capture_ids",
        type=int,
        action="append",
        required=True,
        help="get_captures.id to feed as a sample. Repeat to pass multiple samples.",
    )
    generate_extractor_parser.add_argument(
        "--trial-url",
        dest="trial_urls",
        action="append",
        default=None,
        help="URL the generated extractor should be trial-evaluated against. Repeat for multiple.",
    )
    generate_extractor_parser.add_argument(
        "--script-name",
        dest="suggested_script_name",
        default=None,
        help="Optional snake_case suggested name for the generated script module.",
    )
    generate_extractor_parser.add_argument(
        "--use-generated-spec",
        action="store_true",
        help="Use the Generated Spec v1 pipeline (typed schema + repair attempts) instead of legacy generate().",
    )
    generate_extractor_parser.add_argument(
        "--summarize-samples",
        action="store_true",
        help="Have the AI provider summarize each sample first (extra LLM calls, more grounded prompt).",
    )
    run_topic_parser = subparsers.add_parser(
        "run-topic",
        help="Integrated entrypoint: seed-topic + frontier-loop + auto generate-extractor for top apex domains",
    )
    run_topic_parser.add_argument(
        "--max-seconds",
        type=float,
        default=600.0,
        help="Time budget for the frontier loop phase (default 600s)",
    )
    run_topic_parser.add_argument(
        "--max-iterations",
        type=int,
        default=100,
        help="Iteration budget for the frontier loop phase (default 100)",
    )
    run_topic_parser.add_argument(
        "--reset",
        action="store_true",
        help="Wipe topic_frontier_states / frontier_ready_queue / frontier_attempts before seeding",
    )
    run_topic_parser.add_argument(
        "--no-seed",
        action="store_true",
        help="Skip the seed-topic phase (assume topic_frontier_states already populated)",
    )
    run_topic_parser.add_argument(
        "--no-extractor",
        action="store_true",
        help="Skip the AI extractor generation phase after the frontier loop",
    )
    run_topic_parser.add_argument(
        "--extractor-top-apex",
        type=int,
        default=2,
        help="How many top apex domains (by capture count) should get an auto-generated extractor (default 2)",
    )
    run_topic_parser.add_argument(
        "--extractor-min-captures",
        type=int,
        default=2,
        help="Minimum captures required for an apex to qualify for auto extractor generation (default 2)",
    )
    background_maintenance_parser = subparsers.add_parser(
        "background-maintenance-daemon",
        help="Run the background maintenance loops outside the API server",
    )
    background_maintenance_parser.add_argument(
        "--max-run-seconds",
        type=float,
        default=None,
        help="Stop after this many seconds; intended for smoke tests",
    )
    background_maintenance_parser.add_argument(
        "--respect-enabled-env",
        action="store_true",
        help="Do not force-enable maintenance when WEBARCHIVER_BACKGROUND_MAINTENANCE_ENABLED is unset",
    )
    storage_parser = subparsers.add_parser(
        "storage-audit",
        help="Audit artifact storage for DB-unreferenced orphan objects",
    )
    storage_parser.add_argument("--prefix", default=None, help="Only inspect storage keys under this prefix")
    storage_parser.add_argument("--limit", type=int, default=100, help="Maximum orphan keys to return or delete")
    storage_parser.add_argument(
        "--min-age-seconds",
        type=int,
        default=0,
        help="Only include orphan keys with artifact created_at at least this old in deletion plans or deletes",
    )
    storage_parser.add_argument("--delete", action="store_true", help="Delete the reported orphan keys")
    storage_parser.add_argument(
        "--require-approved-plan-id",
        default=None,
        help="Require a matching approved artifact deletion plan id before --delete can remove objects",
    )
    storage_parser.add_argument(
        "--approved-plan-page",
        default=None,
        help="Read an approved paged deletion-plan JSON file and delete only that page's current matching candidates",
    )
    storage_parser.add_argument(
        "--deletion-plan",
        action="store_true",
        help="Print a dry-run orphan artifact deletion plan without deleting objects",
    )
    storage_parser.add_argument(
        "--page",
        action="store_true",
        help="Use paged storage listing for --deletion-plan instead of listing all keys",
    )
    storage_parser.add_argument("--cursor", default=None, help="Opaque storage page cursor for --deletion-plan --page")
    storage_parser.add_argument(
        "--reference-profile",
        action="store_true",
        help="Print active artifact reference counts by content-addressed storage key",
    )
    storage_parser.add_argument(
        "--payload-contract-profile",
        action="store_true",
        help="Print metadata-only unified payload contract gaps across artifact and generated payload ledgers",
    )
    storage_parser.add_argument(
        "--cost-observation-profile",
        action="store_true",
        help="Print metadata-only observed storage object, byte, fixity, and inventory cost signals",
    )
    storage_parser.add_argument(
        "--storage-price-usd-per-gib-month",
        type=float,
        default=None,
        help="Operator-supplied storage price for --cost-observation-profile non-authoritative estimates",
    )
    storage_parser.add_argument(
        "--request-price-usd-per-million-operations",
        type=float,
        default=None,
        help="Operator-supplied request operation price for --cost-observation-profile estimates",
    )
    storage_parser.add_argument(
        "--inventory-scan-price-usd-per-million-objects",
        type=float,
        default=None,
        help="Operator-supplied inventory scan price for --cost-observation-profile estimates",
    )
    storage_parser.add_argument(
        "--fixity-read-price-usd-per-gib",
        type=float,
        default=None,
        help="Operator-supplied fixity payload read price for --cost-observation-profile estimates",
    )
    storage_parser.add_argument(
        "--storage-price-version-record",
        action="store_true",
        help="Record an operator-governed artifact storage price version ledger row",
    )
    storage_parser.add_argument(
        "--storage-price-table-profile",
        action="store_true",
        help="Print bounded artifact storage price version table profile",
    )
    storage_parser.add_argument(
        "--storage-billing-reconciliation-record",
        action="store_true",
        help="Record provider billing summary reconciliation against storage price versions and observed metadata",
    )
    storage_parser.add_argument(
        "--storage-billing-reconciliation-profile",
        action="store_true",
        help="Print bounded artifact storage billing reconciliation ledger profile",
    )
    storage_parser.add_argument(
        "--storage-invoice-line-summary-record",
        action="store_true",
        help="Record compact artifact storage provider invoice line summary metadata",
    )
    storage_parser.add_argument(
        "--storage-invoice-line-summary-profile",
        action="store_true",
        help="Print bounded artifact storage invoice line summary ledger profile",
    )
    storage_parser.add_argument(
        "--storage-cost-allocation-record",
        action="store_true",
        help="Record compact artifact storage cost allocation metadata",
    )
    storage_parser.add_argument(
        "--storage-cost-allocation-profile",
        action="store_true",
        help="Print bounded artifact storage cost allocation ledger profile",
    )
    storage_parser.add_argument(
        "--storage-cost-allocation-rule-record",
        action="store_true",
        help="Record compact artifact storage cost allocation rule metadata",
    )
    storage_parser.add_argument(
        "--storage-cost-allocation-rule-profile",
        action="store_true",
        help="Print bounded artifact storage cost allocation rule profile",
    )
    storage_parser.add_argument(
        "--storage-cost-allocation-rules-apply",
        action="store_true",
        help="Apply active artifact storage cost allocation rules to a billing reconciliation",
    )
    storage_parser.add_argument("--storage-price-provider", default=None, help="Storage price provider, such as aws")
    storage_parser.add_argument("--storage-price-backend", default=None, help="Storage backend for price version")
    storage_parser.add_argument("--storage-price-class", default=None, help="Storage class for price version")
    storage_parser.add_argument("--storage-price-region", default=None, help="Optional region for price version")
    storage_parser.add_argument("--storage-price-version", default=None, help="Operator price version label")
    storage_parser.add_argument("--storage-price-currency", default="USD", help="Currency for storage price version")
    storage_parser.add_argument("--storage-price-effective-from", default=None, help="ISO datetime price effective start")
    storage_parser.add_argument("--storage-price-effective-to", default=None, help="ISO datetime price effective end")
    storage_parser.add_argument("--storage-price-source", default=None, help="Optional source label for price version")
    storage_parser.add_argument("--storage-price-status", default="active", help="Price version status")
    storage_parser.add_argument("--storage-billing-period-start", default=None, help="ISO datetime billing period start")
    storage_parser.add_argument("--storage-billing-period-end", default=None, help="ISO datetime billing period end")
    storage_parser.add_argument("--storage-provider-billed-cost", type=float, default=None, help="Provider billed cost summary")
    storage_parser.add_argument(
        "--storage-billing-use-invoice-line-summaries",
        action="store_true",
        help="Derive provider billed cost from compact artifact storage invoice line summaries",
    )
    storage_parser.add_argument("--storage-billing-source", default=None, help="Optional provider billing summary source")
    storage_parser.add_argument("--storage-reconciliation-status", default=None, help="Filter billing reconciliation profile by status")
    storage_parser.add_argument("--storage-invoice-source-identifier", default=None, help="Raw invoice source id; only hash prefix is stored")
    storage_parser.add_argument("--storage-invoice-line-identifier", default=None, help="Raw invoice line id; only hash prefix is stored")
    storage_parser.add_argument("--storage-invoice-line-kind", default=None, help="Low-cardinality invoice line kind")
    storage_parser.add_argument("--storage-invoice-usage-unit", default=None, help="Invoice usage unit")
    storage_parser.add_argument("--storage-invoice-usage-quantity", type=float, default=None, help="Invoice usage quantity")
    storage_parser.add_argument("--storage-invoice-billed-cost", type=float, default=None, help="Invoice line billed cost")
    storage_parser.add_argument("--storage-invoice-line-status", default="recorded", help="Invoice line status")
    storage_parser.add_argument("--storage-invoice-source", default=None, help="Optional invoice line source label")
    storage_parser.add_argument("--storage-cost-scope-kind", default=None, help="Cost allocation scope kind")
    storage_parser.add_argument("--storage-cost-scope-identifier", default=None, help="Raw cost allocation scope id; only hash prefix is stored")
    storage_parser.add_argument("--storage-allocation-ratio", type=float, default=None, help="Allocation ratio between 0 and 1")
    storage_parser.add_argument("--storage-allocation-basis", default="operator_supplied_ratio", help="Cost allocation basis")
    storage_parser.add_argument("--storage-reconciliation-key-hash-prefix", default=None, help="Optional reconciliation key hash prefix")
    storage_parser.add_argument("--storage-allocation-source-cost", type=float, default=None, help="Fallback source cost without reconciliation row")
    storage_parser.add_argument("--storage-allocation-source", default=None, help="Optional cost allocation source label")
    storage_parser.add_argument("--storage-allocation-rule-status", default="active", help="Cost allocation rule status")
    storage_parser.add_argument("--storage-allocation-rule-effective-from", default=None, help="ISO datetime allocation rule effective start")
    storage_parser.add_argument("--storage-allocation-rule-effective-to", default=None, help="ISO datetime allocation rule effective end")
    storage_parser.add_argument(
        "--missing-reference-profile",
        action="store_true",
        help="Print active DB artifact references whose storage key is missing from the backend listing",
    )
    storage_parser.add_argument(
        "--immutable-write-policy-audit",
        action="store_true",
        help="Print metadata-only content-addressed key shape and immutable write policy risks",
    )
    storage_parser.add_argument(
        "--inventory-audit-plan",
        action="store_true",
        help="Print an S3 Inventory-inspired offline artifact storage audit capacity plan",
    )
    storage_parser.add_argument(
        "--ocfl-lifecycle-plan",
        action="store_true",
        help="Print an OCFL-inspired content-addressed artifact lifecycle capacity plan",
    )
    storage_parser.add_argument(
        "--backend-capability-profile",
        action="store_true",
        help="Print the configured artifact storage backend capability profile",
    )
    storage_parser.add_argument(
        "--object-lock-verification-profile",
        action="store_true",
        help="Print bounded object-level retention/legal-hold metadata verification for active references",
    )
    storage_parser.add_argument(
        "--expected-object-count",
        type=int,
        default=1_000_000_000,
        help="Expected artifact object count for --inventory-audit-plan",
    )
    storage_parser.add_argument(
        "--expected-payload-object-count",
        type=int,
        default=1_000_000_000,
        help="Expected payload object count for --ocfl-lifecycle-plan",
    )
    storage_parser.add_argument(
        "--average-payload-bytes",
        type=int,
        default=65_536,
        help="Average payload bytes for --ocfl-lifecycle-plan",
    )
    storage_parser.add_argument(
        "--inventory-segment-object-count",
        type=int,
        default=1_000_000,
        help="Payload objects per sharded inventory segment for --ocfl-lifecycle-plan",
    )
    storage_parser.add_argument(
        "--average-inventory-entry-bytes",
        type=int,
        default=192,
        help="Average inventory entry bytes for --ocfl-lifecycle-plan",
    )
    storage_parser.add_argument(
        "--average-key-bytes",
        type=int,
        default=96,
        help="Average storage key bytes for --inventory-audit-plan",
    )
    storage_parser.add_argument(
        "--inventory-frequency",
        default="daily",
        help="Inventory cadence for --inventory-audit-plan: daily or weekly",
    )
    storage_parser.add_argument(
        "--shard-count",
        type=int,
        default=1024,
        help="Logical shard count for --inventory-audit-plan or --ocfl-lifecycle-plan",
    )
    storage_parser.add_argument(
        "--approve-plan",
        default=None,
        help="Read a deletion-plan JSON file and record approval metadata without deleting objects",
    )
    storage_parser.add_argument(
        "--approval-status",
        default=None,
        help="Print latest approval decision metadata for a deletion plan id without deleting objects",
    )
    storage_parser.add_argument(
        "--approval-status-plan",
        default=None,
        help="Read a deletion-plan JSON file and compare its id/digest with --approval-status metadata",
    )
    storage_parser.add_argument("--approved-by", default=None, help="Reviewer identity for --approve-plan")
    storage_parser.add_argument("--approval-note", default=None, help="Optional note for --approve-plan")

    search_index_parser = subparsers.add_parser(
        "search-reindex",
        help="Rebuild search documents from stored captures and generated useful payloads",
    )
    search_index_parser.add_argument("--limit", type=int, default=500, help="Maximum rows per document kind to index")

    search_index_enqueue_parser = subparsers.add_parser(
        "search-index-enqueue",
        help="Enqueue a capture into the durable search index work queue",
    )
    search_index_enqueue_parser.add_argument("--capture-kind", choices=["get", "post", "site_payload"], required=True)
    search_index_enqueue_parser.add_argument("--capture-id", type=int, required=True)
    search_index_enqueue_parser.add_argument("--source", default="manual_enqueue")

    search_index_work_item_parser = subparsers.add_parser(
        "search-index-work-item",
        help="Claim and process one durable search index work item",
    )
    search_index_work_item_parser.add_argument("--worker-id", default="search-index-worker-local-0")
    search_index_work_item_parser.add_argument("--visibility-timeout-seconds", type=int, default=300)
    search_index_work_item_parser.add_argument("--retry-delay-seconds", type=int, default=300)

    search_index_work_item_claim_next_parser = subparsers.add_parser(
        "search-index-work-item-claim-next",
        help="Claim one durable search index work item and return a one-time claim token",
    )
    search_index_work_item_claim_next_parser.add_argument("--worker-id", required=True)
    search_index_work_item_claim_next_parser.add_argument("--visibility-timeout-seconds", type=int, default=300)

    search_index_work_item_heartbeat_parser = subparsers.add_parser(
        "search-index-work-item-heartbeat",
        help="Record compact progress heartbeat for a claimed durable search index work item",
    )
    search_index_work_item_heartbeat_parser.add_argument("--work-item-id", type=int, required=True)
    search_index_work_item_heartbeat_parser.add_argument("--worker-id", required=True)
    search_index_work_item_heartbeat_parser.add_argument("--claim-token", required=True)
    search_index_work_item_heartbeat_parser.add_argument("--worker-stage", default="working")

    search_index_work_item_renew_parser = subparsers.add_parser(
        "search-index-work-item-renew",
        help="Renew the lease for a claimed durable search index work item",
    )
    search_index_work_item_renew_parser.add_argument("--work-item-id", type=int, required=True)
    search_index_work_item_renew_parser.add_argument("--worker-id", required=True)
    search_index_work_item_renew_parser.add_argument("--claim-token", required=True)
    search_index_work_item_renew_parser.add_argument("--visibility-timeout-seconds", type=int, default=300)

    search_index_work_item_process_claimed_parser = subparsers.add_parser(
        "search-index-work-item-process-claimed",
        help="Process a previously claimed durable search index work item using its claim token",
    )
    search_index_work_item_process_claimed_parser.add_argument("--work-item-id", type=int, required=True)
    search_index_work_item_process_claimed_parser.add_argument("--worker-id", required=True)
    search_index_work_item_process_claimed_parser.add_argument("--claim-token", required=True)
    search_index_work_item_process_claimed_parser.add_argument("--retry-delay-seconds", type=int, default=300)

    search_index_work_queue_lag_parser = subparsers.add_parser(
        "search-index-work-queue-lag-profile",
        help="Summarize durable search index work queue lag and retry pressure",
    )
    search_index_work_queue_lag_parser.add_argument("--limit", type=int, default=100)

    search_index_work_queue_alert_parser = subparsers.add_parser(
        "search-index-work-queue-alert-profile",
        help="Summarize durable search index work queue alert status",
    )
    search_index_work_queue_alert_parser.add_argument("--limit", type=int, default=100)
    search_index_work_queue_alert_parser.add_argument("--pending-due-warning-threshold", type=int, default=1)
    search_index_work_queue_alert_parser.add_argument("--pending-due-critical-threshold", type=int, default=100)
    search_index_work_queue_alert_parser.add_argument("--oldest-due-age-warning-seconds", type=int, default=300)
    search_index_work_queue_alert_parser.add_argument("--oldest-due-age-critical-seconds", type=int, default=1800)
    search_index_work_queue_alert_parser.add_argument("--retry-pending-warning-threshold", type=int, default=1)
    search_index_work_queue_alert_parser.add_argument("--retry-pending-critical-threshold", type=int, default=100)
    search_index_work_queue_alert_parser.add_argument("--claimed-expired-warning-threshold", type=int, default=1)
    search_index_work_queue_alert_parser.add_argument("--claimed-expired-critical-threshold", type=int, default=10)

    search_index_work_item_liveness_parser = subparsers.add_parser(
        "search-index-work-item-liveness-profile",
        help="Summarize claimed durable search index work item lease liveness",
    )
    search_index_work_item_liveness_parser.add_argument("--limit", type=int, default=100)
    search_index_work_item_liveness_parser.add_argument("--expiring-soon-seconds", type=int, default=60)
    search_index_work_item_liveness_parser.add_argument("--heartbeat-stale-after-seconds", type=int, default=120)

    search_index_worker_lease_acquire_parser = subparsers.add_parser(
        "search-index-worker-lease-acquire",
        help="Acquire or reactivate a durable search index worker lease",
    )
    search_index_worker_lease_acquire_parser.add_argument("--worker-id", required=True)
    search_index_worker_lease_acquire_parser.add_argument("--worker-group", default="default")
    search_index_worker_lease_acquire_parser.add_argument("--lease-duration-seconds", type=int, default=30)
    search_index_worker_lease_acquire_parser.add_argument("--heartbeat-interval-seconds", type=int, default=10)

    search_index_worker_lease_renew_parser = subparsers.add_parser(
        "search-index-worker-lease-renew",
        help="Renew a matching active durable search index worker lease",
    )
    search_index_worker_lease_renew_parser.add_argument("--worker-id", required=True)
    search_index_worker_lease_renew_parser.add_argument("--worker-group", default="default")
    search_index_worker_lease_renew_parser.add_argument("--lease-generation", type=int, required=True)

    search_index_worker_lease_release_parser = subparsers.add_parser(
        "search-index-worker-lease-release",
        help="Release a matching active durable search index worker lease",
    )
    search_index_worker_lease_release_parser.add_argument("--worker-id", required=True)
    search_index_worker_lease_release_parser.add_argument("--worker-group", default="default")
    search_index_worker_lease_release_parser.add_argument("--lease-generation", type=int, required=True)

    search_index_worker_lease_expire_stale_parser = subparsers.add_parser(
        "search-index-worker-lease-expire-stale",
        help="Mark expired active durable search index worker leases as expired",
    )
    search_index_worker_lease_expire_stale_parser.add_argument("--limit", type=int, default=100)
    search_index_worker_lease_expire_stale_parser.add_argument("--worker-group", default=None)

    search_index_worker_lease_liveness_parser = subparsers.add_parser(
        "search-index-worker-lease-liveness-profile",
        help="Summarize durable search index worker lease liveness",
    )
    search_index_worker_lease_liveness_parser.add_argument("--limit", type=int, default=100)
    search_index_worker_lease_liveness_parser.add_argument("--worker-group", default=None)

    search_index_work_item_worker_fleet_parser = subparsers.add_parser(
        "search-index-work-item-worker-fleet-profile",
        help="Summarize durable search index work item worker fleet readiness",
    )
    search_index_work_item_worker_fleet_parser.add_argument("--limit", type=int, default=100)
    search_index_work_item_worker_fleet_parser.add_argument("--expiring-soon-seconds", type=int, default=60)
    search_index_work_item_worker_fleet_parser.add_argument("--heartbeat-stale-after-seconds", type=int, default=120)
    search_index_work_item_worker_fleet_parser.add_argument("--target-ready-backlog-per-worker", type=int, default=50)
    search_index_work_item_worker_fleet_parser.add_argument("--max-recommended-worker-count", type=int, default=1000)

    search_index_work_item_worker_fleet_recommendation_record_parser = subparsers.add_parser(
        "search-index-work-item-worker-fleet-recommendation-record",
        help="Record a durable search index work item worker fleet recommendation",
    )
    search_index_work_item_worker_fleet_recommendation_record_parser.add_argument("--worker-group", default="default")
    search_index_work_item_worker_fleet_recommendation_record_parser.add_argument("--limit", type=int, default=100)
    search_index_work_item_worker_fleet_recommendation_record_parser.add_argument(
        "--expiring-soon-seconds", type=int, default=60
    )
    search_index_work_item_worker_fleet_recommendation_record_parser.add_argument(
        "--heartbeat-stale-after-seconds", type=int, default=120
    )
    search_index_work_item_worker_fleet_recommendation_record_parser.add_argument(
        "--target-ready-backlog-per-worker", type=int, default=50
    )
    search_index_work_item_worker_fleet_recommendation_record_parser.add_argument(
        "--max-recommended-worker-count", type=int, default=1000
    )
    search_index_work_item_worker_fleet_recommendation_record_parser.add_argument(
        "--force-record", action="store_true"
    )

    search_index_worker_fleet_recommendation_profile_parser = subparsers.add_parser(
        "search-index-worker-fleet-recommendation-profile",
        help="Summarize durable search index worker fleet recommendation ledger rows",
    )
    search_index_worker_fleet_recommendation_profile_parser.add_argument("--limit", type=int, default=100)
    search_index_worker_fleet_recommendation_profile_parser.add_argument("--worker-group", default=None)

    search_index_worker_fleet_target_record_parser = subparsers.add_parser(
        "search-index-worker-fleet-target-record",
        help="Record a durable search index worker fleet target handoff",
    )
    search_index_worker_fleet_target_record_parser.add_argument("--worker-group", default="default")
    search_index_worker_fleet_target_record_parser.add_argument("--recommendation-limit", type=int, default=100)
    search_index_worker_fleet_target_record_parser.add_argument("--current-worker-count", type=int, default=None)
    search_index_worker_fleet_target_record_parser.add_argument("--min-worker-count", type=int, default=0)
    search_index_worker_fleet_target_record_parser.add_argument("--max-worker-count", type=int, default=1000)
    search_index_worker_fleet_target_record_parser.add_argument("--force-record", action="store_true")

    search_index_worker_fleet_target_profile_parser = subparsers.add_parser(
        "search-index-worker-fleet-target-profile",
        help="Summarize durable search index worker fleet target ledger rows",
    )
    search_index_worker_fleet_target_profile_parser.add_argument("--limit", type=int, default=100)
    search_index_worker_fleet_target_profile_parser.add_argument("--worker-group", default=None)

    search_index_worker_fleet_target_claim_parser = subparsers.add_parser(
        "search-index-worker-fleet-target-claim-next",
        help="Claim the next pending search index worker fleet target for an external orchestrator",
    )
    search_index_worker_fleet_target_claim_parser.add_argument("--orchestrator-id", required=True)
    search_index_worker_fleet_target_claim_parser.add_argument("--worker-group", default=None)
    search_index_worker_fleet_target_claim_parser.add_argument("--visibility-timeout-seconds", type=int, default=300)

    search_index_worker_fleet_target_complete_parser = subparsers.add_parser(
        "search-index-worker-fleet-target-complete",
        help="Record external orchestrator completion for a claimed search index worker fleet target",
    )
    search_index_worker_fleet_target_complete_parser.add_argument("--target-id", type=int, required=True)
    search_index_worker_fleet_target_complete_parser.add_argument("--orchestrator-id", required=True)
    search_index_worker_fleet_target_complete_parser.add_argument("--claim-token", required=True)
    search_index_worker_fleet_target_complete_parser.add_argument(
        "--completion-status",
        choices=["applied", "failed", "rejected"],
        required=True,
    )
    search_index_worker_fleet_target_complete_parser.add_argument("--observed-worker-count", type=int, default=None)
    search_index_worker_fleet_target_complete_parser.add_argument("--error-kind", default=None)

    search_index_worker_fleet_target_reclaim_parser = subparsers.add_parser(
        "search-index-worker-fleet-target-reclaim",
        help="Reclaim expired claimed search index worker fleet targets",
    )
    search_index_worker_fleet_target_reclaim_parser.add_argument("--limit", type=int, default=100)
    search_index_worker_fleet_target_reclaim_parser.add_argument("--worker-group", default=None)

    search_index_worker_fleet_target_applier_daemon_parser = subparsers.add_parser(
        "search-index-worker-fleet-target-applier-daemon",
        help="Run a bounded dry-run search index worker fleet target applier loop",
    )
    search_index_worker_fleet_target_applier_daemon_parser.add_argument(
        "--orchestrator-id",
        default="search-worker-fleet-target-applier-local-0",
    )
    search_index_worker_fleet_target_applier_daemon_parser.add_argument("--worker-group", default=None)
    search_index_worker_fleet_target_applier_daemon_parser.add_argument(
        "--visibility-timeout-seconds", type=int, default=300
    )
    search_index_worker_fleet_target_applier_daemon_parser.add_argument(
        "--tick-interval-seconds", type=float, default=5.0
    )
    search_index_worker_fleet_target_applier_daemon_parser.add_argument(
        "--max-targets-per-tick", type=int, default=1
    )
    search_index_worker_fleet_target_applier_daemon_parser.add_argument("--max-ticks", type=int, default=None)
    search_index_worker_fleet_target_applier_daemon_parser.add_argument(
        "--complete-dry-run",
        action="store_true",
        help="Record dry-run targets as rejected instead of leaving them for claim expiry/reclaim",
    )
    search_index_worker_fleet_target_applier_daemon_parser.add_argument(
        "--observed-worker-count", type=int, default=None
    )
    search_index_worker_fleet_target_applier_daemon_parser.add_argument(
        "--advisory-lock-key",
        default=None,
        help="Optional PostgreSQL transaction advisory lock key for single-active applier execution",
    )
    search_index_worker_fleet_target_applier_daemon_parser.add_argument(
        "--apply-kubernetes-scale",
        action="store_true",
        help="Patch the Kubernetes Deployment scale subresource instead of dry-running targets",
    )
    search_index_worker_fleet_target_applier_daemon_parser.add_argument(
        "--apply-kubernetes-control-loop-scale",
        action="store_true",
        help="Run readiness/RBAC/reconciliation before patching the Kubernetes Deployment scale subresource",
    )
    search_index_worker_fleet_target_applier_daemon_parser.add_argument("--kubernetes-api-server-url", default=None)
    search_index_worker_fleet_target_applier_daemon_parser.add_argument("--kubernetes-namespace", default=None)
    search_index_worker_fleet_target_applier_daemon_parser.add_argument("--kubernetes-deployment-name", default=None)
    search_index_worker_fleet_target_applier_daemon_parser.add_argument(
        "--kubernetes-bearer-token-env",
        default=None,
        help="Environment variable containing the Kubernetes bearer token",
    )
    search_index_worker_fleet_target_applier_daemon_parser.add_argument(
        "--kubernetes-bearer-token-file",
        default=None,
        help="File containing the Kubernetes bearer token, such as a mounted ServiceAccount token",
    )
    search_index_worker_fleet_target_applier_daemon_parser.add_argument(
        "--kubernetes-insecure-skip-tls-verify",
        action="store_true",
    )
    search_index_worker_fleet_target_applier_daemon_parser.add_argument(
        "--require-bearer-token",
        action="store_true",
    )
    search_index_worker_fleet_target_applier_daemon_parser.add_argument(
        "--kubernetes-timeout-seconds", type=int, default=10
    )

    search_index_worker_fleet_target_kubernetes_scale_readiness_parser = subparsers.add_parser(
        "search-index-worker-fleet-target-kubernetes-scale-readiness-profile",
        help="Check local readiness for the search worker fleet Kubernetes scale applier",
    )
    search_index_worker_fleet_target_kubernetes_scale_readiness_parser.add_argument(
        "--kubernetes-api-server-url",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_readiness_parser.add_argument(
        "--kubernetes-namespace",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_readiness_parser.add_argument(
        "--kubernetes-deployment-name",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_readiness_parser.add_argument(
        "--kubernetes-bearer-token-env",
        default=None,
        help="Environment variable containing the Kubernetes bearer token",
    )
    search_index_worker_fleet_target_kubernetes_scale_readiness_parser.add_argument(
        "--kubernetes-bearer-token-file",
        default=None,
        help="File containing the Kubernetes bearer token, such as a mounted ServiceAccount token",
    )
    search_index_worker_fleet_target_kubernetes_scale_readiness_parser.add_argument(
        "--require-bearer-token",
        action="store_true",
    )
    search_index_worker_fleet_target_kubernetes_scale_readiness_parser.add_argument(
        "--kubernetes-insecure-skip-tls-verify",
        action="store_true",
    )
    search_index_worker_fleet_target_kubernetes_scale_readiness_parser.add_argument(
        "--kubernetes-timeout-seconds",
        type=int,
        default=10,
    )

    search_index_worker_fleet_target_kubernetes_scale_rbac_check_parser = subparsers.add_parser(
        "search-index-worker-fleet-target-kubernetes-scale-rbac-check",
        help="Call Kubernetes SelfSubjectAccessReview for the search worker fleet scale applier",
    )
    search_index_worker_fleet_target_kubernetes_scale_rbac_check_parser.add_argument(
        "--kubernetes-api-server-url",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_rbac_check_parser.add_argument(
        "--kubernetes-namespace",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_rbac_check_parser.add_argument(
        "--kubernetes-deployment-name",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_rbac_check_parser.add_argument(
        "--kubernetes-bearer-token-env",
        default=None,
        help="Environment variable containing the Kubernetes bearer token",
    )
    search_index_worker_fleet_target_kubernetes_scale_rbac_check_parser.add_argument(
        "--kubernetes-bearer-token-file",
        default=None,
        help="File containing the Kubernetes bearer token, such as a mounted ServiceAccount token",
    )
    search_index_worker_fleet_target_kubernetes_scale_rbac_check_parser.add_argument(
        "--kubernetes-insecure-skip-tls-verify",
        action="store_true",
    )
    search_index_worker_fleet_target_kubernetes_scale_rbac_check_parser.add_argument(
        "--kubernetes-timeout-seconds",
        type=int,
        default=10,
    )

    search_index_worker_fleet_target_kubernetes_scale_current_parser = subparsers.add_parser(
        "search-index-worker-fleet-target-kubernetes-scale-current-profile",
        help="Read the current Kubernetes Deployment scale subresource for the search worker fleet",
    )
    search_index_worker_fleet_target_kubernetes_scale_current_parser.add_argument(
        "--kubernetes-api-server-url",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_current_parser.add_argument(
        "--kubernetes-namespace",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_current_parser.add_argument(
        "--kubernetes-deployment-name",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_current_parser.add_argument(
        "--kubernetes-bearer-token-env",
        default=None,
        help="Environment variable containing the Kubernetes bearer token",
    )
    search_index_worker_fleet_target_kubernetes_scale_current_parser.add_argument(
        "--kubernetes-bearer-token-file",
        default=None,
        help="File containing the Kubernetes bearer token, such as a mounted ServiceAccount token",
    )
    search_index_worker_fleet_target_kubernetes_scale_current_parser.add_argument(
        "--kubernetes-insecure-skip-tls-verify",
        action="store_true",
    )
    search_index_worker_fleet_target_kubernetes_scale_current_parser.add_argument(
        "--kubernetes-timeout-seconds",
        type=int,
        default=10,
    )

    search_index_worker_fleet_target_kubernetes_scale_reconciliation_parser = subparsers.add_parser(
        "search-index-worker-fleet-target-kubernetes-scale-reconciliation-profile",
        help="Compare desired search worker count with the current Kubernetes Deployment scale",
    )
    search_index_worker_fleet_target_kubernetes_scale_reconciliation_parser.add_argument(
        "--desired-worker-count",
        type=int,
        required=True,
    )
    search_index_worker_fleet_target_kubernetes_scale_reconciliation_parser.add_argument(
        "--kubernetes-api-server-url",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_reconciliation_parser.add_argument(
        "--kubernetes-namespace",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_reconciliation_parser.add_argument(
        "--kubernetes-deployment-name",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_reconciliation_parser.add_argument(
        "--kubernetes-bearer-token-env",
        default=None,
        help="Environment variable containing the Kubernetes bearer token",
    )
    search_index_worker_fleet_target_kubernetes_scale_reconciliation_parser.add_argument(
        "--kubernetes-bearer-token-file",
        default=None,
        help="File containing the Kubernetes bearer token, such as a mounted ServiceAccount token",
    )
    search_index_worker_fleet_target_kubernetes_scale_reconciliation_parser.add_argument(
        "--kubernetes-insecure-skip-tls-verify",
        action="store_true",
    )
    search_index_worker_fleet_target_kubernetes_scale_reconciliation_parser.add_argument(
        "--kubernetes-timeout-seconds",
        type=int,
        default=10,
    )

    search_index_worker_fleet_target_kubernetes_scale_control_loop_parser = subparsers.add_parser(
        "search-index-worker-fleet-target-kubernetes-scale-control-loop-profile",
        help="Summarize read-only Kubernetes Deployment scale control-loop readiness and action",
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_parser.add_argument(
        "--desired-worker-count",
        type=int,
        required=True,
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_parser.add_argument(
        "--kubernetes-api-server-url",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_parser.add_argument(
        "--kubernetes-namespace",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_parser.add_argument(
        "--kubernetes-deployment-name",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_parser.add_argument(
        "--kubernetes-bearer-token-env",
        default=None,
        help="Environment variable containing the Kubernetes bearer token",
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_parser.add_argument(
        "--kubernetes-bearer-token-file",
        default=None,
        help="File containing the Kubernetes bearer token, such as a mounted ServiceAccount token",
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_parser.add_argument(
        "--require-bearer-token",
        action="store_true",
        help="Require either --kubernetes-bearer-token-env or --kubernetes-bearer-token-file",
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_parser.add_argument(
        "--kubernetes-insecure-skip-tls-verify",
        action="store_true",
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_parser.add_argument(
        "--kubernetes-timeout-seconds",
        type=int,
        default=10,
    )

    search_index_worker_fleet_target_kubernetes_scale_control_loop_apply_parser = subparsers.add_parser(
        "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply",
        help="Run one guarded Kubernetes Deployment scale control-loop apply step",
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_apply_parser.add_argument(
        "--desired-worker-count",
        type=int,
        required=True,
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_apply_parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually PATCH Kubernetes scale when the control-loop profile recommends patch_scale",
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_apply_parser.add_argument(
        "--kubernetes-api-server-url",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_apply_parser.add_argument(
        "--kubernetes-namespace",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_apply_parser.add_argument(
        "--kubernetes-deployment-name",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_apply_parser.add_argument(
        "--kubernetes-bearer-token-env",
        default=None,
        help="Environment variable containing the Kubernetes bearer token",
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_apply_parser.add_argument(
        "--kubernetes-bearer-token-file",
        default=None,
        help="File containing the Kubernetes bearer token, such as a mounted ServiceAccount token",
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_apply_parser.add_argument(
        "--require-bearer-token",
        action="store_true",
        help="Require either --kubernetes-bearer-token-env or --kubernetes-bearer-token-file",
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_apply_parser.add_argument(
        "--kubernetes-insecure-skip-tls-verify",
        action="store_true",
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_apply_parser.add_argument(
        "--kubernetes-timeout-seconds",
        type=int,
        default=10,
    )

    search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon_parser = subparsers.add_parser(
        "search-index-worker-fleet-target-kubernetes-scale-control-loop-daemon",
        help="Run a single-process Kubernetes Deployment scale control-loop",
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon_parser.add_argument(
        "--desired-worker-count",
        type=int,
        required=True,
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon_parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually PATCH Kubernetes scale when the control-loop recommends patch_scale",
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=30.0,
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon_parser.add_argument(
        "--kubernetes-api-server-url",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon_parser.add_argument(
        "--kubernetes-namespace",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon_parser.add_argument(
        "--kubernetes-deployment-name",
        default=None,
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon_parser.add_argument(
        "--kubernetes-bearer-token-env",
        default=None,
        help="Environment variable containing the Kubernetes bearer token",
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon_parser.add_argument(
        "--kubernetes-bearer-token-file",
        default=None,
        help="File containing the Kubernetes bearer token, such as a mounted ServiceAccount token",
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon_parser.add_argument(
        "--require-bearer-token",
        action="store_true",
        help="Require either --kubernetes-bearer-token-env or --kubernetes-bearer-token-file",
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon_parser.add_argument(
        "--kubernetes-insecure-skip-tls-verify",
        action="store_true",
    )
    search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon_parser.add_argument(
        "--kubernetes-timeout-seconds",
        type=int,
        default=10,
    )

    search_index_work_item_liveness_alert_parser = subparsers.add_parser(
        "search-index-work-item-liveness-alert-profile",
        help="Summarize claimed durable search index work item liveness alert status",
    )
    search_index_work_item_liveness_alert_parser.add_argument("--limit", type=int, default=100)
    search_index_work_item_liveness_alert_parser.add_argument("--expiring-soon-seconds", type=int, default=60)
    search_index_work_item_liveness_alert_parser.add_argument("--heartbeat-stale-after-seconds", type=int, default=120)
    search_index_work_item_liveness_alert_parser.add_argument(
        "--expiring-soon-warning-threshold", type=int, default=1
    )
    search_index_work_item_liveness_alert_parser.add_argument(
        "--expiring-soon-critical-threshold", type=int, default=100
    )
    search_index_work_item_liveness_alert_parser.add_argument("--expired-lease-warning-threshold", type=int, default=1)
    search_index_work_item_liveness_alert_parser.add_argument("--expired-lease-critical-threshold", type=int, default=10)
    search_index_work_item_liveness_alert_parser.add_argument("--missing-lease-warning-threshold", type=int, default=1)
    search_index_work_item_liveness_alert_parser.add_argument("--missing-lease-critical-threshold", type=int, default=5)
    search_index_work_item_liveness_alert_parser.add_argument("--stale-heartbeat-warning-threshold", type=int, default=1)
    search_index_work_item_liveness_alert_parser.add_argument("--stale-heartbeat-critical-threshold", type=int, default=10)
    search_index_work_item_liveness_alert_parser.add_argument("--missing-heartbeat-warning-threshold", type=int, default=1)
    search_index_work_item_liveness_alert_parser.add_argument("--missing-heartbeat-critical-threshold", type=int, default=10)
    search_index_work_item_liveness_alert_parser.add_argument(
        "--oldest-expired-lease-age-warning-seconds", type=int, default=300
    )
    search_index_work_item_liveness_alert_parser.add_argument(
        "--oldest-expired-lease-age-critical-seconds", type=int, default=1800
    )

    search_index_work_item_slo_parser = subparsers.add_parser(
        "search-index-work-item-slo-profile",
        help="Summarize durable search index work item queue and worker liveness SLO status",
    )
    search_index_work_item_slo_parser.add_argument("--limit", type=int, default=100)
    search_index_work_item_slo_parser.add_argument("--expiring-soon-seconds", type=int, default=60)
    search_index_work_item_slo_parser.add_argument("--heartbeat-stale-after-seconds", type=int, default=120)

    search_index_work_item_prometheus_parser = subparsers.add_parser(
        "search-index-work-item-prometheus-metrics",
        help="Render durable search index work item SLO status as Prometheus text metrics",
    )
    search_index_work_item_prometheus_parser.add_argument("--limit", type=int, default=100)
    search_index_work_item_prometheus_parser.add_argument("--expiring-soon-seconds", type=int, default=60)
    search_index_work_item_prometheus_parser.add_argument("--heartbeat-stale-after-seconds", type=int, default=120)

    subparsers.add_parser(
        "search-index-work-item-prometheus-alert-rules",
        help="Render Prometheus alert rule YAML for durable search index work item SLO metrics",
    )

    search_index_work_item_webhook_parser = subparsers.add_parser(
        "search-index-work-item-alert-webhook-notify",
        help="Dry-run or send low-cardinality search work item SLO alert payload to a webhook",
    )
    search_index_work_item_webhook_parser.add_argument("--webhook-url", default=None)
    search_index_work_item_webhook_parser.add_argument("--webhook-url-env", default=None)
    search_index_work_item_webhook_parser.add_argument("--webhook-url-file", default=None)
    search_index_work_item_webhook_parser.add_argument("--send", action="store_true")
    search_index_work_item_webhook_parser.add_argument("--allow-insecure-http", action="store_true")
    search_index_work_item_webhook_parser.add_argument("--min-status", choices=["warning", "critical"], default="warning")
    search_index_work_item_webhook_parser.add_argument("--timeout-seconds", type=int, default=5)
    search_index_work_item_webhook_parser.add_argument("--limit", type=int, default=100)
    search_index_work_item_webhook_parser.add_argument("--expiring-soon-seconds", type=int, default=60)
    search_index_work_item_webhook_parser.add_argument("--heartbeat-stale-after-seconds", type=int, default=120)

    search_index_work_item_alert_notification_enqueue_parser = subparsers.add_parser(
        "search-index-work-item-alert-notification-enqueue",
        help="Enqueue a low-cardinality search work item SLO alert notification for retryable delivery",
    )
    search_index_work_item_alert_notification_enqueue_parser.add_argument("--webhook-url", default=None)
    search_index_work_item_alert_notification_enqueue_parser.add_argument("--webhook-url-env", default=None)
    search_index_work_item_alert_notification_enqueue_parser.add_argument("--webhook-url-file", default=None)
    search_index_work_item_alert_notification_enqueue_parser.add_argument("--target-key", default="default")
    search_index_work_item_alert_notification_enqueue_parser.add_argument(
        "--allow-insecure-http", action="store_true"
    )
    search_index_work_item_alert_notification_enqueue_parser.add_argument(
        "--min-status", choices=["warning", "critical"], default="warning"
    )
    search_index_work_item_alert_notification_enqueue_parser.add_argument("--max-attempts", type=int, default=3)
    search_index_work_item_alert_notification_enqueue_parser.add_argument("--limit", type=int, default=100)
    search_index_work_item_alert_notification_enqueue_parser.add_argument(
        "--expiring-soon-seconds", type=int, default=60
    )
    search_index_work_item_alert_notification_enqueue_parser.add_argument(
        "--heartbeat-stale-after-seconds", type=int, default=120
    )

    search_index_work_item_alert_notification_deliver_parser = subparsers.add_parser(
        "search-index-work-item-alert-notification-deliver-next",
        help="Dry-run or deliver one due search work item SLO alert notification from the retry queue",
    )
    search_index_work_item_alert_notification_deliver_parser.add_argument("--webhook-url", default=None)
    search_index_work_item_alert_notification_deliver_parser.add_argument("--webhook-url-env", default=None)
    search_index_work_item_alert_notification_deliver_parser.add_argument("--webhook-url-file", default=None)
    search_index_work_item_alert_notification_deliver_parser.add_argument("--target-key", default="default")
    search_index_work_item_alert_notification_deliver_parser.add_argument("--send", action="store_true")
    search_index_work_item_alert_notification_deliver_parser.add_argument("--allow-insecure-http", action="store_true")
    search_index_work_item_alert_notification_deliver_parser.add_argument("--retry-delay-seconds", type=int, default=300)
    search_index_work_item_alert_notification_deliver_parser.add_argument("--timeout-seconds", type=int, default=5)

    search_index_work_item_alert_notification_daemon_parser = subparsers.add_parser(
        "search-index-work-item-alert-notification-delivery-daemon",
        help="Run a standalone retry-queue delivery loop for search work item SLO alert notifications",
    )
    search_index_work_item_alert_notification_daemon_parser.add_argument(
        "--worker-id",
        default="search-index-alert-notification-local-0",
        help="Stable alert notification delivery worker identity for summaries",
    )
    search_index_work_item_alert_notification_daemon_parser.add_argument("--webhook-url", default=None)
    search_index_work_item_alert_notification_daemon_parser.add_argument("--webhook-url-env", default=None)
    search_index_work_item_alert_notification_daemon_parser.add_argument("--webhook-url-file", default=None)
    search_index_work_item_alert_notification_daemon_parser.add_argument("--target-key", default="default")
    search_index_work_item_alert_notification_daemon_parser.add_argument("--send", action="store_true")
    search_index_work_item_alert_notification_daemon_parser.add_argument("--allow-insecure-http", action="store_true")
    search_index_work_item_alert_notification_daemon_parser.add_argument(
        "--retry-delay-seconds", type=int, default=300
    )
    search_index_work_item_alert_notification_daemon_parser.add_argument("--timeout-seconds", type=int, default=5)
    search_index_work_item_alert_notification_daemon_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=5.0,
        help="Seconds to sleep between alert notification delivery ticks",
    )
    search_index_work_item_alert_notification_daemon_parser.add_argument(
        "--max-notifications-per-tick",
        type=int,
        default=1,
        help="Maximum due alert notifications to deliver before sleeping between daemon ticks",
    )
    search_index_work_item_alert_notification_daemon_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )

    search_index_alert_notification_readiness_parser = subparsers.add_parser(
        "search-index-work-item-alert-notification-webhook-readiness-profile",
        help="Check local webhook configuration before sending search work item alert notifications",
    )
    search_index_alert_notification_readiness_parser.add_argument("--webhook-url", default=None)
    search_index_alert_notification_readiness_parser.add_argument("--webhook-url-env", default=None)
    search_index_alert_notification_readiness_parser.add_argument("--webhook-url-file", default=None)
    search_index_alert_notification_readiness_parser.add_argument("--allow-insecure-http", action="store_true")
    search_index_alert_notification_readiness_parser.add_argument("--timeout-seconds", type=int, default=5)

    search_index_work_item_alert_notification_queue_parser = subparsers.add_parser(
        "search-index-work-item-alert-notification-queue-profile",
        help="Summarize the search work item SLO alert notification retry queue",
    )
    search_index_work_item_alert_notification_queue_parser.add_argument("--limit", type=int, default=100)
    search_index_work_item_alert_notification_queue_parser.add_argument("--target-key", default=None)

    search_index_work_item_runbook_parser = subparsers.add_parser(
        "search-index-work-item-runbook-profile",
        help="Summarize operator runbook actions for durable search index work item SLO violations",
    )
    search_index_work_item_runbook_parser.add_argument("--limit", type=int, default=100)
    search_index_work_item_runbook_parser.add_argument("--expiring-soon-seconds", type=int, default=60)
    search_index_work_item_runbook_parser.add_argument("--heartbeat-stale-after-seconds", type=int, default=120)

    search_index_coverage_repair_parser = subparsers.add_parser(
        "search-index-coverage-repair-enqueue-sweep",
        help="Enqueue missing capture search documents into the durable search index work queue",
    )
    search_index_coverage_repair_parser.add_argument("--limit", type=int, default=100)
    search_index_coverage_repair_parser.add_argument("--source", default="coverage_repair_sweeper")
    search_index_coverage_repair_parser.add_argument("--max-attempts", type=int, default=3)

    search_index_work_item_reclaim_parser = subparsers.add_parser(
        "search-index-work-item-reclaim",
        help="Reclaim expired claimed durable search index work items",
    )
    search_index_work_item_reclaim_parser.add_argument("--limit", type=int, default=100)
    search_index_work_item_reclaim_parser.add_argument("--retry-delay-seconds", type=int, default=300)

    search_index_work_item_daemon_parser = subparsers.add_parser(
        "search-index-work-item-daemon",
        help="Run a standalone durable search index work item consumer loop",
    )
    search_index_work_item_daemon_parser.add_argument(
        "--worker-id",
        default="search-index-work-item-local-0",
        help="Stable search index work item worker identity for claim metadata",
    )
    search_index_work_item_daemon_parser.add_argument(
        "--worker-group",
        default="default",
        help="Search index worker lease group used by the daemon liveness lease",
    )
    search_index_work_item_daemon_parser.add_argument(
        "--worker-lease-duration-seconds",
        type=int,
        default=30,
        help="Seconds before the daemon worker liveness lease expires without renewal",
    )
    search_index_work_item_daemon_parser.add_argument(
        "--worker-heartbeat-interval-seconds",
        type=int,
        default=10,
        help="Expected search index worker lease renewal interval",
    )
    search_index_work_item_daemon_parser.add_argument(
        "--disable-worker-lease",
        action="store_true",
        help="Run the daemon without acquiring or renewing search_index_worker_leases",
    )
    search_index_work_item_daemon_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=5.0,
        help="Seconds to sleep between durable search index work item ticks",
    )
    search_index_work_item_daemon_parser.add_argument("--visibility-timeout-seconds", type=int, default=300)
    search_index_work_item_daemon_parser.add_argument("--retry-delay-seconds", type=int, default=300)
    search_index_work_item_daemon_parser.add_argument(
        "--max-work-items-per-tick",
        type=int,
        default=1,
        help="Maximum due work items to consume before sleeping between daemon ticks",
    )
    search_index_work_item_daemon_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )

    search_indexer_parser = subparsers.add_parser(
        "search-indexer-daemon",
        help="Run a standalone bounded search document indexing loop",
    )
    search_indexer_parser.add_argument(
        "--worker-id",
        default="search-indexer-local-0",
        help="Stable search indexer worker identity for logs and summaries",
    )
    search_indexer_parser.add_argument(
        "--batch-size",
        type=int,
        default=500,
        help="Maximum rows per document kind to index per tick",
    )
    search_indexer_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=5.0,
        help="Seconds to sleep between search indexer ticks",
    )
    search_indexer_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )

    artifact_fixity_sample_parser = subparsers.add_parser(
        "artifact-storage-fixity-sample-daemon",
        help="Run a standalone metadata-only artifact payload fixity sample-selection loop",
    )
    artifact_fixity_sample_parser.add_argument(
        "--worker-id",
        default="artifact-storage-fixity-sample-local-0",
        help="Stable artifact storage fixity sample worker identity for logs and summaries",
    )
    artifact_fixity_sample_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=3600.0,
        help="Seconds to sleep between artifact storage fixity sample ticks",
    )
    artifact_fixity_sample_parser.add_argument(
        "--daily-sample-rate",
        type=float,
        default=0.001,
        help="Deterministic daily payload digest sample rate between 0 and 1",
    )
    artifact_fixity_sample_parser.add_argument(
        "--rolling-rescan-interval-days",
        type=int,
        default=365,
        help="Days over which all payload digest buckets are evenly selected for future rescan",
    )
    artifact_fixity_sample_parser.add_argument(
        "--sample-day",
        default=None,
        help="UTC sample day in YYYY-MM-DD format; defaults to today",
    )
    artifact_fixity_sample_parser.add_argument(
        "--sample-seed",
        default="webarchiver-payload-fixity-sample-v1",
        help="Stable non-secret seed for deterministic payload digest sampling",
    )
    artifact_fixity_sample_parser.add_argument(
        "--digest-prefix-length",
        type=int,
        default=16,
        help="Digest prefix length to expose in sample rows",
    )
    artifact_fixity_sample_parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Maximum bounded sample rows to return per tick",
    )
    artifact_fixity_sample_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )

    artifact_payload_fixity_verifier_parser = subparsers.add_parser(
        "artifact-storage-payload-fixity-verifier-daemon",
        help="Run a standalone bounded artifact payload byte fixity verification loop",
    )
    artifact_payload_fixity_verifier_parser.add_argument(
        "--worker-id",
        default="artifact-storage-payload-fixity-verifier-local-0",
        help="Stable artifact storage payload fixity verifier worker identity for logs and summaries",
    )
    artifact_payload_fixity_verifier_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=3600.0,
        help="Seconds to sleep between artifact payload fixity verification ticks",
    )
    artifact_payload_fixity_verifier_parser.add_argument(
        "--daily-sample-rate",
        type=float,
        default=0.001,
        help="Deterministic daily payload digest verification sample rate between 0 and 1",
    )
    artifact_payload_fixity_verifier_parser.add_argument(
        "--rolling-rescan-interval-days",
        type=int,
        default=365,
        help="Days over which all payload digest buckets are evenly selected for verification",
    )
    artifact_payload_fixity_verifier_parser.add_argument(
        "--sample-day",
        default=None,
        help="UTC sample day in YYYY-MM-DD format; defaults to today",
    )
    artifact_payload_fixity_verifier_parser.add_argument(
        "--sample-seed",
        default="webarchiver-payload-fixity-verifier-v1",
        help="Stable non-secret seed for deterministic payload digest verification sampling",
    )
    artifact_payload_fixity_verifier_parser.add_argument(
        "--digest-prefix-length",
        type=int,
        default=16,
        help="Digest prefix length to expose in verification rows",
    )
    artifact_payload_fixity_verifier_parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Maximum bounded verification rows to process per tick",
    )
    artifact_payload_fixity_verifier_parser.add_argument(
        "--max-payload-bytes",
        type=int,
        default=10 * 1024 * 1024,
        help="Skip selected artifacts larger than this many bytes",
    )
    artifact_payload_fixity_verifier_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )

    artifact_payload_fixity_work_item_verifier_parser = subparsers.add_parser(
        "artifact-storage-payload-fixity-work-item-verifier-daemon",
        help="Run a standalone queue-consuming artifact payload fixity work item verifier loop",
    )
    artifact_payload_fixity_work_item_verifier_parser.add_argument(
        "--worker-id",
        default="artifact-storage-payload-fixity-work-item-verifier-local-0",
        help="Stable artifact storage payload fixity work item verifier worker identity",
    )
    artifact_payload_fixity_work_item_verifier_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=60.0,
        help="Seconds to sleep between artifact payload fixity work item verification ticks",
    )
    artifact_payload_fixity_work_item_verifier_parser.add_argument(
        "--visibility-timeout-seconds",
        type=int,
        default=300,
        help="Seconds before a claimed fixity work item lease expires",
    )
    artifact_payload_fixity_work_item_verifier_parser.add_argument(
        "--digest-prefix-length",
        type=int,
        default=16,
        help="Digest prefix length to expose in queued verification rows",
    )
    artifact_payload_fixity_work_item_verifier_parser.add_argument(
        "--max-payload-bytes",
        type=int,
        default=10 * 1024 * 1024,
        help="Maximum payload bytes to read for a single queued work item",
    )
    artifact_payload_fixity_work_item_verifier_parser.add_argument(
        "--retry-delay-seconds",
        type=int,
        default=300,
        help="Seconds before retrying a transient read_error work item",
    )
    artifact_payload_fixity_work_item_verifier_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )

    artifact_payload_fixity_work_item_reclaim_parser = subparsers.add_parser(
        "artifact-storage-payload-fixity-work-item-reclaim-daemon",
        help="Run a standalone expired-claim reclaim loop for artifact payload fixity work items",
    )
    artifact_payload_fixity_work_item_reclaim_parser.add_argument(
        "--worker-id",
        default="artifact-storage-payload-fixity-work-item-reclaim-local-0",
        help="Stable artifact storage payload fixity work item reclaim worker identity",
    )
    artifact_payload_fixity_work_item_reclaim_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=60.0,
        help="Seconds to sleep between artifact payload fixity work item reclaim ticks",
    )
    artifact_payload_fixity_work_item_reclaim_parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Maximum expired claimed work items to reclaim per tick",
    )
    artifact_payload_fixity_work_item_reclaim_parser.add_argument(
        "--retry-delay-seconds",
        type=int,
        default=0,
        help="Seconds before a reclaimed work item becomes claimable again",
    )
    artifact_payload_fixity_work_item_reclaim_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )

    artifact_payload_fixity_work_item_renew_parser = subparsers.add_parser(
        "artifact-storage-payload-fixity-work-item-renew",
        help="Renew a claimed artifact payload fixity work item lease",
    )
    artifact_payload_fixity_work_item_renew_parser.add_argument(
        "--work-item-id",
        type=int,
        required=True,
        help="Artifact storage fixity work item id to renew",
    )
    artifact_payload_fixity_work_item_renew_parser.add_argument(
        "--worker-id",
        required=True,
        help="Worker id that owns the claimed work item",
    )
    artifact_payload_fixity_work_item_renew_parser.add_argument(
        "--claim-token",
        required=True,
        help="Raw claim token returned once by claim-next",
    )
    artifact_payload_fixity_work_item_renew_parser.add_argument(
        "--visibility-timeout-seconds",
        type=int,
        default=300,
        help="Seconds before the renewed fixity work item lease expires",
    )

    artifact_payload_fixity_work_item_heartbeat_parser = subparsers.add_parser(
        "artifact-storage-payload-fixity-work-item-heartbeat",
        help="Record compact progress heartbeat for a claimed artifact payload fixity work item",
    )
    artifact_payload_fixity_work_item_heartbeat_parser.add_argument(
        "--work-item-id",
        type=int,
        required=True,
        help="Artifact storage fixity work item id to heartbeat",
    )
    artifact_payload_fixity_work_item_heartbeat_parser.add_argument(
        "--worker-id",
        required=True,
        help="Worker id that owns the claimed work item",
    )
    artifact_payload_fixity_work_item_heartbeat_parser.add_argument(
        "--claim-token",
        required=True,
        help="Raw claim token returned once by claim-next",
    )
    artifact_payload_fixity_work_item_heartbeat_parser.add_argument(
        "--worker-stage",
        default="working",
        help="Compact low-cardinality worker stage to record",
    )

    artifact_payload_fixity_work_item_liveness_parser = subparsers.add_parser(
        "artifact-storage-payload-fixity-work-item-liveness-profile",
        help="Summarize claimed artifact payload fixity work item heartbeat/liveness pressure",
    )
    artifact_payload_fixity_work_item_liveness_parser.add_argument(
        "--heartbeat-stale-after-seconds",
        type=int,
        default=120,
        help="Heartbeat age threshold after which a claimed work item is considered stale",
    )
    artifact_payload_fixity_work_item_liveness_parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Maximum claimed work items to inspect",
    )

    artifact_deletion_plan_page_parser = subparsers.add_parser(
        "artifact-storage-deletion-plan-page-daemon",
        help="Run a standalone dry-run paged artifact storage deletion-plan loop",
    )
    artifact_deletion_plan_page_parser.add_argument(
        "--worker-id",
        default="artifact-storage-deletion-plan-page-local-0",
        help="Stable artifact storage deletion-plan page worker identity for logs and summaries",
    )
    artifact_deletion_plan_page_parser.add_argument(
        "--prefix",
        default=None,
        help="Only inspect storage keys under this prefix",
    )
    artifact_deletion_plan_page_parser.add_argument(
        "--limit",
        type=int,
        default=1000,
        help="Storage keys to inspect per page tick",
    )
    artifact_deletion_plan_page_parser.add_argument(
        "--cursor",
        default=None,
        help="Initial opaque storage page cursor",
    )
    artifact_deletion_plan_page_parser.add_argument(
        "--min-age-seconds",
        type=int,
        default=0,
        help="Only include orphan keys with artifact created_at at least this old in dry-run page plans",
    )
    artifact_deletion_plan_page_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=60.0,
        help="Seconds to sleep between deletion-plan page ticks",
    )
    artifact_deletion_plan_page_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )

    artifact_missing_reference_parser = subparsers.add_parser(
        "artifact-storage-missing-reference-daemon",
        help="Run a standalone metadata-only artifact storage missing-reference loop",
    )
    artifact_missing_reference_parser.add_argument(
        "--worker-id",
        default="artifact-storage-missing-reference-local-0",
        help="Stable artifact storage missing-reference worker identity for logs and summaries",
    )
    artifact_missing_reference_parser.add_argument(
        "--prefix",
        default=None,
        help="Only inspect active storage references under this prefix",
    )
    artifact_missing_reference_parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Maximum bounded missing-reference rows to return per tick",
    )
    artifact_missing_reference_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=3600.0,
        help="Seconds to sleep between missing-reference profile ticks",
    )
    artifact_missing_reference_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )

    artifact_inventory_manifest_parser = subparsers.add_parser(
        "artifact-storage-inventory-manifest-profile",
        help="Read a bounded artifact storage inventory manifest and join it to active DB references",
    )
    artifact_inventory_manifest_parser.add_argument(
        "--manifest-key",
        required=True,
        help="Storage key for the inventory manifest object",
    )
    artifact_inventory_manifest_parser.add_argument(
        "--manifest-format",
        choices=["jsonl", "csv"],
        default="jsonl",
        help="Inventory manifest object format",
    )
    artifact_inventory_manifest_parser.add_argument(
        "--prefix",
        default=None,
        help="Only inspect inventory rows and active references under this prefix",
    )
    artifact_inventory_manifest_parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Maximum orphan or missing-reference keys to return",
    )
    artifact_inventory_manifest_parser.add_argument(
        "--max-manifest-bytes",
        type=int,
        default=10 * 1024 * 1024,
        help="Maximum inventory manifest object bytes to read",
    )
    artifact_inventory_manifest_parser.add_argument(
        "--max-inventory-rows",
        type=int,
        default=100_000,
        help="Maximum inventory rows to parse from the manifest object",
    )
    artifact_inventory_manifest_parser.add_argument(
        "--complete-manifest",
        action="store_true",
        help="Treat the manifest as complete for the prefix and report missing active references",
    )

    artifact_inventory_manifest_record_parser = subparsers.add_parser(
        "artifact-storage-inventory-manifest-record",
        help="Read an artifact storage inventory manifest and write a compact manifest run ledger row",
    )
    artifact_inventory_manifest_record_parser.add_argument(
        "--manifest-key",
        required=True,
        help="Storage key for the inventory manifest object",
    )
    artifact_inventory_manifest_record_parser.add_argument(
        "--manifest-format",
        choices=["jsonl", "csv"],
        default="jsonl",
        help="Inventory manifest object format",
    )
    artifact_inventory_manifest_record_parser.add_argument(
        "--prefix",
        default=None,
        help="Only inspect inventory rows and active references under this prefix",
    )
    artifact_inventory_manifest_record_parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Maximum orphan or missing-reference keys to parse in the source profile",
    )
    artifact_inventory_manifest_record_parser.add_argument(
        "--max-manifest-bytes",
        type=int,
        default=10 * 1024 * 1024,
        help="Maximum inventory manifest object bytes to read",
    )
    artifact_inventory_manifest_record_parser.add_argument(
        "--max-inventory-rows",
        type=int,
        default=100_000,
        help="Maximum inventory rows to parse from the manifest object",
    )
    artifact_inventory_manifest_record_parser.add_argument(
        "--complete-manifest",
        action="store_true",
        help="Treat the manifest as complete for the prefix and record missing active reference counts",
    )
    artifact_inventory_manifest_record_parser.add_argument(
        "--worker-id",
        default="artifact-storage-inventory-manifest-local-0",
        help="Worker id to store in the compact manifest run ledger",
    )
    artifact_inventory_manifest_record_parser.add_argument(
        "--run-id",
        default=None,
        help="Optional externally supplied run id; otherwise a deterministic compact run id is derived",
    )

    artifact_inventory_manifest_ledger_reconciliation_parser = subparsers.add_parser(
        "artifact-storage-inventory-manifest-ledger-reconciliation-profile",
        help="Summarize recent compact inventory manifest ledger rows without reading manifests or payload bytes",
    )
    artifact_inventory_manifest_ledger_reconciliation_parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Maximum recent compact ledger rows to scan",
    )

    artifact_missing_reference_repair_parser = subparsers.add_parser(
        "artifact-storage-missing-reference-repair",
        help="Repair missing artifact objects from an existing duplicate content-addressed source object",
    )
    artifact_missing_reference_repair_parser.add_argument(
        "--prefix",
        default=None,
        help="Only inspect and repair missing artifact storage references under this prefix",
    )
    artifact_missing_reference_repair_parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Maximum repair candidates to inspect",
    )
    artifact_missing_reference_repair_parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually copy verified duplicate payload bytes to missing target keys",
    )

    artifact_object_lock_readiness_parser = subparsers.add_parser(
        "artifact-storage-object-lock-readiness-daemon",
        help="Run a standalone metadata-only artifact storage object-lock readiness loop",
    )
    artifact_object_lock_readiness_parser.add_argument(
        "--worker-id",
        default="artifact-storage-object-lock-readiness-local-0",
        help="Stable artifact storage object-lock readiness worker identity for logs and summaries",
    )
    artifact_object_lock_readiness_parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Maximum bounded reference coverage rows considered per tick",
    )
    artifact_object_lock_readiness_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=3600.0,
        help="Seconds to sleep between object-lock readiness profile ticks",
    )
    artifact_object_lock_readiness_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )

    frontier_expire_parser = subparsers.add_parser(
        "frontier-expire-leases",
        help="Mark expired claimed frontier leases as expired",
    )
    frontier_expire_parser.add_argument("--limit", type=int, default=100, help="Maximum stale leases to expire")

    frontier_worker_parser = subparsers.add_parser(
        "frontier-worker-daemon",
        help="Run a standalone frontier ready-queue worker loop for one shard",
    )
    frontier_worker_parser.add_argument("--worker-id", required=True, help="Stable worker identity")
    frontier_worker_parser.add_argument("--shard-id", type=int, required=True, help="Ready-queue shard id to own")
    frontier_worker_parser.add_argument("--crawl-job-id", type=int, default=None, help="Optional crawl job id")
    frontier_worker_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=1.0,
        help="Seconds to sleep between worker ticks",
    )
    frontier_worker_parser.add_argument(
        "--lease-duration-seconds",
        type=int,
        default=30,
        help="Worker lease duration to acquire at startup",
    )
    frontier_worker_parser.add_argument(
        "--heartbeat-interval-seconds",
        type=int,
        default=10,
        help="Heartbeat interval recorded in the acquired worker lease",
    )
    frontier_worker_parser.add_argument(
        "--worker-lease-generation",
        type=int,
        default=None,
        help="Reuse an existing active worker lease generation instead of acquiring one",
    )
    frontier_worker_parser.add_argument(
        "--host-partition-id",
        type=int,
        default=None,
        help="Optional host partition id to record on acquired worker lease",
    )
    frontier_worker_parser.add_argument(
        "--worker-set-hash",
        default=None,
        help="Optional worker set hash to record on acquired worker lease",
    )
    frontier_worker_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )

    site_schedule_worker_parser = subparsers.add_parser(
        "generated-site-crawler-schedule-worker-daemon",
        help="Run a standalone generated site crawler schedule claim-and-plan worker loop",
    )
    site_schedule_worker_parser.add_argument("--worker-id", required=True, help="Stable generated worker identity")
    site_schedule_worker_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=1.0,
        help="Seconds to sleep between schedule worker ticks",
    )
    site_schedule_worker_parser.add_argument(
        "--visibility-timeout-seconds",
        type=int,
        default=300,
        help="Seconds before a claimed generated schedule request can be reclaimed",
    )
    site_schedule_worker_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )
    site_schedule_worker_parser.add_argument(
        "--complete-blocked-plan",
        action="store_true",
        help="Immediately fail claimed generated site crawler schedule requests whose execution plan has blockers",
    )
    site_schedule_worker_parser.add_argument(
        "--launch-ready-plan-crawl-job",
        action="store_true",
        help="Create a Frontier crawl job for ready generated site crawler schedule plans and complete the request",
    )
    site_schedule_worker_parser.add_argument(
        "--enqueue-ready-plan-seeds",
        action="store_true",
        help="Materialize ready generated site crawler seed URLs into the Frontier ready queue after creating the crawl job",
    )
    site_schedule_worker_parser.add_argument(
        "--advance-terminal-cursor",
        action="store_true",
        help="Advance the generated site crawler schedule cursor after this daemon completes a terminal request",
    )
    selector_repair_planner_parser = subparsers.add_parser(
        "generated-site-crawler-selector-drift-repair-planner-daemon",
        help="Run a standalone plan-only selector drift repair request worker loop",
    )
    selector_repair_planner_parser.add_argument("--worker-id", required=True, help="Stable repair planner worker identity")
    selector_repair_planner_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=5.0,
        help="Seconds to sleep between repair planner ticks",
    )
    selector_repair_planner_parser.add_argument(
        "--visibility-timeout-seconds",
        type=int,
        default=300,
        help="Seconds before a claimed selector drift repair request can be reclaimed",
    )
    selector_repair_planner_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )
    prompt_model_offline_replay_worker_parser = subparsers.add_parser(
        "generated-prompt-model-offline-replay-worker-daemon",
        help="Run a standalone prompt/model offline replay compact-metadata worker loop",
    )
    prompt_model_offline_replay_worker_parser.add_argument(
        "--worker-id",
        required=True,
        help="Stable offline replay worker identity",
    )
    prompt_model_offline_replay_worker_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=5.0,
        help="Seconds to sleep between offline replay worker ticks",
    )
    prompt_model_offline_replay_worker_parser.add_argument(
        "--visibility-timeout-seconds",
        type=int,
        default=300,
        help="Seconds before a claimed offline replay work item can be reclaimed",
    )
    prompt_model_offline_replay_worker_parser.add_argument(
        "--min-pass-rate",
        type=float,
        default=0.8,
        help="Minimum compact metadata pass rate used by process-claimed",
    )
    prompt_model_offline_replay_worker_parser.add_argument(
        "--no-complete",
        action="store_true",
        help="Leave processed work items claimed instead of writing terminal completion records",
    )
    prompt_model_offline_replay_worker_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )
    learning_snapshot_export_worker_parser = subparsers.add_parser(
        "generated-learning-snapshot-export-worker-daemon",
        help="Run a standalone generated learning snapshot export compact-metadata worker loop",
    )
    learning_snapshot_export_worker_parser.add_argument(
        "--worker-id",
        required=True,
        help="Stable learning snapshot export worker identity",
    )
    learning_snapshot_export_worker_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=5.0,
        help="Seconds to sleep between learning snapshot export worker ticks",
    )
    learning_snapshot_export_worker_parser.add_argument(
        "--visibility-timeout-seconds",
        type=int,
        default=300,
        help="Seconds before a claimed learning snapshot export work item can be reclaimed",
    )
    learning_snapshot_export_worker_parser.add_argument(
        "--no-complete",
        action="store_true",
        help="Leave processed work items claimed instead of writing terminal completion records",
    )
    learning_snapshot_export_worker_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )
    payload_quality_notification_worker_parser = subparsers.add_parser(
        "generated-site-crawler-payload-quality-alert-notification-worker-daemon",
        help="Run a dry-run generated site crawler payload quality alert notification worker loop",
    )
    payload_quality_notification_worker_parser.add_argument(
        "--worker-id",
        required=True,
        help="Stable payload quality notification worker identity",
    )
    payload_quality_notification_worker_parser.add_argument(
        "--target-key",
        default=None,
        help="Optional notification target key filter",
    )
    payload_quality_notification_worker_parser.add_argument(
        "--webhook-url",
        default=None,
        help="Webhook URL used only when --send is set; never persisted or returned",
    )
    payload_quality_notification_worker_parser.add_argument(
        "--webhook-url-env",
        default=None,
        help="Environment variable containing the webhook URL used only when --send is set",
    )
    payload_quality_notification_worker_parser.add_argument(
        "--webhook-url-file",
        default=None,
        help="File containing the webhook URL used only when --send is set, such as a mounted secret",
    )
    payload_quality_notification_worker_parser.add_argument(
        "--send",
        action="store_true",
        help="Send the claimed notification to the configured webhook instead of dry-run placeholder recording",
    )
    payload_quality_notification_worker_parser.add_argument("--allow-insecure-http", action="store_true")
    payload_quality_notification_worker_parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=5,
        help="Webhook delivery timeout in seconds when --send is set",
    )
    payload_quality_notification_worker_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=5.0,
        help="Seconds to sleep between notification worker ticks",
    )
    payload_quality_notification_worker_parser.add_argument(
        "--visibility-timeout-seconds",
        type=int,
        default=300,
        help="Seconds before a claimed notification can be reclaimed",
    )
    payload_quality_notification_worker_parser.add_argument(
        "--retry-delay-seconds",
        type=int,
        default=300,
        help="Seconds before a dry-run placeholder retry becomes due again",
    )
    payload_quality_notification_worker_parser.add_argument(
        "--max-notifications-per-tick",
        type=int,
        default=1,
        help="Maximum due notifications to claim and record before sleeping",
    )
    payload_quality_notification_worker_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )
    payload_quality_notification_webhook_readiness_parser = subparsers.add_parser(
        "generated-site-crawler-payload-quality-alert-notification-webhook-readiness-profile",
        help="Check local webhook configuration before sending generated payload quality notifications",
    )
    payload_quality_notification_webhook_readiness_parser.add_argument(
        "--webhook-url",
        default=None,
        help="HTTPS webhook endpoint; raw URL is not stored or returned",
    )
    payload_quality_notification_webhook_readiness_parser.add_argument(
        "--webhook-url-env",
        default=None,
        help="Environment variable containing the webhook URL",
    )
    payload_quality_notification_webhook_readiness_parser.add_argument(
        "--webhook-url-file",
        default=None,
        help="File containing the webhook URL, such as a mounted secret",
    )
    payload_quality_notification_webhook_readiness_parser.add_argument(
        "--allow-insecure-http",
        action="store_true",
        help="Allow http:// webhook URLs for local testing",
    )
    payload_quality_notification_webhook_readiness_parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=5,
        help="Webhook request timeout to validate for the sender",
    )
    frontier_lag_notification_worker_parser = subparsers.add_parser(
        "frontier-ready-queue-lag-notification-worker-daemon",
        help="Run a dry-run Frontier ready queue lag notification worker loop",
    )
    frontier_lag_notification_worker_parser.add_argument(
        "--worker-id",
        required=True,
        help="Stable Frontier ready queue lag notification worker identity",
    )
    frontier_lag_notification_worker_parser.add_argument(
        "--target-key",
        default=None,
        help="Optional notification target key filter",
    )
    frontier_lag_notification_worker_parser.add_argument(
        "--webhook-url",
        default=None,
        help="HTTPS webhook endpoint used only when --send is set; raw URL is not stored or returned",
    )
    frontier_lag_notification_worker_parser.add_argument(
        "--webhook-url-env",
        default=None,
        help="Environment variable containing the webhook URL used only when --send is set",
    )
    frontier_lag_notification_worker_parser.add_argument(
        "--webhook-url-file",
        default=None,
        help="File containing the webhook URL used only when --send is set, such as a mounted secret",
    )
    frontier_lag_notification_worker_parser.add_argument(
        "--send",
        action="store_true",
        help="Actually POST due notification payloads instead of recording dry-run retry placeholders",
    )
    frontier_lag_notification_worker_parser.add_argument(
        "--allow-insecure-http",
        action="store_true",
        help="Allow http:// webhook URLs for local testing when --send is set",
    )
    frontier_lag_notification_worker_parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=5,
        help="Webhook request timeout when --send is set",
    )
    frontier_lag_notification_worker_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=5.0,
        help="Seconds to sleep between notification worker ticks",
    )
    frontier_lag_notification_worker_parser.add_argument(
        "--visibility-timeout-seconds",
        type=int,
        default=300,
        help="Seconds before a claimed notification can be reclaimed",
    )
    frontier_lag_notification_worker_parser.add_argument(
        "--retry-delay-seconds",
        type=int,
        default=300,
        help="Seconds before a dry-run placeholder retry becomes due again",
    )
    frontier_lag_notification_worker_parser.add_argument(
        "--max-notifications-per-tick",
        type=int,
        default=1,
        help="Maximum due notifications to claim and record before sleeping",
    )
    frontier_lag_notification_worker_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )
    frontier_liveness_notification_worker_parser = subparsers.add_parser(
        "frontier-worker-lease-liveness-notification-worker-daemon",
        help="Run a dry-run Frontier worker lease liveness notification worker loop",
    )
    frontier_liveness_notification_worker_parser.add_argument(
        "--worker-id",
        required=True,
        help="Stable Frontier worker lease liveness notification worker identity",
    )
    frontier_liveness_notification_worker_parser.add_argument(
        "--target-key",
        default=None,
        help="Optional notification target key filter",
    )
    frontier_liveness_notification_worker_parser.add_argument(
        "--webhook-url",
        default=None,
        help="HTTPS webhook endpoint used only when --send is set; raw URL is not stored or returned",
    )
    frontier_liveness_notification_worker_parser.add_argument(
        "--webhook-url-env",
        default=None,
        help="Environment variable containing the webhook URL used only when --send is set",
    )
    frontier_liveness_notification_worker_parser.add_argument(
        "--webhook-url-file",
        default=None,
        help="File containing the webhook URL used only when --send is set, such as a mounted secret",
    )
    frontier_liveness_notification_worker_parser.add_argument(
        "--send",
        action="store_true",
        help="Actually POST due notification payloads instead of recording dry-run retry placeholders",
    )
    frontier_liveness_notification_worker_parser.add_argument(
        "--allow-insecure-http",
        action="store_true",
        help="Allow http:// webhook URLs for local testing when --send is set",
    )
    frontier_liveness_notification_worker_parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=5,
        help="Webhook request timeout when --send is set",
    )
    frontier_liveness_notification_worker_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=5.0,
        help="Seconds to sleep between notification worker ticks",
    )
    frontier_liveness_notification_worker_parser.add_argument(
        "--visibility-timeout-seconds",
        type=int,
        default=300,
        help="Seconds before a claimed notification can be reclaimed",
    )
    frontier_liveness_notification_worker_parser.add_argument(
        "--retry-delay-seconds",
        type=int,
        default=300,
        help="Seconds before a dry-run placeholder retry becomes due again",
    )
    frontier_liveness_notification_worker_parser.add_argument(
        "--max-notifications-per-tick",
        type=int,
        default=1,
        help="Maximum due notifications to claim and record before sleeping",
    )
    frontier_liveness_notification_worker_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )
    frontier_lag_notification_webhook_readiness_parser = subparsers.add_parser(
        "frontier-ready-queue-lag-notification-webhook-readiness-profile",
        help="Check local webhook configuration before sending Frontier ready queue lag notifications",
    )
    frontier_lag_notification_webhook_readiness_parser.add_argument(
        "--webhook-url",
        default=None,
        help="HTTPS webhook endpoint; raw URL is not stored or returned",
    )
    frontier_lag_notification_webhook_readiness_parser.add_argument(
        "--webhook-url-env",
        default=None,
        help="Environment variable containing the webhook URL",
    )
    frontier_lag_notification_webhook_readiness_parser.add_argument(
        "--webhook-url-file",
        default=None,
        help="File containing the webhook URL, such as a mounted secret",
    )
    frontier_lag_notification_webhook_readiness_parser.add_argument(
        "--allow-insecure-http",
        action="store_true",
        help="Allow http:// webhook URLs for local testing",
    )
    frontier_lag_notification_webhook_readiness_parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=5,
        help="Webhook request timeout to validate for the sender",
    )
    frontier_liveness_notification_webhook_readiness_parser = subparsers.add_parser(
        "frontier-worker-lease-liveness-notification-webhook-readiness-profile",
        help="Check local webhook configuration before sending Frontier worker lease liveness notifications",
    )
    frontier_liveness_notification_webhook_readiness_parser.add_argument(
        "--webhook-url",
        default=None,
        help="HTTPS webhook endpoint; raw URL is not stored or returned",
    )
    frontier_liveness_notification_webhook_readiness_parser.add_argument(
        "--webhook-url-env",
        default=None,
        help="Environment variable containing the webhook URL",
    )
    frontier_liveness_notification_webhook_readiness_parser.add_argument(
        "--webhook-url-file",
        default=None,
        help="File containing the webhook URL, such as a mounted secret",
    )
    frontier_liveness_notification_webhook_readiness_parser.add_argument(
        "--allow-insecure-http",
        action="store_true",
        help="Allow http:// webhook URLs for local testing",
    )
    frontier_liveness_notification_webhook_readiness_parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=5,
        help="Webhook request timeout to validate for the sender",
    )
    site_payload_writer_parser = subparsers.add_parser(
        "generated-site-crawler-frontier-payload-extraction-writer-daemon",
        help="Run a standalone generated site crawler Frontier payload extraction/write loop",
    )
    site_payload_writer_parser.add_argument("--crawler-id", type=int, required=True)
    site_payload_writer_parser.add_argument("--worker-id", required=True, help="Stable payload writer worker identity")
    site_payload_writer_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=1.0,
        help="Seconds to sleep between payload extraction ticks",
    )
    site_payload_writer_parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Candidate scan limit per tick",
    )
    site_payload_writer_parser.add_argument(
        "--max-source-bytes",
        type=int,
        default=262_144,
        help="Maximum source artifact bytes to read per tick",
    )
    site_payload_writer_parser.add_argument(
        "--max-text-chars",
        type=int,
        default=20_000,
        help="Maximum extracted visible text characters per tick",
    )
    site_payload_writer_parser.add_argument(
        "--apply",
        action="store_true",
        help="Write extracted payloads through the useful payload writer gate; default is dry-run",
    )
    site_payload_writer_parser.add_argument(
        "--use-work-items",
        action="store_true",
        help="Claim payload extraction work items instead of scanning the candidate profile directly",
    )
    site_payload_writer_parser.add_argument(
        "--worker-group",
        default="default",
        help="Payload extraction worker lease group used by the daemon liveness lease",
    )
    site_payload_writer_parser.add_argument(
        "--worker-lease-duration-seconds",
        type=int,
        default=30,
        help="Seconds before the daemon worker liveness lease expires without renewal",
    )
    site_payload_writer_parser.add_argument(
        "--worker-heartbeat-interval-seconds",
        type=int,
        default=10,
        help="Expected payload extraction worker lease renewal interval",
    )
    site_payload_writer_parser.add_argument(
        "--disable-worker-lease",
        action="store_true",
        help="Run the daemon without acquiring or renewing payload extraction worker leases",
    )
    site_payload_writer_parser.add_argument(
        "--visibility-timeout-seconds",
        type=int,
        default=300,
        help="Seconds before a claimed payload extraction work item can be reclaimed",
    )
    site_payload_writer_parser.add_argument(
        "--retry-delay-seconds",
        type=int,
        default=300,
        help="Seconds before a retried payload extraction work item becomes eligible again",
    )
    site_payload_writer_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )
    site_payload_work_item_heartbeat_parser = subparsers.add_parser(
        "generated-site-crawler-payload-extraction-work-item-heartbeat",
        help="Record compact progress heartbeat for a claimed generated site crawler payload extraction work item",
    )
    site_payload_work_item_heartbeat_parser.add_argument(
        "--work-item-id",
        type=int,
        required=True,
        help="Generated site crawler payload extraction work item id to heartbeat",
    )
    site_payload_work_item_heartbeat_parser.add_argument(
        "--worker-id",
        required=True,
        help="Worker id that owns the claimed payload extraction work item",
    )
    site_payload_work_item_heartbeat_parser.add_argument(
        "--claim-token",
        required=True,
        help="Raw claim token returned once by claim-next",
    )
    site_payload_work_item_heartbeat_parser.add_argument(
        "--worker-stage",
        default="extracting",
        help="Compact low-cardinality worker stage to record",
    )
    site_payload_work_item_renew_parser = subparsers.add_parser(
        "generated-site-crawler-payload-extraction-work-item-renew",
        help="Renew a claimed generated site crawler payload extraction work item lease",
    )
    site_payload_work_item_renew_parser.add_argument(
        "--work-item-id",
        type=int,
        required=True,
        help="Generated site crawler payload extraction work item id to renew",
    )
    site_payload_work_item_renew_parser.add_argument(
        "--worker-id",
        required=True,
        help="Worker id that owns the claimed payload extraction work item",
    )
    site_payload_work_item_renew_parser.add_argument(
        "--claim-token",
        required=True,
        help="Raw claim token returned once by claim-next",
    )
    site_payload_work_item_renew_parser.add_argument(
        "--visibility-timeout-seconds",
        type=int,
        default=300,
        help="Seconds before the renewed payload extraction work item lease expires",
    )
    site_payload_work_item_liveness_parser = subparsers.add_parser(
        "generated-site-crawler-payload-extraction-work-item-liveness-profile",
        help="Summarize claimed generated site crawler payload extraction heartbeat/liveness pressure",
    )
    site_payload_work_item_liveness_parser.add_argument(
        "--heartbeat-stale-after-seconds",
        type=int,
        default=120,
        help="Heartbeat age threshold after which a claimed payload extraction work item is considered stale",
    )
    site_payload_work_item_liveness_parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Maximum claimed payload extraction work items to inspect",
    )
    site_payload_worker_lease_acquire_parser = subparsers.add_parser(
        "generated-site-crawler-payload-extraction-worker-lease-acquire",
        help="Acquire or reactivate a generated site crawler payload extraction worker lease",
    )
    site_payload_worker_lease_acquire_parser.add_argument("--worker-id", required=True)
    site_payload_worker_lease_acquire_parser.add_argument("--worker-group", default="default")
    site_payload_worker_lease_acquire_parser.add_argument("--lease-duration-seconds", type=int, default=30)
    site_payload_worker_lease_acquire_parser.add_argument("--heartbeat-interval-seconds", type=int, default=10)
    site_payload_worker_lease_renew_parser = subparsers.add_parser(
        "generated-site-crawler-payload-extraction-worker-lease-renew",
        help="Renew a matching active generated site crawler payload extraction worker lease",
    )
    site_payload_worker_lease_renew_parser.add_argument("--worker-id", required=True)
    site_payload_worker_lease_renew_parser.add_argument("--worker-group", default="default")
    site_payload_worker_lease_renew_parser.add_argument("--lease-generation", type=int, required=True)
    site_payload_worker_lease_release_parser = subparsers.add_parser(
        "generated-site-crawler-payload-extraction-worker-lease-release",
        help="Release a matching active generated site crawler payload extraction worker lease",
    )
    site_payload_worker_lease_release_parser.add_argument("--worker-id", required=True)
    site_payload_worker_lease_release_parser.add_argument("--worker-group", default="default")
    site_payload_worker_lease_release_parser.add_argument("--lease-generation", type=int, required=True)
    site_payload_worker_lease_expire_parser = subparsers.add_parser(
        "generated-site-crawler-payload-extraction-worker-lease-expire-stale",
        help="Mark expired active generated site crawler payload extraction worker leases as expired",
    )
    site_payload_worker_lease_expire_parser.add_argument("--limit", type=int, default=100)
    site_payload_worker_lease_expire_parser.add_argument("--worker-group", default=None)
    site_payload_worker_lease_liveness_parser = subparsers.add_parser(
        "generated-site-crawler-payload-extraction-worker-lease-liveness-profile",
        help="Summarize generated site crawler payload extraction worker lease liveness",
    )
    site_payload_worker_lease_liveness_parser.add_argument("--limit", type=int, default=100)
    site_payload_worker_lease_liveness_parser.add_argument("--worker-group", default=None)
    site_payload_worker_fleet_parser = subparsers.add_parser(
        "generated-site-crawler-payload-extraction-worker-fleet-profile",
        help="Summarize generated site crawler payload extraction worker fleet readiness",
    )
    site_payload_worker_fleet_parser.add_argument("--limit", type=int, default=100)
    site_payload_worker_fleet_parser.add_argument("--worker-group", default=None)
    site_payload_worker_fleet_parser.add_argument("--heartbeat-stale-after-seconds", type=int, default=120)
    site_payload_worker_fleet_parser.add_argument("--target-ready-backlog-per-worker", type=int, default=50)
    site_payload_worker_fleet_parser.add_argument("--max-recommended-worker-count", type=int, default=1000)
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    settings = get_settings()

    if args.command == "print-config":
        print(json.dumps(_public_settings_payload(settings), indent=2))
        return

    if args.command == "ai-provider-status":
        print(json.dumps(build_ai_provider_status(), indent=2, sort_keys=True))
        return

    if args.command == "ai-provider-smoke":
        smoke_result = build_ai_provider_smoke()
        print(json.dumps(smoke_result, indent=2, sort_keys=True))
        if smoke_result.get("status") == "error":
            raise SystemExit(1)
        return

    if args.command == "ai-response-cache-maintenance":
        result = ai_response_cache_maintenance_profile(
            cache_dir=args.cache_dir,
            ttl_seconds=args.ttl_seconds,
            max_entry_bytes=args.max_entry_bytes,
            limit=args.limit,
            apply=args.apply,
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "productization-gate":
        gate_result = build_productization_gate()
        print(json.dumps(gate_result, indent=2, sort_keys=True))
        if gate_result.get("status") != "ready":
            raise SystemExit(1)
        return

    if args.command == "generate-secret-key":
        print(json.dumps({"env": "WEBARCHIVER_SECRET_KEY", "value": generate_secret_key()}, indent=2, sort_keys=True))
        return

    if args.command == "readiness-snapshot":
        db = SessionLocal()
        exit_code = 0
        try:
            result = build_readiness_snapshot(db)
        except Exception as exc:
            exit_code = 1
            result = {
                "status": "error",
                "command": "readiness-snapshot",
                "error_kind": type(exc).__name__,
                "message": _redact_secret_values(str(exc)),
            }
        finally:
            db.close()
        print(json.dumps(result, indent=2, sort_keys=True))
        if exit_code:
            raise SystemExit(exit_code)
        return

    if args.command == "bootstrap":
        db = SessionLocal()
        try:
            result = archive_service.bootstrap(db)
        finally:
            db.close()
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "archive-url":
        db = SessionLocal()
        try:
            result = archive_service.capture_url(db, args.url, proxy_id=args.proxy_id)
            db.commit()
        finally:
            db.close()
        print(json.dumps(result, indent=2, sort_keys=True, default=str))
        if args.save_render and result.get("capture_id") is not None:
            kind = str(result.get("capture_kind", "get"))
            capture_id = int(result["capture_id"])
            render_db = SessionLocal()
            try:
                rendered = archive_service.render_capture(
                    render_db, capture_kind=kind, capture_id=capture_id
                )
            finally:
                render_db.close()
            output_path = Path(args.save_render)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(rendered)
            print(f"# render_view[{kind}/{capture_id}] -> {output_path} ({len(rendered)} bytes)")
        return

    if args.command == "replay-capture":
        db = SessionLocal()
        try:
            rendered = archive_service.render_capture(
                db, capture_kind=args.kind, capture_id=args.capture_id
            )
        finally:
            db.close()
        if args.output:
            output_path = Path(args.output)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(rendered)
            print(f"# render_view[{args.kind}/{args.capture_id}] -> {output_path} ({len(rendered)} bytes)")
        else:
            sys.stdout.write(rendered)
        return

    if args.command == "seed-topic":
        from webarchiver.topic_profile import load_topic_profile

        profile = load_topic_profile(get_settings())
        if args.reset:
            with SessionLocal() as db:
                db.execute(sa_text("DELETE FROM frontier_attempts"))
                db.execute(sa_text("DELETE FROM frontier_ready_queue"))
                db.execute(sa_text("DELETE FROM topic_frontier_states"))
                db.commit()
            print(f"# reset frontier_* tables before seeding topic={profile.canonical_name!r}")
        seeded: list[dict[str, object]] = []
        for seed_url in profile.seed_urls:
            with SessionLocal() as db:
                result = archive_service.capture_url(db, seed_url)
                db.commit()
            seeded.append({"url": seed_url, "result": result})
        summary = {
            "topic": profile.canonical_name,
            "seed_count": len(seeded),
            "seeds": seeded,
        }
        print(json.dumps(summary, indent=2, sort_keys=True, default=str))
        return

    if args.command == "frontier-loop":
        started = time.monotonic()
        iter_count = 0
        status_counts: dict[str, int] = {}
        idle_streak = 0
        last_log = started
        while True:
            elapsed = time.monotonic() - started
            if elapsed >= args.max_seconds:
                stop_reason = "max_seconds"
                break
            if iter_count >= args.max_iterations:
                stop_reason = "max_iterations"
                break
            db = SessionLocal()
            try:
                result = archive_service.run_next_frontier(db)
            except Exception as exc:
                status_counts["exception"] = status_counts.get("exception", 0) + 1
                db.rollback()
                print(f"# iter {iter_count}: exception {type(exc).__name__}: {exc}", flush=True)
                db.close()
                time.sleep(args.idle_sleep_seconds)
                continue
            finally:
                _close_session(db)
            iter_count += 1
            if result is None:
                idle_streak += 1
                status_counts["no_candidates"] = status_counts.get("no_candidates", 0) + 1
                if idle_streak >= 3:
                    stop_reason = "queue_exhausted"
                    break
                time.sleep(args.idle_sleep_seconds)
                continue
            idle_streak = 0
            outcome = str(result.get("status") or result.get("outcome") or "ran")
            status_counts[outcome] = status_counts.get(outcome, 0) + 1
            if iter_count % args.progress_every == 0 or (time.monotonic() - last_log) > 15:
                last_log = time.monotonic()
                print(
                    f"# iter {iter_count} elapsed={int(elapsed)}s "
                    f"status_counts={dict(sorted(status_counts.items()))}",
                    flush=True,
                )
        else:  # pragma: no cover — unreachable
            stop_reason = "unknown"
        elapsed_total = time.monotonic() - started
        summary = {
            "stop_reason": stop_reason,
            "iterations": iter_count,
            "elapsed_seconds": round(elapsed_total, 1),
            "status_counts": status_counts,
        }
        print(json.dumps(summary, indent=2, sort_keys=True))
        return

    if args.command == "topic-summary":
        from webarchiver.topic_profile import load_topic_profile

        profile = load_topic_profile(get_settings())
        with SessionLocal() as db:
            urls_count = db.execute(sa_text("SELECT count(*) FROM urls")).scalar() or 0
            tfs_count = db.execute(sa_text("SELECT count(*) FROM topic_frontier_states")).scalar() or 0
            ready_count = db.execute(sa_text("SELECT count(*) FROM frontier_ready_queue")).scalar() or 0
            attempts_count = db.execute(sa_text("SELECT count(*) FROM frontier_attempts")).scalar() or 0
            captures_count = db.execute(sa_text("SELECT count(*) FROM get_captures WHERE is_deleted=false")).scalar() or 0
            status_rows = db.execute(
                sa_text(
                    "SELECT crawl_status, count(*) FROM topic_frontier_states GROUP BY crawl_status ORDER BY count(*) DESC"
                )
            ).all()
            score_rows = db.execute(
                sa_text(
                    "SELECT (topic_score / 10) * 10 AS bucket, count(*) "
                    "FROM topic_frontier_states GROUP BY bucket ORDER BY bucket DESC"
                )
            ).all()
            domain_rows = db.execute(
                sa_text(
                    "SELECT ad.apex_hostname, count(*) "
                    "FROM topic_frontier_states tfs "
                    "JOIN urls u ON u.id = tfs.url_id "
                    "JOIN full_domains fd ON fd.id = u.full_domain_id "
                    "JOIN apex_domains ad ON ad.id = fd.apex_domain_id "
                    "GROUP BY ad.apex_hostname ORDER BY count(*) DESC LIMIT 10"
                )
            ).all()
        summary = {
            "topic": profile.canonical_name,
            "totals": {
                "urls": int(urls_count),
                "topic_frontier_states": int(tfs_count),
                "frontier_ready_queue": int(ready_count),
                "frontier_attempts": int(attempts_count),
                "get_captures": int(captures_count),
            },
            "crawl_status": {str(row[0]): int(row[1]) for row in status_rows},
            "topic_score_buckets": [
                {"bucket_low": int(row[0]), "count": int(row[1])} for row in score_rows
            ],
            "top_apex_domains": [
                {"apex": str(row[0]), "count": int(row[1])} for row in domain_rows
            ],
        }
        print(json.dumps(summary, indent=2, sort_keys=True, default=str))
        return

    if args.command == "generate-extractor":
        from webarchiver.application.generated_workflow import GeneratedScriptWorkflow
        from webarchiver.db.models import GetArtifact, GetCapture
        from webarchiver.storage.factory import build_artifact_storage

        workflow = GeneratedScriptWorkflow(archive_service=archive_service)
        samples: list[dict[str, object]] = []
        with SessionLocal() as db:
            storage = build_artifact_storage()
            for capture_id in args.capture_ids:
                capture = (
                    db.query(GetCapture)
                    .filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False))
                    .one_or_none()
                )
                if capture is None:
                    parser.error(f"capture {capture_id} not found in get_captures")
                artifact = None
                if capture.artifact_id is not None:
                    artifact = (
                        db.query(GetArtifact)
                        .filter(GetArtifact.id == capture.artifact_id, GetArtifact.is_deleted.is_(False))
                        .one_or_none()
                    )
                if artifact is None:
                    parser.error(f"capture {capture_id} has no usable artifact")
                raw = storage.get_bytes(artifact.storage_path)
                # Reuse render_interpretation's encoding logic so Japanese pages decode.
                from webarchiver.render_interpretation import _decode_with_charset_detection

                content_type = "text/html"
                if isinstance(capture.response_headers_json, dict):
                    for key, value in capture.response_headers_json.items():
                        if isinstance(key, str) and key.lower() == "content-type" and isinstance(value, str):
                            content_type = value
                            break
                decoded, decoded_ok, _ = _decode_with_charset_detection(raw, content_type=content_type)
                if not decoded_ok or decoded is None:
                    parser.error(f"capture {capture_id} payload could not be decoded as text")
                samples.append(
                    {
                        "url": capture.final_url or "",
                        "html": decoded,
                        "content_type": content_type.split(";", 1)[0].strip().lower(),
                        "http_status": capture.http_status,
                        "source_capture_id": capture.id,
                    }
                )
            result = workflow.create_and_optionally_trial(
                db,
                samples=samples,
                suggested_script_name=args.suggested_script_name,
                apex_domain=args.apex_domain,
                trial_urls=args.trial_urls,
                summarize_samples=args.summarize_samples,
                use_generated_spec=args.use_generated_spec,
            )
            db.commit()
        # Trim noisy fields that often crowd the terminal:
        compact = {
            "script_id": result.get("script_id"),
            "script_name": result.get("script_name"),
            "script_path": result.get("script_path"),
            "status": result.get("status"),
            "provider": result.get("provider"),
            "acceptance": result.get("acceptance"),
            "registration": result.get("registration"),
            "evaluation_status": (result.get("evaluation") or {}).get("status")
            if isinstance(result.get("evaluation"), dict) else None,
            "trial_count": len((result.get("evaluation") or {}).get("trial_results", []))
            if isinstance(result.get("evaluation"), dict) else 0,
            "run_id": result.get("run_id"),
            "lineage": result.get("lineage"),
        }
        print(json.dumps(compact, indent=2, sort_keys=True, default=str))
        return

    if args.command == "run-topic":
        from webarchiver.application.generated_workflow import GeneratedScriptWorkflow
        from webarchiver.db.models import GetArtifact, GetCapture
        from webarchiver.render_interpretation import _decode_with_charset_detection
        from webarchiver.storage.factory import build_artifact_storage
        from webarchiver.topic_profile import load_topic_profile

        topic = load_topic_profile(get_settings())
        run_started = time.monotonic()
        phases: dict[str, object] = {}

        # ---- Phase 1: seed --------------------------------------------------
        if not args.no_seed:
            if args.reset:
                with SessionLocal() as db:
                    db.execute(sa_text("DELETE FROM frontier_attempts"))
                    db.execute(sa_text("DELETE FROM frontier_ready_queue"))
                    db.execute(sa_text("DELETE FROM topic_frontier_states"))
                    db.commit()
            seeded: list[dict[str, object]] = []
            for seed_url in topic.seed_urls:
                with SessionLocal() as db:
                    result = archive_service.capture_url(db, seed_url)
                    db.commit()
                seeded.append({"url": seed_url, "capture_id": result.get("capture_id"),
                               "discovered": (result.get("result") or {}).get("discovered_count")})
            phases["seed"] = {"reset": args.reset, "count": len(seeded), "seeds": seeded}

        # ---- Phase 2: frontier loop ----------------------------------------
        loop_started = time.monotonic()
        iter_count = 0
        status_counts: dict[str, int] = {}
        idle_streak = 0
        while True:
            elapsed = time.monotonic() - loop_started
            if elapsed >= args.max_seconds:
                stop_reason = "max_seconds"
                break
            if iter_count >= args.max_iterations:
                stop_reason = "max_iterations"
                break
            db = SessionLocal()
            try:
                result = archive_service.run_next_frontier(db)
            except Exception as exc:
                status_counts["exception"] = status_counts.get("exception", 0) + 1
                db.rollback()
                _close_session(db)
                print(f"# run-topic loop iter {iter_count}: {type(exc).__name__}: {str(exc)[:120]}", flush=True)
                time.sleep(1.0)
                continue
            finally:
                _close_session(db)
            iter_count += 1
            if result is None:
                idle_streak += 1
                status_counts["no_candidates"] = status_counts.get("no_candidates", 0) + 1
                if idle_streak >= 3:
                    stop_reason = "queue_exhausted"
                    break
                time.sleep(1.0)
                continue
            idle_streak = 0
            outcome = str(result.get("status") or result.get("outcome") or "ran")
            status_counts[outcome] = status_counts.get(outcome, 0) + 1
            if iter_count % 10 == 0:
                print(f"# run-topic loop iter {iter_count} elapsed={int(elapsed)}s "
                      f"status={dict(sorted(status_counts.items()))}", flush=True)
        phases["frontier_loop"] = {
            "stop_reason": stop_reason,
            "iterations": iter_count,
            "elapsed_seconds": round(time.monotonic() - loop_started, 1),
            "status_counts": status_counts,
        }

        # ---- Phase 3: AI extractor generation for top apex domains ---------
        extractor_results: list[dict[str, object]] = []
        codex_available = False
        if not args.no_extractor:
            try:
                from webarchiver.ai.codex_config import resolve_codex_ai_config
                resolve_codex_ai_config()
                codex_available = True
            except Exception:
                codex_available = False
        if not args.no_extractor and codex_available:
            with SessionLocal() as db:
                apex_rows = db.execute(
                    sa_text(
                        "SELECT ad.id AS apex_id, ad.apex_hostname, count(*) AS capture_count "
                        "FROM get_captures gc "
                        "JOIN urls u ON u.id = gc.url_id "
                        "JOIN full_domains fd ON fd.id = u.full_domain_id "
                        "JOIN apex_domains ad ON ad.id = fd.apex_domain_id "
                        "WHERE gc.is_deleted=false "
                        "GROUP BY ad.id, ad.apex_hostname "
                        "HAVING count(*) >= :min_cap "
                        "ORDER BY capture_count DESC "
                        "LIMIT :top "
                    ),
                    {"min_cap": args.extractor_min_captures, "top": args.extractor_top_apex},
                ).all()
            workflow = GeneratedScriptWorkflow(archive_service=archive_service)
            for apex_row in apex_rows:
                apex_id, apex_hostname, capture_count = int(apex_row[0]), str(apex_row[1]), int(apex_row[2])
                # Pick the highest-status capture as sample.
                with SessionLocal() as db:
                    sample_capture_rows = db.execute(
                        sa_text(
                            "SELECT gc.id, gc.final_url, gc.artifact_id, gc.response_headers_json "
                            "FROM get_captures gc "
                            "JOIN urls u ON u.id = gc.url_id "
                            "JOIN full_domains fd ON fd.id = u.full_domain_id "
                            "WHERE fd.apex_domain_id = :apex_id "
                            "  AND gc.is_deleted = false "
                            "  AND gc.artifact_id IS NOT NULL "
                            "  AND gc.http_status BETWEEN 200 AND 299 "
                            "ORDER BY gc.id ASC "
                            "LIMIT 1 "
                        ),
                        {"apex_id": apex_id},
                    ).all()
                if not sample_capture_rows:
                    extractor_results.append({"apex": apex_hostname, "status": "skipped_no_sample"})
                    continue
                sample_row = sample_capture_rows[0]
                sample_capture_id = int(sample_row[0])
                final_url = str(sample_row[1] or "")
                artifact_id = int(sample_row[2])
                headers = sample_row[3] if isinstance(sample_row[3], dict) else {}
                content_type = "text/html"
                for key, value in (headers or {}).items():
                    if isinstance(key, str) and key.lower() == "content-type" and isinstance(value, str):
                        content_type = value
                        break
                storage = build_artifact_storage()
                with SessionLocal() as db:
                    artifact = (
                        db.query(GetArtifact)
                        .filter(GetArtifact.id == artifact_id, GetArtifact.is_deleted.is_(False))
                        .one_or_none()
                    )
                if artifact is None:
                    extractor_results.append({"apex": apex_hostname, "status": "skipped_missing_artifact"})
                    continue
                raw = storage.get_bytes(artifact.storage_path)
                decoded, decoded_ok, _ = _decode_with_charset_detection(raw, content_type=content_type)
                if not decoded_ok or decoded is None:
                    extractor_results.append({"apex": apex_hostname, "status": "skipped_decode_failed"})
                    continue
                script_name = "auto_" + apex_hostname.replace(".", "_").replace("-", "_") + "_extractor"
                samples = [
                    {
                        "url": final_url,
                        "html": decoded,
                        "content_type": content_type.split(";", 1)[0].strip().lower(),
                        "source_capture_id": sample_capture_id,
                    }
                ]
                try:
                    with SessionLocal() as db:
                        ai_result = workflow.create_and_optionally_trial(
                            db,
                            samples=samples,
                            suggested_script_name=script_name,
                            apex_domain=apex_hostname,
                            trial_urls=[final_url],
                        )
                        db.commit()
                except Exception as exc:
                    extractor_results.append({
                        "apex": apex_hostname,
                        "status": "failed",
                        "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                    })
                    continue
                extractor_results.append({
                    "apex": apex_hostname,
                    "capture_count": capture_count,
                    "sample_capture_id": sample_capture_id,
                    "script_id": ai_result.get("script_id"),
                    "script_name": ai_result.get("script_name"),
                    "acceptance": ai_result.get("acceptance"),
                    "run_id": ai_result.get("run_id"),
                })
            phases["extractor_generation"] = {
                "count": len(extractor_results),
                "results": extractor_results,
            }
        elif args.no_extractor:
            phases["extractor_generation"] = {"skipped": True, "reason": "no_extractor_flag"}
        else:
            phases["extractor_generation"] = {"skipped": True, "reason": "codex_unavailable"}

        # ---- Final summary -------------------------------------------------
        with SessionLocal() as db:
            totals = db.execute(
                sa_text(
                    "SELECT (SELECT count(*) FROM urls) urls, "
                    "(SELECT count(*) FROM topic_frontier_states) tfs, "
                    "(SELECT count(*) FROM frontier_ready_queue) ready, "
                    "(SELECT count(*) FROM frontier_attempts) attempts, "
                    "(SELECT count(*) FROM get_captures WHERE is_deleted=false) captures, "
                    "(SELECT count(*) FROM generated_script_runs) gen_runs "
                )
            ).one()
        summary = {
            "topic": topic.canonical_name,
            "elapsed_total_seconds": round(time.monotonic() - run_started, 1),
            "phases": phases,
            "totals": {
                "urls": int(totals[0]),
                "topic_frontier_states": int(totals[1]),
                "frontier_ready_queue": int(totals[2]),
                "frontier_attempts": int(totals[3]),
                "get_captures": int(totals[4]),
                "generated_script_runs": int(totals[5]),
            },
        }
        print(json.dumps(summary, indent=2, sort_keys=True, default=str))
        return

    if args.command == "background-maintenance-daemon":
        try:
            result = run_background_maintenance_daemon(
                max_run_seconds=args.max_run_seconds,
                force_enabled=not args.respect_enabled_env,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "storage-audit":
        if args.reference_profile and args.delete:
            parser.error("storage-audit --reference-profile cannot be combined with --delete")
        if args.payload_contract_profile and args.delete:
            parser.error("storage-audit --payload-contract-profile cannot be combined with --delete")
        if args.cost_observation_profile and args.delete:
            parser.error("storage-audit --cost-observation-profile cannot be combined with --delete")
        if args.missing_reference_profile and args.delete:
            parser.error("storage-audit --missing-reference-profile cannot be combined with --delete")
        if args.deletion_plan and args.delete:
            parser.error("storage-audit --deletion-plan cannot be combined with --delete")
        if args.deletion_plan and args.reference_profile:
            parser.error("storage-audit --deletion-plan cannot be combined with --reference-profile")
        if args.deletion_plan and args.payload_contract_profile:
            parser.error("storage-audit --deletion-plan cannot be combined with --payload-contract-profile")
        if args.deletion_plan and args.cost_observation_profile:
            parser.error("storage-audit --deletion-plan cannot be combined with --cost-observation-profile")
        if args.deletion_plan and args.missing_reference_profile:
            parser.error("storage-audit --deletion-plan cannot be combined with --missing-reference-profile")
        if args.deletion_plan and args.immutable_write_policy_audit:
            parser.error("storage-audit --deletion-plan cannot be combined with --immutable-write-policy-audit")
        if args.reference_profile and args.immutable_write_policy_audit:
            parser.error("storage-audit --reference-profile cannot be combined with --immutable-write-policy-audit")
        if args.payload_contract_profile and args.immutable_write_policy_audit:
            parser.error(
                "storage-audit --payload-contract-profile cannot be combined with --immutable-write-policy-audit"
            )
        if args.cost_observation_profile and args.immutable_write_policy_audit:
            parser.error("storage-audit --cost-observation-profile cannot be combined with --immutable-write-policy-audit")
        if args.missing_reference_profile and args.immutable_write_policy_audit:
            parser.error("storage-audit --missing-reference-profile cannot be combined with --immutable-write-policy-audit")
        if args.reference_profile and args.inventory_audit_plan:
            parser.error("storage-audit --reference-profile cannot be combined with --inventory-audit-plan")
        if args.payload_contract_profile and args.inventory_audit_plan:
            parser.error("storage-audit --payload-contract-profile cannot be combined with --inventory-audit-plan")
        if args.cost_observation_profile and args.inventory_audit_plan:
            parser.error("storage-audit --cost-observation-profile cannot be combined with --inventory-audit-plan")
        if args.missing_reference_profile and args.inventory_audit_plan:
            parser.error("storage-audit --missing-reference-profile cannot be combined with --inventory-audit-plan")
        if args.reference_profile and args.backend_capability_profile:
            parser.error("storage-audit --reference-profile cannot be combined with --backend-capability-profile")
        if args.payload_contract_profile and args.backend_capability_profile:
            parser.error("storage-audit --payload-contract-profile cannot be combined with --backend-capability-profile")
        if args.cost_observation_profile and args.backend_capability_profile:
            parser.error("storage-audit --cost-observation-profile cannot be combined with --backend-capability-profile")
        if args.missing_reference_profile and args.backend_capability_profile:
            parser.error("storage-audit --missing-reference-profile cannot be combined with --backend-capability-profile")
        if args.reference_profile and args.missing_reference_profile:
            parser.error("storage-audit --reference-profile cannot be combined with --missing-reference-profile")
        if args.reference_profile and args.payload_contract_profile:
            parser.error("storage-audit --reference-profile cannot be combined with --payload-contract-profile")
        if args.reference_profile and args.cost_observation_profile:
            parser.error("storage-audit --reference-profile cannot be combined with --cost-observation-profile")
        if args.payload_contract_profile and args.cost_observation_profile:
            parser.error("storage-audit --payload-contract-profile cannot be combined with --cost-observation-profile")
        if args.cost_observation_profile and args.missing_reference_profile:
            parser.error("storage-audit --cost-observation-profile cannot be combined with --missing-reference-profile")
        if args.payload_contract_profile and args.missing_reference_profile:
            parser.error("storage-audit --payload-contract-profile cannot be combined with --missing-reference-profile")
        if args.immutable_write_policy_audit and args.delete:
            parser.error("storage-audit --immutable-write-policy-audit cannot be combined with --delete")
        if args.inventory_audit_plan and args.delete:
            parser.error("storage-audit --inventory-audit-plan cannot be combined with --delete")
        if args.inventory_audit_plan and args.deletion_plan:
            parser.error("storage-audit --inventory-audit-plan cannot be combined with --deletion-plan")
        if args.inventory_audit_plan and args.immutable_write_policy_audit:
            parser.error("storage-audit --inventory-audit-plan cannot be combined with --immutable-write-policy-audit")
        if args.ocfl_lifecycle_plan and args.delete:
            parser.error("storage-audit --ocfl-lifecycle-plan cannot be combined with --delete")
        if args.ocfl_lifecycle_plan and args.deletion_plan:
            parser.error("storage-audit --ocfl-lifecycle-plan cannot be combined with --deletion-plan")
        if args.ocfl_lifecycle_plan and args.reference_profile:
            parser.error("storage-audit --ocfl-lifecycle-plan cannot be combined with --reference-profile")
        if args.ocfl_lifecycle_plan and args.payload_contract_profile:
            parser.error("storage-audit --ocfl-lifecycle-plan cannot be combined with --payload-contract-profile")
        if args.ocfl_lifecycle_plan and args.cost_observation_profile:
            parser.error("storage-audit --ocfl-lifecycle-plan cannot be combined with --cost-observation-profile")
        if args.ocfl_lifecycle_plan and args.missing_reference_profile:
            parser.error("storage-audit --ocfl-lifecycle-plan cannot be combined with --missing-reference-profile")
        if args.ocfl_lifecycle_plan and args.immutable_write_policy_audit:
            parser.error("storage-audit --ocfl-lifecycle-plan cannot be combined with --immutable-write-policy-audit")
        if args.ocfl_lifecycle_plan and args.inventory_audit_plan:
            parser.error("storage-audit --ocfl-lifecycle-plan cannot be combined with --inventory-audit-plan")
        if args.backend_capability_profile and args.delete:
            parser.error("storage-audit --backend-capability-profile cannot be combined with --delete")
        if args.backend_capability_profile and args.deletion_plan:
            parser.error("storage-audit --backend-capability-profile cannot be combined with --deletion-plan")
        if args.backend_capability_profile and args.immutable_write_policy_audit:
            parser.error("storage-audit --backend-capability-profile cannot be combined with --immutable-write-policy-audit")
        if args.backend_capability_profile and args.inventory_audit_plan:
            parser.error("storage-audit --backend-capability-profile cannot be combined with --inventory-audit-plan")
        if args.backend_capability_profile and args.ocfl_lifecycle_plan:
            parser.error("storage-audit --backend-capability-profile cannot be combined with --ocfl-lifecycle-plan")
        if args.object_lock_verification_profile and args.delete:
            parser.error("storage-audit --object-lock-verification-profile cannot be combined with --delete")
        if args.object_lock_verification_profile and args.deletion_plan:
            parser.error("storage-audit --object-lock-verification-profile cannot be combined with --deletion-plan")
        if args.object_lock_verification_profile and args.reference_profile:
            parser.error("storage-audit --object-lock-verification-profile cannot be combined with --reference-profile")
        if args.object_lock_verification_profile and args.payload_contract_profile:
            parser.error(
                "storage-audit --object-lock-verification-profile cannot be combined with --payload-contract-profile"
            )
        if args.object_lock_verification_profile and args.cost_observation_profile:
            parser.error(
                "storage-audit --object-lock-verification-profile cannot be combined with --cost-observation-profile"
            )
        if args.object_lock_verification_profile and args.missing_reference_profile:
            parser.error("storage-audit --object-lock-verification-profile cannot be combined with --missing-reference-profile")
        if args.object_lock_verification_profile and args.immutable_write_policy_audit:
            parser.error(
                "storage-audit --object-lock-verification-profile cannot be combined with --immutable-write-policy-audit"
            )
        if args.object_lock_verification_profile and args.inventory_audit_plan:
            parser.error("storage-audit --object-lock-verification-profile cannot be combined with --inventory-audit-plan")
        if args.object_lock_verification_profile and args.ocfl_lifecycle_plan:
            parser.error("storage-audit --object-lock-verification-profile cannot be combined with --ocfl-lifecycle-plan")
        if args.object_lock_verification_profile and args.backend_capability_profile:
            parser.error(
                "storage-audit --object-lock-verification-profile cannot be combined with --backend-capability-profile"
            )
        if args.object_lock_verification_profile and args.approve_plan:
            parser.error("storage-audit --object-lock-verification-profile cannot be combined with --approve-plan")
        if args.object_lock_verification_profile and args.approval_status:
            parser.error("storage-audit --object-lock-verification-profile cannot be combined with --approval-status")
        if args.approve_plan and args.delete:
            parser.error("storage-audit --approve-plan cannot be combined with --delete")
        if args.approve_plan and args.deletion_plan:
            parser.error("storage-audit --approve-plan cannot be combined with --deletion-plan")
        if args.approve_plan and args.reference_profile:
            parser.error("storage-audit --approve-plan cannot be combined with --reference-profile")
        if args.approve_plan and args.payload_contract_profile:
            parser.error("storage-audit --approve-plan cannot be combined with --payload-contract-profile")
        if args.approve_plan and args.cost_observation_profile:
            parser.error("storage-audit --approve-plan cannot be combined with --cost-observation-profile")
        if args.approve_plan and args.missing_reference_profile:
            parser.error("storage-audit --approve-plan cannot be combined with --missing-reference-profile")
        if args.approve_plan and args.immutable_write_policy_audit:
            parser.error("storage-audit --approve-plan cannot be combined with --immutable-write-policy-audit")
        if args.approve_plan and args.inventory_audit_plan:
            parser.error("storage-audit --approve-plan cannot be combined with --inventory-audit-plan")
        if args.approve_plan and args.ocfl_lifecycle_plan:
            parser.error("storage-audit --approve-plan cannot be combined with --ocfl-lifecycle-plan")
        if args.approve_plan and args.backend_capability_profile:
            parser.error("storage-audit --approve-plan cannot be combined with --backend-capability-profile")
        if args.approval_status and args.delete:
            parser.error("storage-audit --approval-status cannot be combined with --delete")
        if args.approval_status and args.deletion_plan:
            parser.error("storage-audit --approval-status cannot be combined with --deletion-plan")
        if args.approval_status and args.reference_profile:
            parser.error("storage-audit --approval-status cannot be combined with --reference-profile")
        if args.approval_status and args.payload_contract_profile:
            parser.error("storage-audit --approval-status cannot be combined with --payload-contract-profile")
        if args.approval_status and args.cost_observation_profile:
            parser.error("storage-audit --approval-status cannot be combined with --cost-observation-profile")
        if args.approval_status and args.missing_reference_profile:
            parser.error("storage-audit --approval-status cannot be combined with --missing-reference-profile")
        if args.approval_status and args.immutable_write_policy_audit:
            parser.error("storage-audit --approval-status cannot be combined with --immutable-write-policy-audit")
        if args.approval_status and args.inventory_audit_plan:
            parser.error("storage-audit --approval-status cannot be combined with --inventory-audit-plan")
        if args.approval_status and args.ocfl_lifecycle_plan:
            parser.error("storage-audit --approval-status cannot be combined with --ocfl-lifecycle-plan")
        if args.approval_status and args.backend_capability_profile:
            parser.error("storage-audit --approval-status cannot be combined with --backend-capability-profile")
        if args.approval_status and args.approve_plan:
            parser.error("storage-audit --approval-status cannot be combined with --approve-plan")
        if args.approval_status_plan and not args.approval_status:
            parser.error("storage-audit --approval-status-plan requires --approval-status")
        if args.approve_plan and not args.approved_by:
            parser.error("storage-audit --approve-plan requires --approved-by")
        if args.require_approved_plan_id and not args.delete:
            parser.error("storage-audit --require-approved-plan-id requires --delete")
        if args.approved_plan_page and not args.delete:
            parser.error("storage-audit --approved-plan-page requires --delete")
        if args.approved_plan_page and args.require_approved_plan_id:
            parser.error("storage-audit --approved-plan-page cannot be combined with --require-approved-plan-id")
        if args.page and not (args.deletion_plan or args.immutable_write_policy_audit):
            parser.error("storage-audit --page requires --deletion-plan or --immutable-write-policy-audit")
        if args.cursor and not (args.deletion_plan or args.immutable_write_policy_audit):
            parser.error("storage-audit --cursor requires --deletion-plan or --immutable-write-policy-audit")
        cost_price_options = [
            args.storage_price_usd_per_gib_month,
            args.request_price_usd_per_million_operations,
            args.inventory_scan_price_usd_per_million_objects,
            args.fixity_read_price_usd_per_gib,
        ]
        if (
            any(value is not None for value in cost_price_options)
            and not args.cost_observation_profile
            and not args.storage_price_version_record
        ):
            parser.error("storage-audit cost price options require --cost-observation-profile")
        storage_billing_mode = args.storage_billing_reconciliation_record or args.storage_billing_reconciliation_profile
        storage_invoice_mode = args.storage_invoice_line_summary_record or args.storage_invoice_line_summary_profile
        storage_allocation_mode = (
            args.storage_cost_allocation_record
            or args.storage_cost_allocation_profile
            or args.storage_cost_allocation_rule_record
            or args.storage_cost_allocation_rule_profile
            or args.storage_cost_allocation_rules_apply
        )
        storage_price_mode = (
            args.storage_price_version_record
            or args.storage_price_table_profile
            or storage_billing_mode
            or storage_invoice_mode
            or storage_allocation_mode
        )
        if args.storage_price_version_record and args.storage_price_table_profile:
            parser.error("storage-audit --storage-price-version-record cannot be combined with --storage-price-table-profile")
        if args.storage_billing_reconciliation_record and args.storage_billing_reconciliation_profile:
            parser.error(
                "storage-audit --storage-billing-reconciliation-record cannot be combined with "
                "--storage-billing-reconciliation-profile"
            )
        if storage_billing_mode and (args.storage_price_version_record or args.storage_price_table_profile):
            parser.error("storage-audit storage billing modes cannot be combined with storage price modes")
        if args.storage_invoice_line_summary_record and args.storage_invoice_line_summary_profile:
            parser.error(
                "storage-audit --storage-invoice-line-summary-record cannot be combined with "
                "--storage-invoice-line-summary-profile"
            )
        if storage_invoice_mode and (args.storage_price_version_record or args.storage_price_table_profile or storage_billing_mode):
            parser.error("storage-audit storage invoice modes cannot be combined with storage price or billing modes")
        if args.storage_cost_allocation_record and args.storage_cost_allocation_profile:
            parser.error(
                "storage-audit --storage-cost-allocation-record cannot be combined with "
                "--storage-cost-allocation-profile"
            )
        allocation_mode_count = sum(
            bool(value)
            for value in [
                args.storage_cost_allocation_record,
                args.storage_cost_allocation_profile,
                args.storage_cost_allocation_rule_record,
                args.storage_cost_allocation_rule_profile,
                args.storage_cost_allocation_rules_apply,
            ]
        )
        if allocation_mode_count > 1:
            parser.error("storage-audit cost allocation modes cannot be combined")
        if storage_allocation_mode and (
            args.storage_price_version_record or args.storage_price_table_profile or storage_billing_mode or storage_invoice_mode
        ):
            parser.error("storage-audit storage allocation modes cannot be combined with storage price, billing, or invoice modes")
        if storage_price_mode:
            conflicting_modes = [
                args.delete,
                args.reference_profile,
                args.payload_contract_profile,
                args.cost_observation_profile,
                args.missing_reference_profile,
                args.deletion_plan,
                args.immutable_write_policy_audit,
                args.inventory_audit_plan,
                args.ocfl_lifecycle_plan,
                args.backend_capability_profile,
                args.object_lock_verification_profile,
                args.approve_plan,
                args.approval_status,
            ]
            if any(bool(value) for value in conflicting_modes):
                parser.error("storage-audit storage price modes cannot be combined with other storage audit modes")
        if args.storage_price_version_record:
            required_storage_price_fields = {
                "--storage-price-provider": args.storage_price_provider,
                "--storage-price-backend": args.storage_price_backend,
                "--storage-price-class": args.storage_price_class,
                "--storage-price-version": args.storage_price_version,
                "--storage-price-usd-per-gib-month": args.storage_price_usd_per_gib_month,
                "--request-price-usd-per-million-operations": args.request_price_usd_per_million_operations,
                "--inventory-scan-price-usd-per-million-objects": args.inventory_scan_price_usd_per_million_objects,
                "--fixity-read-price-usd-per-gib": args.fixity_read_price_usd_per_gib,
            }
            missing_storage_price_fields = [name for name, value in required_storage_price_fields.items() if value is None]
            if missing_storage_price_fields:
                parser.error(
                    "storage-audit --storage-price-version-record requires "
                    + ", ".join(missing_storage_price_fields)
                )
        if args.storage_billing_reconciliation_record:
            required_storage_billing_fields = {
                "--storage-price-provider": args.storage_price_provider,
                "--storage-price-backend": args.storage_price_backend,
                "--storage-price-class": args.storage_price_class,
                "--storage-billing-period-start": args.storage_billing_period_start,
                "--storage-billing-period-end": args.storage_billing_period_end,
            }
            if not args.storage_billing_use_invoice_line_summaries:
                required_storage_billing_fields["--storage-provider-billed-cost"] = args.storage_provider_billed_cost
            missing_storage_billing_fields = [
                name for name, value in required_storage_billing_fields.items() if value is None
            ]
            if missing_storage_billing_fields:
                parser.error(
                    "storage-audit --storage-billing-reconciliation-record requires "
                    + ", ".join(missing_storage_billing_fields)
                )
        if args.storage_invoice_line_summary_record:
            required_storage_invoice_fields = {
                "--storage-price-provider": args.storage_price_provider,
                "--storage-price-backend": args.storage_price_backend,
                "--storage-price-class": args.storage_price_class,
                "--storage-billing-period-start": args.storage_billing_period_start,
                "--storage-billing-period-end": args.storage_billing_period_end,
                "--storage-invoice-line-kind": args.storage_invoice_line_kind,
                "--storage-invoice-usage-unit": args.storage_invoice_usage_unit,
                "--storage-invoice-usage-quantity": args.storage_invoice_usage_quantity,
                "--storage-invoice-billed-cost": args.storage_invoice_billed_cost,
            }
            missing_storage_invoice_fields = [
                name for name, value in required_storage_invoice_fields.items() if value is None
            ]
            if missing_storage_invoice_fields:
                parser.error(
                    "storage-audit --storage-invoice-line-summary-record requires "
                    + ", ".join(missing_storage_invoice_fields)
                )
        if args.storage_cost_allocation_record:
            required_storage_allocation_fields = {
                "--storage-cost-scope-kind": args.storage_cost_scope_kind,
                "--storage-cost-scope-identifier": args.storage_cost_scope_identifier,
                "--storage-allocation-ratio": args.storage_allocation_ratio,
            }
            missing_storage_allocation_fields = [
                name for name, value in required_storage_allocation_fields.items() if value is None
            ]
            if missing_storage_allocation_fields:
                parser.error(
                    "storage-audit --storage-cost-allocation-record requires "
                    + ", ".join(missing_storage_allocation_fields)
                )
            if (
                args.storage_reconciliation_key_hash_prefix is None
                and (args.storage_billing_period_start is None or args.storage_billing_period_end is None or args.storage_allocation_source_cost is None)
            ):
                parser.error(
                    "storage-audit --storage-cost-allocation-record requires either "
                    "--storage-reconciliation-key-hash-prefix or --storage-billing-period-start, "
                    "--storage-billing-period-end, and --storage-allocation-source-cost"
                )
        if args.storage_cost_allocation_rule_record:
            required_storage_allocation_rule_fields = {
                "--storage-cost-scope-kind": args.storage_cost_scope_kind,
                "--storage-cost-scope-identifier": args.storage_cost_scope_identifier,
                "--storage-allocation-ratio": args.storage_allocation_ratio,
            }
            missing_storage_allocation_rule_fields = [
                name for name, value in required_storage_allocation_rule_fields.items() if value is None
            ]
            if missing_storage_allocation_rule_fields:
                parser.error(
                    "storage-audit --storage-cost-allocation-rule-record requires "
                    + ", ".join(missing_storage_allocation_rule_fields)
                )
        if args.backend_capability_profile:
            print(json.dumps(artifact_storage_backend_capability_profile(), indent=2, sort_keys=True))
            return
        db = SessionLocal()
        try:
            if args.reference_profile:
                result = artifact_storage_reference_profile(db, limit=args.limit)
            elif args.cost_observation_profile:
                result = artifact_storage_cost_observation_profile(
                    db,
                    limit=args.limit,
                    storage_price_usd_per_gib_month=args.storage_price_usd_per_gib_month,
                    request_price_usd_per_million_operations=args.request_price_usd_per_million_operations,
                    inventory_scan_price_usd_per_million_objects=args.inventory_scan_price_usd_per_million_objects,
                    fixity_read_price_usd_per_gib=args.fixity_read_price_usd_per_gib,
                )
            elif args.storage_price_version_record:
                result = record_artifact_storage_price_version(
                    db,
                    provider=args.storage_price_provider,
                    storage_backend=args.storage_price_backend,
                    storage_class=args.storage_price_class,
                    region=args.storage_price_region,
                    price_version=args.storage_price_version,
                    currency=args.storage_price_currency,
                    storage_price_usd_per_gib_month=args.storage_price_usd_per_gib_month,
                    request_price_usd_per_million_operations=args.request_price_usd_per_million_operations,
                    inventory_scan_price_usd_per_million_objects=args.inventory_scan_price_usd_per_million_objects,
                    fixity_read_price_usd_per_gib=args.fixity_read_price_usd_per_gib,
                    effective_from=args.storage_price_effective_from,
                    effective_to=args.storage_price_effective_to,
                    source=args.storage_price_source,
                    status=args.storage_price_status,
                )
            elif args.storage_price_table_profile:
                result = artifact_storage_price_table_profile(
                    db,
                    limit=args.limit,
                    provider=args.storage_price_provider,
                    storage_backend=args.storage_price_backend,
                    storage_class=args.storage_price_class,
                    region=args.storage_price_region,
                )
            elif args.storage_billing_reconciliation_record:
                result = record_artifact_storage_billing_reconciliation(
                    db,
                    provider=args.storage_price_provider,
                    storage_backend=args.storage_price_backend,
                    storage_class=args.storage_price_class,
                    region=args.storage_price_region,
                    billing_period_start=args.storage_billing_period_start,
                    billing_period_end=args.storage_billing_period_end,
                    provider_billed_cost=args.storage_provider_billed_cost,
                    currency=args.storage_price_currency,
                    source=args.storage_billing_source,
                    limit=args.limit,
                    use_invoice_line_summaries=args.storage_billing_use_invoice_line_summaries,
                )
            elif args.storage_billing_reconciliation_profile:
                result = artifact_storage_billing_reconciliation_profile(
                    db,
                    limit=args.limit,
                    provider=args.storage_price_provider,
                    status=args.storage_reconciliation_status,
                )
            elif args.storage_invoice_line_summary_record:
                result = record_artifact_storage_invoice_line_summary(
                    db,
                    provider=args.storage_price_provider,
                    storage_backend=args.storage_price_backend,
                    storage_class=args.storage_price_class,
                    region=args.storage_price_region,
                    billing_period_start=args.storage_billing_period_start,
                    billing_period_end=args.storage_billing_period_end,
                    invoice_line_kind=args.storage_invoice_line_kind,
                    usage_unit=args.storage_invoice_usage_unit,
                    usage_quantity=args.storage_invoice_usage_quantity,
                    billed_cost=args.storage_invoice_billed_cost,
                    currency=args.storage_price_currency,
                    invoice_source_identifier=args.storage_invoice_source_identifier,
                    invoice_line_identifier=args.storage_invoice_line_identifier,
                    source=args.storage_invoice_source,
                    line_status=args.storage_invoice_line_status,
                )
            elif args.storage_invoice_line_summary_profile:
                result = artifact_storage_invoice_line_summary_profile(
                    db,
                    limit=args.limit,
                    provider=args.storage_price_provider,
                    invoice_line_kind=args.storage_invoice_line_kind,
                )
            elif args.storage_cost_allocation_record:
                result = record_artifact_storage_cost_allocation(
                    db,
                    cost_scope_kind=args.storage_cost_scope_kind,
                    cost_scope_identifier=args.storage_cost_scope_identifier,
                    allocation_ratio=args.storage_allocation_ratio,
                    allocation_basis=args.storage_allocation_basis,
                    reconciliation_key_hash_prefix=args.storage_reconciliation_key_hash_prefix,
                    provider=args.storage_price_provider,
                    billing_period_start=args.storage_billing_period_start,
                    billing_period_end=args.storage_billing_period_end,
                    source_cost=args.storage_allocation_source_cost,
                    source=args.storage_allocation_source,
                )
            elif args.storage_cost_allocation_profile:
                result = artifact_storage_cost_allocation_profile(
                    db,
                    limit=args.limit,
                    cost_scope_kind=args.storage_cost_scope_kind,
                    provider=args.storage_price_provider,
                )
            elif args.storage_cost_allocation_rule_record:
                result = record_artifact_storage_cost_allocation_rule(
                    db,
                    cost_scope_kind=args.storage_cost_scope_kind,
                    cost_scope_identifier=args.storage_cost_scope_identifier,
                    allocation_ratio=args.storage_allocation_ratio,
                    allocation_basis=args.storage_allocation_basis,
                    provider=args.storage_price_provider,
                    effective_from=args.storage_allocation_rule_effective_from,
                    effective_to=args.storage_allocation_rule_effective_to,
                    source=args.storage_allocation_source,
                    rule_status=args.storage_allocation_rule_status,
                )
            elif args.storage_cost_allocation_rule_profile:
                result = artifact_storage_cost_allocation_rule_profile(
                    db,
                    limit=args.limit,
                    cost_scope_kind=args.storage_cost_scope_kind,
                    provider=args.storage_price_provider,
                    status=args.storage_allocation_rule_status,
                )
            elif args.storage_cost_allocation_rules_apply:
                result = apply_artifact_storage_cost_allocation_rules(
                    db,
                    reconciliation_key_hash_prefix=args.storage_reconciliation_key_hash_prefix,
                    provider=args.storage_price_provider,
                    limit=args.limit,
                    source=args.storage_allocation_source,
                )
            elif args.payload_contract_profile:
                result = artifact_payload_contract_profile(db, limit=args.limit)
            elif args.missing_reference_profile:
                result = artifact_storage_missing_reference_profile(db, prefix=args.prefix, limit=args.limit)
            elif args.immutable_write_policy_audit:
                if args.page or args.cursor:
                    result = artifact_storage_immutable_write_policy_audit_page(
                        db,
                        prefix=args.prefix,
                        limit=args.limit,
                        cursor=args.cursor,
                    )
                else:
                    result = artifact_storage_immutable_write_policy_audit(db, prefix=args.prefix, limit=args.limit)
            elif args.inventory_audit_plan:
                result = artifact_storage_inventory_audit_plan(
                    expected_object_count=args.expected_object_count,
                    average_key_bytes=args.average_key_bytes,
                    inventory_frequency=args.inventory_frequency,
                    shard_count=args.shard_count,
                )
            elif args.ocfl_lifecycle_plan:
                result = artifact_storage_ocfl_lifecycle_plan(
                    expected_payload_object_count=args.expected_payload_object_count,
                    average_payload_bytes=args.average_payload_bytes,
                    inventory_segment_object_count=args.inventory_segment_object_count,
                    average_inventory_entry_bytes=args.average_inventory_entry_bytes,
                    shard_count=args.shard_count,
                )
            elif args.object_lock_verification_profile:
                result = artifact_storage_object_lock_verification_profile(db, prefix=args.prefix, limit=args.limit)
            elif args.approve_plan:
                result = approve_artifact_storage_deletion_plan(
                    db,
                    _read_json_file(args.approve_plan),
                    approved_by=args.approved_by,
                    approval_note=args.approval_note,
                )
            elif args.approval_status:
                if args.approval_status_plan:
                    result = artifact_storage_deletion_approval_status(
                        db,
                        plan_id=args.approval_status,
                        current_plan=_read_json_file(args.approval_status_plan),
                    )
                else:
                    result = artifact_storage_deletion_approval_status(db, plan_id=args.approval_status)
            elif args.deletion_plan:
                if args.page or args.cursor:
                    result = artifact_storage_deletion_plan_page(
                        db,
                        prefix=args.prefix,
                        limit=args.limit,
                        cursor=args.cursor,
                        min_age_seconds=args.min_age_seconds,
                    )
                else:
                    result = artifact_storage_deletion_plan(
                        db,
                        prefix=args.prefix,
                        limit=args.limit,
                        min_age_seconds=args.min_age_seconds,
                    )
            elif args.delete:
                if args.approved_plan_page:
                    result = cleanup_orphan_artifacts_for_deletion_plan_page(
                        db,
                        _read_json_file(args.approved_plan_page),
                    )
                else:
                    result = cleanup_orphan_artifacts(
                        db,
                        prefix=args.prefix,
                        limit=args.limit,
                        min_age_seconds=args.min_age_seconds,
                        required_approved_plan_id=args.require_approved_plan_id,
                    )
            else:
                result = audit_artifact_storage(db, prefix=args.prefix, limit=args.limit)
        finally:
            db.close()
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-reindex":
        db = SessionLocal()
        try:
            result = rebuild_search_documents(db, limit=args.limit)
            _commit_session(db)
        except Exception:
            _rollback_session(db)
            raise
        finally:
            db.close()
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-enqueue":
        db = SessionLocal()
        try:
            result = enqueue_capture_search_index_work_item(
                db,
                capture_kind=args.capture_kind,
                capture_id=args.capture_id,
                source=args.source,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item":
        db = SessionLocal()
        try:
            result = process_next_search_index_work_item(
                db,
                worker_id=args.worker_id,
                visibility_timeout_seconds=args.visibility_timeout_seconds,
                retry_delay_seconds=args.retry_delay_seconds,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item-claim-next":
        db = SessionLocal()
        try:
            result = claim_next_search_index_work_item(
                db,
                worker_id=args.worker_id,
                visibility_timeout_seconds=args.visibility_timeout_seconds,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item-heartbeat":
        db = SessionLocal()
        try:
            result = heartbeat_search_index_work_item(
                db,
                work_item_id=args.work_item_id,
                worker_id=args.worker_id,
                claim_token=args.claim_token,
                worker_stage=args.worker_stage,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item-renew":
        db = SessionLocal()
        try:
            result = renew_search_index_work_item_claim(
                db,
                work_item_id=args.work_item_id,
                worker_id=args.worker_id,
                claim_token=args.claim_token,
                visibility_timeout_seconds=args.visibility_timeout_seconds,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item-process-claimed":
        db = SessionLocal()
        try:
            result = process_claimed_search_index_work_item(
                db,
                work_item_id=args.work_item_id,
                worker_id=args.worker_id,
                claim_token=args.claim_token,
                retry_delay_seconds=args.retry_delay_seconds,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-queue-lag-profile":
        db = SessionLocal()
        try:
            result = search_index_work_queue_lag_profile(db, limit=args.limit)
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-queue-alert-profile":
        db = SessionLocal()
        try:
            result = search_index_work_queue_alert_profile(
                db,
                limit=args.limit,
                pending_due_warning_threshold=args.pending_due_warning_threshold,
                pending_due_critical_threshold=args.pending_due_critical_threshold,
                oldest_due_age_warning_seconds=args.oldest_due_age_warning_seconds,
                oldest_due_age_critical_seconds=args.oldest_due_age_critical_seconds,
                retry_pending_warning_threshold=args.retry_pending_warning_threshold,
                retry_pending_critical_threshold=args.retry_pending_critical_threshold,
                claimed_expired_warning_threshold=args.claimed_expired_warning_threshold,
                claimed_expired_critical_threshold=args.claimed_expired_critical_threshold,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item-liveness-profile":
        db = SessionLocal()
        try:
            result = search_index_work_item_liveness_profile(
                db,
                limit=args.limit,
                expiring_soon_seconds=args.expiring_soon_seconds,
                heartbeat_stale_after_seconds=args.heartbeat_stale_after_seconds,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-lease-acquire":
        db = SessionLocal()
        try:
            result = acquire_search_index_worker_lease(
                db,
                worker_id=args.worker_id,
                worker_group=args.worker_group,
                lease_duration_seconds=args.lease_duration_seconds,
                heartbeat_interval_seconds=args.heartbeat_interval_seconds,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-lease-renew":
        db = SessionLocal()
        try:
            result = renew_search_index_worker_lease(
                db,
                worker_id=args.worker_id,
                worker_group=args.worker_group,
                lease_generation=args.lease_generation,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-lease-release":
        db = SessionLocal()
        try:
            result = release_search_index_worker_lease(
                db,
                worker_id=args.worker_id,
                worker_group=args.worker_group,
                lease_generation=args.lease_generation,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-lease-expire-stale":
        db = SessionLocal()
        try:
            result = expire_stale_search_index_worker_leases(
                db,
                limit=args.limit,
                worker_group=args.worker_group,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-lease-liveness-profile":
        db = SessionLocal()
        try:
            result = search_index_worker_lease_liveness_profile(
                db,
                limit=args.limit,
                worker_group=args.worker_group,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item-worker-fleet-profile":
        db = SessionLocal()
        try:
            result = search_index_work_item_worker_fleet_profile(
                db,
                limit=args.limit,
                expiring_soon_seconds=args.expiring_soon_seconds,
                heartbeat_stale_after_seconds=args.heartbeat_stale_after_seconds,
                target_ready_backlog_per_worker=args.target_ready_backlog_per_worker,
                max_recommended_worker_count=args.max_recommended_worker_count,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item-worker-fleet-recommendation-record":
        db = SessionLocal()
        try:
            result = record_search_index_work_item_worker_fleet_recommendation(
                db,
                worker_group=args.worker_group,
                limit=args.limit,
                expiring_soon_seconds=args.expiring_soon_seconds,
                heartbeat_stale_after_seconds=args.heartbeat_stale_after_seconds,
                target_ready_backlog_per_worker=args.target_ready_backlog_per_worker,
                max_recommended_worker_count=args.max_recommended_worker_count,
                force_record=args.force_record,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-fleet-recommendation-profile":
        db = SessionLocal()
        try:
            result = search_index_worker_fleet_recommendation_profile(
                db,
                limit=args.limit,
                worker_group=args.worker_group,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-fleet-target-record":
        db = SessionLocal()
        try:
            result = record_search_index_worker_fleet_target(
                db,
                worker_group=args.worker_group,
                recommendation_limit=args.recommendation_limit,
                current_worker_count=args.current_worker_count,
                min_worker_count=args.min_worker_count,
                max_worker_count=args.max_worker_count,
                force_record=args.force_record,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-fleet-target-profile":
        db = SessionLocal()
        try:
            result = search_index_worker_fleet_target_profile(
                db,
                limit=args.limit,
                worker_group=args.worker_group,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-fleet-target-claim-next":
        db = SessionLocal()
        try:
            result = claim_next_search_index_worker_fleet_target(
                db,
                orchestrator_id=args.orchestrator_id,
                worker_group=args.worker_group,
                visibility_timeout_seconds=args.visibility_timeout_seconds,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-fleet-target-complete":
        db = SessionLocal()
        try:
            result = complete_search_index_worker_fleet_target(
                db,
                target_id=args.target_id,
                orchestrator_id=args.orchestrator_id,
                claim_token=args.claim_token,
                completion_status=args.completion_status,
                observed_worker_count=args.observed_worker_count,
                error_kind=args.error_kind,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-fleet-target-reclaim":
        db = SessionLocal()
        try:
            result = reclaim_expired_search_index_worker_fleet_targets(
                db,
                limit=args.limit,
                worker_group=args.worker_group,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-fleet-target-applier-daemon":
        try:
            target_apply_fn: Callable[..., dict[str, object]] | None = None
            dry_run = True
            kubernetes_scale_apply_enabled = False
            kubernetes_scale_control_loop_apply_enabled = False
            if args.apply_kubernetes_scale and args.apply_kubernetes_control_loop_scale:
                raise ValueError("--apply-kubernetes-scale and --apply-kubernetes-control-loop-scale are mutually exclusive")
            if args.apply_kubernetes_scale:
                _validate_search_index_worker_fleet_target_kubernetes_scale_request(
                    kubernetes_api_server_url=args.kubernetes_api_server_url,
                    kubernetes_namespace=args.kubernetes_namespace,
                    kubernetes_deployment_name=args.kubernetes_deployment_name,
                    kubernetes_bearer_token_env=args.kubernetes_bearer_token_env,
                    kubernetes_bearer_token_file=args.kubernetes_bearer_token_file,
                    kubernetes_insecure_skip_tls_verify=args.kubernetes_insecure_skip_tls_verify,
                    kubernetes_timeout_seconds=args.kubernetes_timeout_seconds,
                )

                def target_apply_fn(*, target: object, claim: dict[str, object]) -> dict[str, object]:
                    return apply_search_index_worker_fleet_target_kubernetes_scale(
                        target=target,
                        claim=claim,
                        kubernetes_api_server_url=args.kubernetes_api_server_url,
                        kubernetes_namespace=args.kubernetes_namespace,
                        kubernetes_deployment_name=args.kubernetes_deployment_name,
                        kubernetes_bearer_token_env=args.kubernetes_bearer_token_env,
                        kubernetes_bearer_token_file=args.kubernetes_bearer_token_file,
                        kubernetes_insecure_skip_tls_verify=args.kubernetes_insecure_skip_tls_verify,
                        kubernetes_timeout_seconds=args.kubernetes_timeout_seconds,
                    )

                dry_run = False
                kubernetes_scale_apply_enabled = True
            if args.apply_kubernetes_control_loop_scale:

                def target_apply_fn(*, target: object, claim: dict[str, object]) -> dict[str, object]:
                    return apply_search_index_worker_fleet_target_kubernetes_scale_control_loop(
                        target=target,
                        claim=claim,
                        apply=True,
                        kubernetes_api_server_url=args.kubernetes_api_server_url,
                        kubernetes_namespace=args.kubernetes_namespace,
                        kubernetes_deployment_name=args.kubernetes_deployment_name,
                        kubernetes_bearer_token_env=args.kubernetes_bearer_token_env,
                        kubernetes_bearer_token_file=args.kubernetes_bearer_token_file,
                        require_bearer_token=args.require_bearer_token,
                        kubernetes_insecure_skip_tls_verify=args.kubernetes_insecure_skip_tls_verify,
                        kubernetes_timeout_seconds=args.kubernetes_timeout_seconds,
                    )

                dry_run = False
                kubernetes_scale_apply_enabled = True
                kubernetes_scale_control_loop_apply_enabled = True
            result = run_search_index_worker_fleet_target_applier_daemon(
                orchestrator_id=args.orchestrator_id,
                worker_group=args.worker_group,
                visibility_timeout_seconds=args.visibility_timeout_seconds,
                tick_interval_seconds=args.tick_interval_seconds,
                max_targets_per_tick=args.max_targets_per_tick,
                max_ticks=args.max_ticks,
                dry_run=dry_run,
                complete_dry_run=args.complete_dry_run,
                observed_worker_count=args.observed_worker_count,
                advisory_lock_key=args.advisory_lock_key,
                target_apply_fn=target_apply_fn,
                kubernetes_scale_apply_enabled=kubernetes_scale_apply_enabled,
                kubernetes_scale_control_loop_apply_enabled=kubernetes_scale_control_loop_apply_enabled,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-fleet-target-kubernetes-scale-readiness-profile":
        try:
            result = search_index_worker_fleet_target_kubernetes_scale_readiness_profile(
                kubernetes_api_server_url=args.kubernetes_api_server_url,
                kubernetes_namespace=args.kubernetes_namespace,
                kubernetes_deployment_name=args.kubernetes_deployment_name,
                kubernetes_bearer_token_env=args.kubernetes_bearer_token_env,
                kubernetes_bearer_token_file=args.kubernetes_bearer_token_file,
                require_bearer_token=args.require_bearer_token,
                kubernetes_insecure_skip_tls_verify=args.kubernetes_insecure_skip_tls_verify,
                kubernetes_timeout_seconds=args.kubernetes_timeout_seconds,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-fleet-target-kubernetes-scale-rbac-check":
        try:
            result = check_search_index_worker_fleet_target_kubernetes_scale_rbac(
                kubernetes_api_server_url=args.kubernetes_api_server_url,
                kubernetes_namespace=args.kubernetes_namespace,
                kubernetes_deployment_name=args.kubernetes_deployment_name,
                kubernetes_bearer_token_env=args.kubernetes_bearer_token_env,
                kubernetes_bearer_token_file=args.kubernetes_bearer_token_file,
                kubernetes_insecure_skip_tls_verify=args.kubernetes_insecure_skip_tls_verify,
                kubernetes_timeout_seconds=args.kubernetes_timeout_seconds,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-fleet-target-kubernetes-scale-current-profile":
        try:
            result = search_index_worker_fleet_target_kubernetes_scale_current_profile(
                kubernetes_api_server_url=args.kubernetes_api_server_url,
                kubernetes_namespace=args.kubernetes_namespace,
                kubernetes_deployment_name=args.kubernetes_deployment_name,
                kubernetes_bearer_token_env=args.kubernetes_bearer_token_env,
                kubernetes_bearer_token_file=args.kubernetes_bearer_token_file,
                kubernetes_insecure_skip_tls_verify=args.kubernetes_insecure_skip_tls_verify,
                kubernetes_timeout_seconds=args.kubernetes_timeout_seconds,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-fleet-target-kubernetes-scale-reconciliation-profile":
        try:
            result = search_index_worker_fleet_target_kubernetes_scale_reconciliation_profile(
                desired_worker_count=args.desired_worker_count,
                kubernetes_api_server_url=args.kubernetes_api_server_url,
                kubernetes_namespace=args.kubernetes_namespace,
                kubernetes_deployment_name=args.kubernetes_deployment_name,
                kubernetes_bearer_token_env=args.kubernetes_bearer_token_env,
                kubernetes_bearer_token_file=args.kubernetes_bearer_token_file,
                kubernetes_insecure_skip_tls_verify=args.kubernetes_insecure_skip_tls_verify,
                kubernetes_timeout_seconds=args.kubernetes_timeout_seconds,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-fleet-target-kubernetes-scale-control-loop-profile":
        try:
            result = search_index_worker_fleet_target_kubernetes_scale_control_loop_profile(
                desired_worker_count=args.desired_worker_count,
                kubernetes_api_server_url=args.kubernetes_api_server_url,
                kubernetes_namespace=args.kubernetes_namespace,
                kubernetes_deployment_name=args.kubernetes_deployment_name,
                kubernetes_bearer_token_env=args.kubernetes_bearer_token_env,
                kubernetes_bearer_token_file=args.kubernetes_bearer_token_file,
                require_bearer_token=args.require_bearer_token,
                kubernetes_insecure_skip_tls_verify=args.kubernetes_insecure_skip_tls_verify,
                kubernetes_timeout_seconds=args.kubernetes_timeout_seconds,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply":
        try:
            result = search_index_worker_fleet_target_kubernetes_scale_control_loop_apply(
                desired_worker_count=args.desired_worker_count,
                apply=args.apply,
                kubernetes_api_server_url=args.kubernetes_api_server_url,
                kubernetes_namespace=args.kubernetes_namespace,
                kubernetes_deployment_name=args.kubernetes_deployment_name,
                kubernetes_bearer_token_env=args.kubernetes_bearer_token_env,
                kubernetes_bearer_token_file=args.kubernetes_bearer_token_file,
                require_bearer_token=args.require_bearer_token,
                kubernetes_insecure_skip_tls_verify=args.kubernetes_insecure_skip_tls_verify,
                kubernetes_timeout_seconds=args.kubernetes_timeout_seconds,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-worker-fleet-target-kubernetes-scale-control-loop-daemon":
        try:
            result = run_search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon(
                desired_worker_count=args.desired_worker_count,
                apply=args.apply,
                tick_interval_seconds=args.tick_interval_seconds,
                max_ticks=args.max_ticks,
                kubernetes_api_server_url=args.kubernetes_api_server_url,
                kubernetes_namespace=args.kubernetes_namespace,
                kubernetes_deployment_name=args.kubernetes_deployment_name,
                kubernetes_bearer_token_env=args.kubernetes_bearer_token_env,
                kubernetes_bearer_token_file=args.kubernetes_bearer_token_file,
                require_bearer_token=args.require_bearer_token,
                kubernetes_insecure_skip_tls_verify=args.kubernetes_insecure_skip_tls_verify,
                kubernetes_timeout_seconds=args.kubernetes_timeout_seconds,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item-liveness-alert-profile":
        db = SessionLocal()
        try:
            result = search_index_work_item_liveness_alert_profile(
                db,
                limit=args.limit,
                expiring_soon_seconds=args.expiring_soon_seconds,
                heartbeat_stale_after_seconds=args.heartbeat_stale_after_seconds,
                expiring_soon_warning_threshold=args.expiring_soon_warning_threshold,
                expiring_soon_critical_threshold=args.expiring_soon_critical_threshold,
                expired_lease_warning_threshold=args.expired_lease_warning_threshold,
                expired_lease_critical_threshold=args.expired_lease_critical_threshold,
                missing_lease_warning_threshold=args.missing_lease_warning_threshold,
                missing_lease_critical_threshold=args.missing_lease_critical_threshold,
                stale_heartbeat_warning_threshold=args.stale_heartbeat_warning_threshold,
                stale_heartbeat_critical_threshold=args.stale_heartbeat_critical_threshold,
                missing_heartbeat_warning_threshold=args.missing_heartbeat_warning_threshold,
                missing_heartbeat_critical_threshold=args.missing_heartbeat_critical_threshold,
                oldest_expired_lease_age_warning_seconds=args.oldest_expired_lease_age_warning_seconds,
                oldest_expired_lease_age_critical_seconds=args.oldest_expired_lease_age_critical_seconds,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item-slo-profile":
        db = SessionLocal()
        try:
            result = search_index_work_item_slo_profile(
                db,
                limit=args.limit,
                expiring_soon_seconds=args.expiring_soon_seconds,
                heartbeat_stale_after_seconds=args.heartbeat_stale_after_seconds,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item-prometheus-metrics":
        db = SessionLocal()
        try:
            result = search_index_work_item_prometheus_metrics(
                db,
                limit=args.limit,
                expiring_soon_seconds=args.expiring_soon_seconds,
                heartbeat_stale_after_seconds=args.heartbeat_stale_after_seconds,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(result, end="")
        return

    if args.command == "search-index-work-item-prometheus-alert-rules":
        print(search_index_work_item_prometheus_alert_rules(), end="")
        return

    if args.command == "search-index-work-item-alert-webhook-notify":
        try:
            resolved_webhook_url, _webhook_url_source = _resolve_cli_webhook_url(
                webhook_url=args.webhook_url,
                webhook_url_env=args.webhook_url_env,
                webhook_url_file=args.webhook_url_file,
                require_value=True,
                allow_insecure_http=args.allow_insecure_http,
            )
        except ValueError as exc:
            parser.error(str(exc))
        db = SessionLocal()
        try:
            result = deliver_search_index_work_item_alert_webhook(
                db,
                webhook_url=resolved_webhook_url,
                dry_run=not args.send,
                min_status=args.min_status,
                timeout_seconds=args.timeout_seconds,
                limit=args.limit,
                expiring_soon_seconds=args.expiring_soon_seconds,
                heartbeat_stale_after_seconds=args.heartbeat_stale_after_seconds,
                allow_insecure_http=args.allow_insecure_http,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item-alert-notification-enqueue":
        try:
            resolved_webhook_url, _webhook_url_source = _resolve_cli_webhook_url(
                webhook_url=args.webhook_url,
                webhook_url_env=args.webhook_url_env,
                webhook_url_file=args.webhook_url_file,
                require_value=True,
                allow_insecure_http=args.allow_insecure_http,
            )
        except ValueError as exc:
            parser.error(str(exc))
        db = SessionLocal()
        try:
            result = enqueue_search_index_work_item_alert_notification(
                db,
                webhook_url=resolved_webhook_url,
                target_key=args.target_key,
                min_status=args.min_status,
                max_attempts=args.max_attempts,
                limit=args.limit,
                expiring_soon_seconds=args.expiring_soon_seconds,
                heartbeat_stale_after_seconds=args.heartbeat_stale_after_seconds,
                allow_insecure_http=args.allow_insecure_http,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item-alert-notification-deliver-next":
        try:
            resolved_webhook_url, _webhook_url_source = _resolve_cli_webhook_url(
                webhook_url=args.webhook_url,
                webhook_url_env=args.webhook_url_env,
                webhook_url_file=args.webhook_url_file,
                require_value=True,
                allow_insecure_http=args.allow_insecure_http,
            )
        except ValueError as exc:
            parser.error(str(exc))
        db = SessionLocal()
        try:
            result = deliver_next_search_index_work_item_alert_notification(
                db,
                webhook_url=resolved_webhook_url,
                target_key=args.target_key,
                dry_run=not args.send,
                retry_delay_seconds=args.retry_delay_seconds,
                timeout_seconds=args.timeout_seconds,
                allow_insecure_http=args.allow_insecure_http,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item-alert-notification-delivery-daemon":
        try:
            result = run_search_index_alert_notification_delivery_daemon(
                worker_id=args.worker_id,
                webhook_url=args.webhook_url,
                webhook_url_env=args.webhook_url_env,
                webhook_url_file=args.webhook_url_file,
                target_key=args.target_key,
                dry_run=not args.send,
                retry_delay_seconds=args.retry_delay_seconds,
                timeout_seconds=args.timeout_seconds,
                tick_interval_seconds=args.tick_interval_seconds,
                max_notifications_per_tick=args.max_notifications_per_tick,
                max_ticks=args.max_ticks,
                allow_insecure_http=args.allow_insecure_http,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item-alert-notification-webhook-readiness-profile":
        result = search_index_work_item_alert_notification_webhook_readiness_profile(
            webhook_url=args.webhook_url,
            webhook_url_env=args.webhook_url_env,
            webhook_url_file=args.webhook_url_file,
            allow_insecure_http=args.allow_insecure_http,
            timeout_seconds=args.timeout_seconds,
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item-alert-notification-queue-profile":
        db = SessionLocal()
        try:
            result = search_index_alert_notification_queue_profile(
                db,
                limit=args.limit,
                target_key=args.target_key,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item-runbook-profile":
        db = SessionLocal()
        try:
            result = search_index_work_item_runbook_profile(
                db,
                limit=args.limit,
                expiring_soon_seconds=args.expiring_soon_seconds,
                heartbeat_stale_after_seconds=args.heartbeat_stale_after_seconds,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-coverage-repair-enqueue-sweep":
        db = SessionLocal()
        try:
            result = enqueue_missing_capture_search_index_work_items(
                db,
                limit=args.limit,
                source=args.source,
                max_attempts=args.max_attempts,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item-reclaim":
        db = SessionLocal()
        try:
            result = reclaim_expired_search_index_work_items(
                db,
                limit=args.limit,
                retry_delay_seconds=args.retry_delay_seconds,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-index-work-item-daemon":
        try:
            result = run_search_index_work_item_daemon(
                worker_id=args.worker_id,
                worker_group=args.worker_group,
                worker_lease_duration_seconds=args.worker_lease_duration_seconds,
                worker_heartbeat_interval_seconds=args.worker_heartbeat_interval_seconds,
                worker_lease_enabled=not args.disable_worker_lease,
                tick_interval_seconds=args.tick_interval_seconds,
                visibility_timeout_seconds=args.visibility_timeout_seconds,
                retry_delay_seconds=args.retry_delay_seconds,
                max_work_items_per_tick=args.max_work_items_per_tick,
                max_ticks=args.max_ticks,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-indexer-daemon":
        try:
            result = run_search_indexer_daemon(
                worker_id=args.worker_id,
                batch_size=args.batch_size,
                tick_interval_seconds=args.tick_interval_seconds,
                max_ticks=args.max_ticks,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "artifact-storage-fixity-sample-daemon":
        try:
            result = run_artifact_storage_fixity_sample_daemon(
                worker_id=args.worker_id,
                tick_interval_seconds=args.tick_interval_seconds,
                daily_sample_rate=args.daily_sample_rate,
                rolling_rescan_interval_days=args.rolling_rescan_interval_days,
                sample_day=args.sample_day,
                sample_seed=args.sample_seed,
                digest_prefix_length=args.digest_prefix_length,
                limit=args.limit,
                max_ticks=args.max_ticks,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "artifact-storage-payload-fixity-verifier-daemon":
        try:
            result = run_artifact_storage_payload_fixity_verifier_daemon(
                worker_id=args.worker_id,
                tick_interval_seconds=args.tick_interval_seconds,
                daily_sample_rate=args.daily_sample_rate,
                rolling_rescan_interval_days=args.rolling_rescan_interval_days,
                sample_day=args.sample_day,
                sample_seed=args.sample_seed,
                digest_prefix_length=args.digest_prefix_length,
                limit=args.limit,
                max_payload_bytes=args.max_payload_bytes,
                max_ticks=args.max_ticks,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "artifact-storage-payload-fixity-work-item-verifier-daemon":
        try:
            result = run_artifact_storage_payload_fixity_work_item_verifier_daemon(
                worker_id=args.worker_id,
                tick_interval_seconds=args.tick_interval_seconds,
                visibility_timeout_seconds=args.visibility_timeout_seconds,
                digest_prefix_length=args.digest_prefix_length,
                max_payload_bytes=args.max_payload_bytes,
                retry_delay_seconds=args.retry_delay_seconds,
                max_ticks=args.max_ticks,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "artifact-storage-payload-fixity-work-item-reclaim-daemon":
        try:
            result = run_artifact_storage_payload_fixity_work_item_reclaim_daemon(
                worker_id=args.worker_id,
                tick_interval_seconds=args.tick_interval_seconds,
                limit=args.limit,
                retry_delay_seconds=args.retry_delay_seconds,
                max_ticks=args.max_ticks,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "artifact-storage-payload-fixity-work-item-renew":
        db = SessionLocal()
        try:
            result = renew_artifact_storage_payload_fixity_work_item_claim(
                db,
                work_item_id=args.work_item_id,
                worker_id=args.worker_id,
                claim_token=args.claim_token,
                visibility_timeout_seconds=args.visibility_timeout_seconds,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "artifact-storage-payload-fixity-work-item-heartbeat":
        db = SessionLocal()
        try:
            result = heartbeat_artifact_storage_payload_fixity_work_item(
                db,
                work_item_id=args.work_item_id,
                worker_id=args.worker_id,
                claim_token=args.claim_token,
                worker_stage=args.worker_stage,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "artifact-storage-payload-fixity-work-item-liveness-profile":
        db = SessionLocal()
        try:
            result = artifact_storage_payload_fixity_work_item_liveness_profile(
                db,
                heartbeat_stale_after_seconds=args.heartbeat_stale_after_seconds,
                limit=args.limit,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "artifact-storage-deletion-plan-page-daemon":
        try:
            result = run_artifact_storage_deletion_plan_page_daemon(
                worker_id=args.worker_id,
                prefix=args.prefix,
                limit=args.limit,
                cursor=args.cursor,
                min_age_seconds=args.min_age_seconds,
                tick_interval_seconds=args.tick_interval_seconds,
                max_ticks=args.max_ticks,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "artifact-storage-missing-reference-daemon":
        try:
            result = run_artifact_storage_missing_reference_daemon(
                worker_id=args.worker_id,
                prefix=args.prefix,
                limit=args.limit,
                tick_interval_seconds=args.tick_interval_seconds,
                max_ticks=args.max_ticks,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "artifact-storage-inventory-manifest-profile":
        db = SessionLocal()
        try:
            result = artifact_storage_inventory_manifest_profile(
                db,
                manifest_key=args.manifest_key,
                manifest_format=args.manifest_format,
                prefix=args.prefix,
                limit=args.limit,
                max_manifest_bytes=args.max_manifest_bytes,
                max_inventory_rows=args.max_inventory_rows,
                complete_manifest=args.complete_manifest,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "artifact-storage-inventory-manifest-record":
        db = SessionLocal()
        try:
            result = record_artifact_storage_inventory_manifest_run(
                db,
                manifest_key=args.manifest_key,
                manifest_format=args.manifest_format,
                prefix=args.prefix,
                limit=args.limit,
                max_manifest_bytes=args.max_manifest_bytes,
                max_inventory_rows=args.max_inventory_rows,
                complete_manifest=args.complete_manifest,
                worker_id=args.worker_id,
                run_id=args.run_id,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "artifact-storage-inventory-manifest-ledger-reconciliation-profile":
        db = SessionLocal()
        try:
            result = artifact_storage_inventory_manifest_ledger_reconciliation_profile(
                db,
                limit=args.limit,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "artifact-storage-missing-reference-repair":
        db = SessionLocal()
        try:
            result = repair_missing_artifact_storage_references(
                db,
                prefix=args.prefix,
                limit=args.limit,
                apply_repairs=args.apply,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "artifact-storage-object-lock-readiness-daemon":
        try:
            result = run_artifact_storage_object_lock_readiness_daemon(
                worker_id=args.worker_id,
                limit=args.limit,
                tick_interval_seconds=args.tick_interval_seconds,
                max_ticks=args.max_ticks,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "frontier-expire-leases":
        db = SessionLocal()
        try:
            rows = archive_service.frontier_runner.expire_stale_leases(db, limit=args.limit)
            result = {
                "expired_count": len(rows),
                "items": [_serialize_frontier_lease(row) for row in rows],
            }
        finally:
            db.close()
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "frontier-worker-daemon":
        try:
            result = run_frontier_worker_daemon(
                worker_id=args.worker_id,
                shard_id=args.shard_id,
                crawl_job_id=args.crawl_job_id,
                tick_interval_seconds=args.tick_interval_seconds,
                lease_duration_seconds=args.lease_duration_seconds,
                heartbeat_interval_seconds=args.heartbeat_interval_seconds,
                worker_lease_generation=args.worker_lease_generation,
                host_partition_id=args.host_partition_id,
                worker_set_hash=args.worker_set_hash,
                max_ticks=args.max_ticks,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "generated-site-crawler-schedule-worker-daemon":
        try:
            result = run_generated_site_crawler_schedule_worker_daemon(
                worker_id=args.worker_id,
                tick_interval_seconds=args.tick_interval_seconds,
                visibility_timeout_seconds=args.visibility_timeout_seconds,
                max_ticks=args.max_ticks,
                complete_blocked_plan=args.complete_blocked_plan,
                launch_ready_plan_crawl_job=args.launch_ready_plan_crawl_job,
                enqueue_ready_plan_seeds=args.enqueue_ready_plan_seeds,
                advance_terminal_cursor=args.advance_terminal_cursor,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "generated-site-crawler-selector-drift-repair-planner-daemon":
        try:
            result = run_generated_site_crawler_selector_drift_repair_planner_daemon(
                worker_id=args.worker_id,
                tick_interval_seconds=args.tick_interval_seconds,
                visibility_timeout_seconds=args.visibility_timeout_seconds,
                max_ticks=args.max_ticks,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "generated-prompt-model-offline-replay-worker-daemon":
        try:
            result = run_generated_prompt_model_offline_replay_worker_daemon(
                worker_id=args.worker_id,
                tick_interval_seconds=args.tick_interval_seconds,
                visibility_timeout_seconds=args.visibility_timeout_seconds,
                min_pass_rate=args.min_pass_rate,
                complete=not args.no_complete,
                max_ticks=args.max_ticks,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "generated-learning-snapshot-export-worker-daemon":
        try:
            result = run_generated_learning_snapshot_export_worker_daemon(
                worker_id=args.worker_id,
                tick_interval_seconds=args.tick_interval_seconds,
                visibility_timeout_seconds=args.visibility_timeout_seconds,
                complete=not args.no_complete,
                max_ticks=args.max_ticks,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "generated-site-crawler-payload-quality-alert-notification-worker-daemon":
        try:
            result = run_generated_site_crawler_payload_quality_alert_notification_worker_daemon(
                worker_id=args.worker_id,
                target_key=args.target_key,
                webhook_url=args.webhook_url,
                webhook_url_env=args.webhook_url_env,
                webhook_url_file=args.webhook_url_file,
                dry_run=not args.send,
                allow_insecure_http=args.allow_insecure_http,
                timeout_seconds=args.timeout_seconds,
                tick_interval_seconds=args.tick_interval_seconds,
                visibility_timeout_seconds=args.visibility_timeout_seconds,
                retry_delay_seconds=args.retry_delay_seconds,
                max_notifications_per_tick=args.max_notifications_per_tick,
                max_ticks=args.max_ticks,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "generated-site-crawler-payload-quality-alert-notification-webhook-readiness-profile":
        result = generated_site_crawler_payload_quality_alert_notification_webhook_readiness_profile(
            webhook_url=args.webhook_url,
            webhook_url_env=args.webhook_url_env,
            webhook_url_file=args.webhook_url_file,
            allow_insecure_http=args.allow_insecure_http,
            timeout_seconds=args.timeout_seconds,
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "frontier-ready-queue-lag-notification-worker-daemon":
        try:
            result = run_frontier_ready_queue_lag_notification_worker_daemon(
                worker_id=args.worker_id,
                target_key=args.target_key,
                webhook_url=args.webhook_url,
                webhook_url_env=args.webhook_url_env,
                webhook_url_file=args.webhook_url_file,
                dry_run=not args.send,
                allow_insecure_http=args.allow_insecure_http,
                timeout_seconds=args.timeout_seconds,
                tick_interval_seconds=args.tick_interval_seconds,
                visibility_timeout_seconds=args.visibility_timeout_seconds,
                retry_delay_seconds=args.retry_delay_seconds,
                max_notifications_per_tick=args.max_notifications_per_tick,
                max_ticks=args.max_ticks,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "frontier-worker-lease-liveness-notification-worker-daemon":
        try:
            result = run_frontier_worker_lease_liveness_notification_worker_daemon(
                worker_id=args.worker_id,
                target_key=args.target_key,
                webhook_url=args.webhook_url,
                webhook_url_env=args.webhook_url_env,
                webhook_url_file=args.webhook_url_file,
                dry_run=not args.send,
                allow_insecure_http=args.allow_insecure_http,
                timeout_seconds=args.timeout_seconds,
                tick_interval_seconds=args.tick_interval_seconds,
                visibility_timeout_seconds=args.visibility_timeout_seconds,
                retry_delay_seconds=args.retry_delay_seconds,
                max_notifications_per_tick=args.max_notifications_per_tick,
                max_ticks=args.max_ticks,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "frontier-ready-queue-lag-notification-webhook-readiness-profile":
        result = frontier_ready_queue_lag_notification_webhook_readiness_profile(
            webhook_url=args.webhook_url,
            webhook_url_env=args.webhook_url_env,
            webhook_url_file=args.webhook_url_file,
            allow_insecure_http=args.allow_insecure_http,
            timeout_seconds=args.timeout_seconds,
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "frontier-worker-lease-liveness-notification-webhook-readiness-profile":
        result = frontier_worker_lease_liveness_notification_webhook_readiness_profile(
            webhook_url=args.webhook_url,
            webhook_url_env=args.webhook_url_env,
            webhook_url_file=args.webhook_url_file,
            allow_insecure_http=args.allow_insecure_http,
            timeout_seconds=args.timeout_seconds,
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "generated-site-crawler-frontier-payload-extraction-writer-daemon":
        try:
            result = run_generated_site_crawler_frontier_payload_extraction_writer_daemon(
                crawler_id=args.crawler_id,
                worker_id=args.worker_id,
                tick_interval_seconds=args.tick_interval_seconds,
                limit=args.limit,
                max_source_bytes=args.max_source_bytes,
                max_text_chars=args.max_text_chars,
                apply=args.apply,
                use_work_items=args.use_work_items,
                worker_group=args.worker_group,
                worker_lease_duration_seconds=args.worker_lease_duration_seconds,
                worker_heartbeat_interval_seconds=args.worker_heartbeat_interval_seconds,
                worker_lease_enabled=not args.disable_worker_lease,
                visibility_timeout_seconds=args.visibility_timeout_seconds,
                retry_delay_seconds=args.retry_delay_seconds,
                max_ticks=args.max_ticks,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "generated-site-crawler-payload-extraction-work-item-heartbeat":
        from webarchiver.application.generated_site_crawlers import GeneratedSiteCrawlerService

        db = SessionLocal()
        try:
            result = GeneratedSiteCrawlerService().heartbeat_payload_extraction_work_item(
                db,
                work_item_id=args.work_item_id,
                worker_id=args.worker_id,
                claim_token=args.claim_token,
                worker_stage=args.worker_stage,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "generated-site-crawler-payload-extraction-work-item-renew":
        from webarchiver.application.generated_site_crawlers import GeneratedSiteCrawlerService

        db = SessionLocal()
        try:
            result = GeneratedSiteCrawlerService().renew_payload_extraction_work_item_claim(
                db,
                work_item_id=args.work_item_id,
                worker_id=args.worker_id,
                claim_token=args.claim_token,
                visibility_timeout_seconds=args.visibility_timeout_seconds,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "generated-site-crawler-payload-extraction-work-item-liveness-profile":
        from webarchiver.application.generated_site_crawlers import GeneratedSiteCrawlerService

        db = SessionLocal()
        try:
            result = GeneratedSiteCrawlerService().payload_extraction_work_item_liveness_profile(
                db,
                heartbeat_stale_after_seconds=args.heartbeat_stale_after_seconds,
                limit=args.limit,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "generated-site-crawler-payload-extraction-worker-lease-acquire":
        from webarchiver.application.generated_site_crawlers import GeneratedSiteCrawlerService

        db = SessionLocal()
        try:
            result = GeneratedSiteCrawlerService().acquire_payload_extraction_worker_lease(
                db,
                worker_id=args.worker_id,
                worker_group=args.worker_group,
                lease_duration_seconds=args.lease_duration_seconds,
                heartbeat_interval_seconds=args.heartbeat_interval_seconds,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "generated-site-crawler-payload-extraction-worker-lease-renew":
        from webarchiver.application.generated_site_crawlers import GeneratedSiteCrawlerService

        db = SessionLocal()
        try:
            result = GeneratedSiteCrawlerService().renew_payload_extraction_worker_lease(
                db,
                worker_id=args.worker_id,
                worker_group=args.worker_group,
                lease_generation=args.lease_generation,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "generated-site-crawler-payload-extraction-worker-lease-release":
        from webarchiver.application.generated_site_crawlers import GeneratedSiteCrawlerService

        db = SessionLocal()
        try:
            result = GeneratedSiteCrawlerService().release_payload_extraction_worker_lease(
                db,
                worker_id=args.worker_id,
                worker_group=args.worker_group,
                lease_generation=args.lease_generation,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "generated-site-crawler-payload-extraction-worker-lease-expire-stale":
        from webarchiver.application.generated_site_crawlers import GeneratedSiteCrawlerService

        db = SessionLocal()
        try:
            result = GeneratedSiteCrawlerService().expire_stale_payload_extraction_worker_leases(
                db,
                limit=args.limit,
                worker_group=args.worker_group,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "generated-site-crawler-payload-extraction-worker-lease-liveness-profile":
        from webarchiver.application.generated_site_crawlers import GeneratedSiteCrawlerService

        db = SessionLocal()
        try:
            result = GeneratedSiteCrawlerService().payload_extraction_worker_lease_liveness_profile(
                db,
                limit=args.limit,
                worker_group=args.worker_group,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "generated-site-crawler-payload-extraction-worker-fleet-profile":
        from webarchiver.application.generated_site_crawlers import GeneratedSiteCrawlerService

        db = SessionLocal()
        try:
            result = GeneratedSiteCrawlerService().payload_extraction_worker_fleet_profile(
                db,
                limit=args.limit,
                worker_group=args.worker_group,
                heartbeat_stale_after_seconds=args.heartbeat_stale_after_seconds,
                target_ready_backlog_per_worker=args.target_ready_backlog_per_worker,
                max_recommended_worker_count=args.max_recommended_worker_count,
            )
        except ValueError as exc:
            parser.error(str(exc))
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "serve":
        uvicorn.run(app, host=args.host or settings.host, port=args.port or settings.port)
        return

    parser.error(f"Unknown command: {args.command}")


def build_ai_provider_smoke(*, provider: object | None = None) -> dict[str, object]:
    provider = provider or ClaudeProvider()
    provider_status = _provider_status_for_smoke(provider)
    try:
        result = provider.summarize_page(dict(_AI_PROVIDER_SMOKE_SNAPSHOT))
    except Exception as exc:
        return {
            "status": "error",
            "stage": "summarize_page",
            "error_kind": type(exc).__name__,
            "message": _redact_secret_values(str(exc)),
            "provider_status": provider_status,
        }
    summary = str(result.get("summary") or "").strip() if isinstance(result, dict) else ""
    prompt = result.get("prompt") if isinstance(result, dict) else {}
    lineage = result.get("lineage") if isinstance(result, dict) else {}
    public_lineage = _public_mapping(lineage if isinstance(lineage, dict) else {})
    public_prompt = {
        "key": prompt.get("key") if isinstance(prompt, dict) else None,
        "version": prompt.get("version") if isinstance(prompt, dict) else None,
        "schema_name": prompt.get("schema_name") if isinstance(prompt, dict) else None,
    }
    if not summary:
        return {
            "status": "error",
            "stage": result.get("stage") if isinstance(result, dict) else "summarize_page",
            "error_kind": "InvalidProviderOutput",
            "message": "AI provider smoke response did not include a non-empty summary",
            "provider": result.get("provider") if isinstance(result, dict) else None,
            "model": result.get("model") if isinstance(result, dict) else None,
            "summary_present": False,
            "summary_length": 0,
            "lineage": public_lineage,
            "prompt": public_prompt,
            "provider_status": provider_status,
        }
    return {
        "status": result.get("status") if isinstance(result, dict) else "unknown",
        "stage": result.get("stage") if isinstance(result, dict) else "summarize_page",
        "provider": result.get("provider") if isinstance(result, dict) else None,
        "model": result.get("model") if isinstance(result, dict) else None,
        "summary_present": True,
        "summary_length": len(summary),
        "confidence": result.get("confidence") if isinstance(result, dict) else None,
        "lineage": public_lineage,
        "prompt": public_prompt,
        "provider_status": provider_status,
    }


def generate_secret_key() -> str:
    return secrets.token_urlsafe(32)


def _read_json_file(path: str) -> dict[str, object]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("JSON file must contain an object")
    return payload


def build_productization_gate(
    *,
    provider_status_fn=build_ai_provider_status,
    smoke_fn=build_ai_provider_smoke,
    readiness_snapshot_fn=None,
) -> dict[str, object]:
    provider_status = provider_status_fn()
    smoke = smoke_fn()
    try:
        readiness = (readiness_snapshot_fn or _build_readiness_snapshot_for_gate)()
    except Exception as exc:
        readiness = {
            "status": "error",
            "error_kind": type(exc).__name__,
            "message": _redact_secret_values(str(exc)),
        }
    ai_provider_configured = (
        isinstance(provider_status, dict)
        and provider_status.get("status") == "configured"
        and bool(provider_status.get("api_key_configured"))
    )
    ai_provider_live_smoke = (
        isinstance(smoke, dict)
        and smoke.get("status") != "error"
        and bool(smoke.get("summary_present"))
    )
    readiness_snapshot_ready = _readiness_snapshot_ready(readiness)
    checks = {
        "ai_provider_configured": ai_provider_configured,
        "ai_provider_live_smoke": ai_provider_live_smoke,
        "readiness_snapshot_ready": readiness_snapshot_ready,
    }
    reasons: list[str] = []
    if not ai_provider_configured:
        reasons.append("AI provider is not configured")
    if not ai_provider_live_smoke:
        reasons.append("AI provider live smoke failed")
    if not readiness_snapshot_ready:
        reasons.append("Readiness snapshot failed" if _is_error_payload(readiness) else "Readiness snapshot is not ready")
    if not reasons:
        reasons.append("Productization gate checks are ready")
    return {
        "status": "ready" if all(checks.values()) else "not_ready",
        "checks": checks,
        "reasons": reasons,
        "ai_provider": _sanitize_public_payload(provider_status),
        "ai_provider_smoke": _sanitize_public_payload(smoke),
        "readiness": _sanitize_public_payload(readiness),
    }


def _build_readiness_snapshot_for_gate() -> dict[str, object]:
    db = SessionLocal()
    try:
        return build_readiness_snapshot(db)
    finally:
        db.close()


def _readiness_snapshot_ready(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    summary = payload.get("readiness_summary")
    return isinstance(summary, dict) and summary.get("status") == "ready"


def _is_error_payload(payload: object) -> bool:
    return isinstance(payload, dict) and payload.get("status") == "error"


def run_background_maintenance_daemon(
    *,
    max_run_seconds: float | None = None,
    force_enabled: bool = True,
    service: object | None = None,
    service_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, object]:
    return asyncio.run(
        _run_background_maintenance_daemon_async(
            max_run_seconds=max_run_seconds,
            force_enabled=force_enabled,
            service=service,
            service_factory=service_factory,
            sleep_fn=sleep_fn,
        )
    )


async def _run_background_maintenance_daemon_async(
    *,
    max_run_seconds: float | None,
    force_enabled: bool,
    service: object | None,
    service_factory: Callable[[], object] | None,
    sleep_fn: Callable[[float], Awaitable[None]],
) -> dict[str, object]:
    if max_run_seconds is not None and max_run_seconds < 0:
        raise ValueError("max_run_seconds must be >= 0")
    if not isinstance(force_enabled, bool):
        raise ValueError("force_enabled must be a boolean")
    if service is None:
        if service_factory is None:
            from webarchiver.api.background_maintenance import build_default_background_maintenance_service

            service_factory = build_default_background_maintenance_service
        service = service_factory()
    config = getattr(service, "config", None)
    if force_enabled and config is not None:
        setattr(config, "enabled", True)
    status_snapshot = getattr(service, "status_snapshot")
    start = getattr(service, "start")
    stop = getattr(service, "stop")
    started_at = datetime.now(UTC)
    initial_status = _sanitize_public_payload(status_snapshot())
    status = "stopped"
    try:
        await start()
        if max_run_seconds is None:
            while True:
                await sleep_fn(3600.0)
        else:
            await sleep_fn(max_run_seconds)
        status = "stopped_after_max_run_seconds" if max_run_seconds is not None else "stopped"
    except KeyboardInterrupt:
        status = "interrupted"
    finally:
        await stop()
    stopped_at = datetime.now(UTC)
    final_status = _sanitize_public_payload(status_snapshot())
    return {
        "profile": "background-maintenance-daemon-run-v1",
        "status": status,
        "force_enabled": force_enabled,
        "max_run_seconds": max_run_seconds,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "initial_background_maintenance": initial_status,
        "final_background_maintenance": final_status,
        "limitations": [
            "single_process_background_maintenance_daemon",
            "reuses_background_maintenance_service_loops",
            "not_leader_election",
            "not_distributed_worker_cluster",
            "not_exactly_once_worker_runtime",
        ],
    }


def run_frontier_worker_daemon(
    *,
    worker_id: str,
    shard_id: int,
    crawl_job_id: int | None = None,
    tick_interval_seconds: float = 1.0,
    lease_duration_seconds: int = 30,
    heartbeat_interval_seconds: int = 10,
    worker_lease_generation: int | None = None,
    host_partition_id: int | None = None,
    worker_set_hash: str | None = None,
    max_ticks: int | None = None,
    runner: object | None = None,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id = _validate_worker_daemon_request(
        worker_id=worker_id,
        shard_id=shard_id,
        crawl_job_id=crawl_job_id,
        tick_interval_seconds=tick_interval_seconds,
        lease_duration_seconds=lease_duration_seconds,
        heartbeat_interval_seconds=heartbeat_interval_seconds,
        worker_lease_generation=worker_lease_generation,
        host_partition_id=host_partition_id,
        max_ticks=max_ticks,
    )
    runner = runner or archive_service.frontier_runner
    session_factory = session_factory or SessionLocal
    acquired_worker_lease: dict[str, object] | None = None
    active_generation = worker_lease_generation
    if active_generation is None:
        db = session_factory()
        try:
            lease = runner.acquire_frontier_worker_lease(
                db,
                worker_id=worker_id,
                shard_id=shard_id,
                host_partition_id=host_partition_id,
                worker_set_hash=worker_set_hash,
                lease_duration_seconds=lease_duration_seconds,
                heartbeat_interval_seconds=heartbeat_interval_seconds,
            )
        finally:
            _close_session(db)
        active_generation = getattr(lease, "lease_generation", None)
        if not isinstance(active_generation, int) or isinstance(active_generation, bool) or active_generation < 1:
            raise ValueError("acquired worker lease did not include a valid lease_generation")
        acquired_worker_lease = _serialize_frontier_worker_lease(lease)

    started_at = datetime.now(UTC)
    tick_count = 0
    tick_status_counts: dict[str, int] = {}
    last_tick: object | None = None
    status = "stopped"
    try:
        while max_ticks is None or tick_count < max_ticks:
            db = session_factory()
            try:
                tick = runner.frontier_worker_tick(
                    db,
                    worker_id=worker_id,
                    shard_id=shard_id,
                    worker_lease_generation=active_generation,
                    crawl_job_id=crawl_job_id,
                )
            finally:
                _close_session(db)
            safe_tick = _sanitize_public_payload(tick)
            last_tick = safe_tick
            tick_count += 1
            tick_status = str(tick.get("status") if isinstance(tick, dict) else "unknown")
            tick_status_counts[tick_status] = tick_status_counts.get(tick_status, 0) + 1
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    stopped_at = datetime.now(UTC)
    return {
        "profile": "frontier-worker-daemon-run-v1",
        "status": status,
        "worker_id": worker_id,
        "shard_id": shard_id,
        "crawl_job_id": crawl_job_id,
        "worker_lease_generation": active_generation,
        "acquired_worker_lease": acquired_worker_lease,
        "tick_interval_seconds": tick_interval_seconds,
        "tick_count": tick_count,
        "tick_status_counts": tick_status_counts,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "limitations": [
            "single_process_worker_daemon",
            "requires_explicit_shard_assignment",
            "not_distributed_worker_cluster",
            "not_auto_rebalance",
            "not_leader_election",
            "not_exactly_once_worker_runtime",
        ],
    }


def deliver_next_frontier_ready_queue_lag_notification(
    db: object,
    *,
    worker_id: str,
    webhook_url: str | None,
    target_key: str | None = None,
    visibility_timeout_seconds: int = 300,
    retry_delay_seconds: int = 300,
    timeout_seconds: int = 5,
    allow_insecure_http: bool = False,
    runner: object | None = None,
    http_client_factory: Callable[..., object] = httpx.Client,
    now: datetime | None = None,
) -> dict[str, object]:
    delivery_now = now or datetime.now(UTC)
    worker_id = _required_trimmed_text(worker_id, field_name="worker_id", max_length=255)
    webhook_url_text, parsed_url = _validated_cli_webhook_url(
        webhook_url,
        allow_insecure_http=allow_insecure_http,
    )
    if isinstance(visibility_timeout_seconds, bool) or not 1 <= visibility_timeout_seconds <= 3600:
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
        raise ValueError("retry_delay_seconds must be between 0 and 86400")
    if isinstance(timeout_seconds, bool) or not 1 <= timeout_seconds <= 30:
        raise ValueError("timeout_seconds must be between 1 and 30")
    if runner is None:
        from webarchiver.application.frontier import FrontierRunner

        runner = FrontierRunner()

    claim = runner.claim_next_frontier_ready_queue_lag_notification(
        db,
        worker_id=worker_id,
        target_key=target_key,
        visibility_timeout_seconds=visibility_timeout_seconds,
        now=delivery_now,
    )
    claim_next_result = str(claim.get("claim_next_result") if isinstance(claim, dict) else "unknown")
    actual_endpoint_hash = _stable_hash_prefix(webhook_url_text)
    if claim_next_result != "claimed":
        return {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-delivery-worker-tick-v1",
            "source": "frontier_ready_queue_lag_notifications",
            "worker_tick_result": claim_next_result,
            "delivery_result": "idle",
            "sent": False,
            "target_key": target_key,
            "webhook_url_hash_prefix": actual_endpoint_hash,
            "webhook_url_returned": False,
            "notification_claim": _frontier_ready_queue_lag_notification_public_claim(claim),
            "delivery_record": None,
            "execution_policy": _frontier_ready_queue_lag_notification_delivery_worker_policy(
                notification_delivery=False
            ),
            "limitations": _frontier_ready_queue_lag_notification_delivery_worker_limitations(),
        }

    notification = claim.get("notification") if isinstance(claim, dict) else None
    notification_id = notification.get("notification_id") if isinstance(notification, dict) else None
    claim_token = claim.get("claim_token") if isinstance(claim, dict) else None
    if not isinstance(notification_id, int) or isinstance(notification_id, bool) or not isinstance(claim_token, str):
        raise ValueError("claim response missing notification_id or claim_token")

    payload = claim.get("payload") if isinstance(claim, dict) and isinstance(claim.get("payload"), dict) else {}
    http_status: int | None = None
    error_kind: str | None = None
    try:
        with http_client_factory(timeout=timeout_seconds) as client:
            response = client.post(
                webhook_url_text,
                json=payload,
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "webarchiver-frontier-ready-queue-lag-alert/1",
                },
            )
        status_code = getattr(response, "status_code", None)
        http_status = status_code if isinstance(status_code, int) and not isinstance(status_code, bool) else None
    except httpx.HTTPError as exc:
        error_kind = exc.__class__.__name__
    sent = http_status is not None and 200 <= http_status < 300
    current_attempt_count = (
        notification.get("attempt_count")
        if isinstance(notification, dict) and isinstance(notification.get("attempt_count"), int)
        else 0
    )
    max_attempts = (
        notification.get("max_attempts")
        if isinstance(notification, dict) and isinstance(notification.get("max_attempts"), int)
        else 3
    )
    if sent:
        delivery_result = "sent"
        record_error_kind = None
    elif current_attempt_count + 1 >= max_attempts:
        delivery_result = "failed"
        record_error_kind = error_kind or (f"http_{http_status}" if http_status is not None else "delivery_failed")
    else:
        delivery_result = "retry_scheduled"
        record_error_kind = error_kind or (f"http_{http_status}" if http_status is not None else "delivery_failed")
    delivery_record = runner.record_frontier_ready_queue_lag_notification_delivery_result(
        db,
        notification_id=notification_id,
        delivery_result=delivery_result,
        http_status=http_status,
        error_kind=record_error_kind,
        retry_delay_seconds=retry_delay_seconds,
        worker_id=worker_id,
        claim_token=claim_token,
        now=delivery_now,
    )
    return {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-delivery-worker-tick-v1",
        "source": "frontier_ready_queue_lag_notifications",
        "worker_tick_result": delivery_result,
        "delivery_result": delivery_result,
        "sent": sent,
        "target_key": target_key,
        "notification_id": notification_id,
        "webhook_url_hash_prefix": actual_endpoint_hash,
        "webhook_scheme": parsed_url.scheme,
        "webhook_url_returned": False,
        "payload_profile": payload.get("profile"),
        "http_status": http_status,
        "error_kind": record_error_kind,
        "notification_claim": _frontier_ready_queue_lag_notification_public_claim(claim),
        "delivery_record": delivery_record,
        "execution_policy": _frontier_ready_queue_lag_notification_delivery_worker_policy(notification_delivery=True),
        "limitations": _frontier_ready_queue_lag_notification_delivery_worker_limitations(),
    }


def run_frontier_ready_queue_lag_notification_worker_daemon(
    *,
    worker_id: str,
    target_key: str | None = None,
    webhook_url: str | None = None,
    webhook_url_env: str | None = None,
    webhook_url_file: str | None = None,
    dry_run: bool = True,
    allow_insecure_http: bool = False,
    timeout_seconds: int = 5,
    tick_interval_seconds: float = 5.0,
    visibility_timeout_seconds: int = 300,
    retry_delay_seconds: int = 300,
    max_notifications_per_tick: int = 1,
    max_ticks: int | None = None,
    runner: object | None = None,
    delivery_fn: Callable[..., dict[str, object]] | None = None,
    http_client_factory: Callable[..., object] = httpx.Client,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id = _validate_frontier_ready_queue_lag_notification_worker_daemon_request(
        worker_id=worker_id,
        dry_run=dry_run,
        webhook_url=webhook_url,
        webhook_url_env=webhook_url_env,
        webhook_url_file=webhook_url_file,
        allow_insecure_http=allow_insecure_http,
        timeout_seconds=timeout_seconds,
        tick_interval_seconds=tick_interval_seconds,
        visibility_timeout_seconds=visibility_timeout_seconds,
        retry_delay_seconds=retry_delay_seconds,
        max_notifications_per_tick=max_notifications_per_tick,
        max_ticks=max_ticks,
    )
    resolved_webhook_url, webhook_url_source = _resolve_cli_webhook_url(
        webhook_url=webhook_url,
        webhook_url_env=webhook_url_env,
        webhook_url_file=webhook_url_file,
        require_value=not dry_run,
        allow_insecure_http=allow_insecure_http,
    )
    if target_key is not None and not isinstance(target_key, str):
        raise ValueError("target_key must be a string when provided")
    target_key = target_key.strip() if isinstance(target_key, str) and target_key.strip() else None
    if runner is None:
        from webarchiver.application.frontier import FrontierRunner

        runner = FrontierRunner()
    session_factory = session_factory or SessionLocal
    delivery_fn = delivery_fn or deliver_next_frontier_ready_queue_lag_notification

    started_at = datetime.now(UTC)
    tick_count = 0
    notification_worker_call_count_total = 0
    sent_notification_count_total = 0
    retry_scheduled_notification_count_total = 0
    failed_notification_count_total = 0
    idle_tick_count_total = 0
    tick_result_counts: dict[str, int] = {}
    last_tick: object | None = None
    status = "stopped"
    try:
        while max_ticks is None or tick_count < max_ticks:
            tick_count += 1
            notifications_processed_this_tick = 0
            for _item_index in range(max_notifications_per_tick):
                db = session_factory()
                try:
                    if dry_run:
                        tick = runner.frontier_ready_queue_lag_notification_worker_tick(
                            db,
                            worker_id=worker_id,
                            target_key=target_key,
                            visibility_timeout_seconds=visibility_timeout_seconds,
                            retry_delay_seconds=retry_delay_seconds,
                            dry_run=True,
                        )
                    else:
                        tick = delivery_fn(
                            db,
                            worker_id=worker_id,
                            webhook_url=resolved_webhook_url,
                            target_key=target_key,
                            visibility_timeout_seconds=visibility_timeout_seconds,
                            retry_delay_seconds=retry_delay_seconds,
                            timeout_seconds=timeout_seconds,
                            allow_insecure_http=allow_insecure_http,
                            runner=runner,
                            http_client_factory=http_client_factory,
                        )
                    _commit_session(db)
                except Exception:
                    _rollback_session(db)
                    raise
                finally:
                    _close_session(db)
                notification_worker_call_count_total += 1
                safe_tick = _sanitize_public_payload(tick)
                last_tick = safe_tick
                tick_result = tick.get("worker_tick_result") if isinstance(tick, dict) else None
                if not isinstance(tick_result, str) or not tick_result:
                    tick_result = "unknown"
                if tick_result == "no_pending_notification":
                    if notifications_processed_this_tick == 0:
                        idle_tick_count_total += 1
                        tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
                    break
                tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
                if tick_result == "dry_run_retry_scheduled":
                    retry_scheduled_notification_count_total += 1
                elif tick_result == "sent":
                    sent_notification_count_total += 1
                elif tick_result == "retry_scheduled":
                    retry_scheduled_notification_count_total += 1
                elif tick_result == "failed":
                    failed_notification_count_total += 1
                notifications_processed_this_tick += 1
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    stopped_at = datetime.now(UTC)
    return {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-worker-daemon-run-v1",
        "status": status,
        "worker_id_hash_prefix": hashlib.sha256(worker_id.encode("utf-8")).hexdigest()[:16],
        "target_key": target_key,
        "dry_run": dry_run,
        "webhook_url_hash_prefix": _stable_hash_prefix(resolved_webhook_url) if resolved_webhook_url else None,
        "webhook_url_source": webhook_url_source,
        "webhook_url_returned": False,
        "allow_insecure_http": allow_insecure_http,
        "timeout_seconds": timeout_seconds,
        "tick_interval_seconds": tick_interval_seconds,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "retry_delay_seconds": retry_delay_seconds,
        "max_notifications_per_tick": max_notifications_per_tick,
        "tick_count": tick_count,
        "notification_worker_call_count_total": notification_worker_call_count_total,
        "sent_notification_count_total": sent_notification_count_total,
        "retry_scheduled_notification_count_total": retry_scheduled_notification_count_total,
        "failed_notification_count_total": failed_notification_count_total,
        "idle_tick_count_total": idle_tick_count_total,
        "tick_result_counts": dict(sorted(tick_result_counts.items())),
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "execution_policy": {
            "queue": "frontier_ready_queue_lag_notifications",
            "queue_consumer": "frontier_ready_queue_lag_notification_worker_tick",
            "single_process_worker_daemon": True,
            "bounded_notifications_per_tick": True,
            "dry_run_default": True,
            "explicit_send_required": True,
            "notification_delivery_performed": not dry_run,
            "records_delivery_placeholder": dry_run,
            "webhook_url_required": not dry_run,
            "webhook_url_returned": False,
            "raw_webhook_url_source_returned": False,
            "webhook_url_hash_only_returned": True,
            "claim_token_returned": False,
            "raw_worker_identity_returned": False,
            "batch_commit": True,
        },
        "limitations": [
            "single_process_frontier_ready_queue_lag_notification_worker_daemon",
            "bounded_frontier_ready_queue_lag_notifications_per_tick",
            "dry_run_delivery_placeholder_only" if dry_run else "explicit_send_required",
            "webhook_url_hash_only_returned",
            "webhook_url_env_or_file_supported",
            "not_secret_manager",
            "not_alertmanager_delivery",
            "not_distributed_notification_worker_fleet",
            "not_exactly_once_worker_runtime",
            "raw_webhook_urls_not_returned",
        ],
    }


def deliver_next_frontier_worker_lease_liveness_notification(
    db: object,
    *,
    worker_id: str,
    webhook_url: str | None,
    target_key: str | None = None,
    visibility_timeout_seconds: int = 300,
    retry_delay_seconds: int = 300,
    timeout_seconds: int = 5,
    allow_insecure_http: bool = False,
    runner: object | None = None,
    http_client_factory: Callable[..., object] = httpx.Client,
    now: datetime | None = None,
) -> dict[str, object]:
    delivery_now = now or datetime.now(UTC)
    worker_id = _required_trimmed_text(worker_id, field_name="worker_id", max_length=255)
    webhook_url_text, parsed_url = _validated_cli_webhook_url(
        webhook_url,
        allow_insecure_http=allow_insecure_http,
    )
    if isinstance(visibility_timeout_seconds, bool) or not 1 <= visibility_timeout_seconds <= 3600:
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
        raise ValueError("retry_delay_seconds must be between 0 and 86400")
    if isinstance(timeout_seconds, bool) or not 1 <= timeout_seconds <= 30:
        raise ValueError("timeout_seconds must be between 1 and 30")
    if runner is None:
        from webarchiver.application.frontier import FrontierRunner

        runner = FrontierRunner()

    claim = runner.claim_next_frontier_worker_lease_liveness_notification(
        db,
        worker_id=worker_id,
        target_key=target_key,
        visibility_timeout_seconds=visibility_timeout_seconds,
        now=delivery_now,
    )
    claim_next_result = str(claim.get("claim_next_result") if isinstance(claim, dict) else "unknown")
    actual_endpoint_hash = _stable_hash_prefix(webhook_url_text)
    if claim_next_result != "claimed":
        return {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-delivery-worker-tick-v1",
            "source": "frontier_worker_lease_liveness_notifications",
            "worker_tick_result": claim_next_result,
            "delivery_result": "idle",
            "sent": False,
            "target_key": target_key,
            "webhook_url_hash_prefix": actual_endpoint_hash,
            "webhook_url_returned": False,
            "notification_claim": _frontier_worker_lease_liveness_notification_public_claim(claim),
            "delivery_record": None,
            "execution_policy": _frontier_worker_lease_liveness_notification_delivery_worker_policy(
                notification_delivery=False
            ),
            "limitations": _frontier_worker_lease_liveness_notification_delivery_worker_limitations(),
        }

    notification = claim.get("notification") if isinstance(claim, dict) else None
    notification_id = notification.get("notification_id") if isinstance(notification, dict) else None
    claim_token = claim.get("claim_token") if isinstance(claim, dict) else None
    if not isinstance(notification_id, int) or isinstance(notification_id, bool) or not isinstance(claim_token, str):
        raise ValueError("claim response missing notification_id or claim_token")

    payload = claim.get("payload") if isinstance(claim, dict) and isinstance(claim.get("payload"), dict) else {}
    http_status: int | None = None
    error_kind: str | None = None
    try:
        with http_client_factory(timeout=timeout_seconds) as client:
            response = client.post(
                webhook_url_text,
                json=payload,
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "webarchiver-frontier-worker-lease-liveness-alert/1",
                },
            )
        status_code = getattr(response, "status_code", None)
        http_status = status_code if isinstance(status_code, int) and not isinstance(status_code, bool) else None
    except httpx.HTTPError as exc:
        error_kind = exc.__class__.__name__
    sent = http_status is not None and 200 <= http_status < 300
    current_attempt_count = (
        notification.get("attempt_count")
        if isinstance(notification, dict) and isinstance(notification.get("attempt_count"), int)
        else 0
    )
    max_attempts = (
        notification.get("max_attempts")
        if isinstance(notification, dict) and isinstance(notification.get("max_attempts"), int)
        else 3
    )
    if sent:
        delivery_result = "sent"
        record_error_kind = None
    elif current_attempt_count + 1 >= max_attempts:
        delivery_result = "failed"
        record_error_kind = error_kind or (f"http_{http_status}" if http_status is not None else "delivery_failed")
    else:
        delivery_result = "retry_scheduled"
        record_error_kind = error_kind or (f"http_{http_status}" if http_status is not None else "delivery_failed")
    delivery_record = runner.record_frontier_worker_lease_liveness_notification_delivery_result(
        db,
        notification_id=notification_id,
        delivery_result=delivery_result,
        http_status=http_status,
        error_kind=record_error_kind,
        retry_delay_seconds=retry_delay_seconds,
        worker_id=worker_id,
        claim_token=claim_token,
        now=delivery_now,
    )
    return {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-delivery-worker-tick-v1",
        "source": "frontier_worker_lease_liveness_notifications",
        "worker_tick_result": delivery_result,
        "delivery_result": delivery_result,
        "sent": sent,
        "target_key": target_key,
        "notification_id": notification_id,
        "webhook_url_hash_prefix": actual_endpoint_hash,
        "webhook_scheme": parsed_url.scheme,
        "webhook_url_returned": False,
        "payload_profile": payload.get("profile"),
        "http_status": http_status,
        "error_kind": record_error_kind,
        "notification_claim": _frontier_worker_lease_liveness_notification_public_claim(claim),
        "delivery_record": delivery_record,
        "execution_policy": _frontier_worker_lease_liveness_notification_delivery_worker_policy(
            notification_delivery=True
        ),
        "limitations": _frontier_worker_lease_liveness_notification_delivery_worker_limitations(),
    }


def run_frontier_worker_lease_liveness_notification_worker_daemon(
    *,
    worker_id: str,
    target_key: str | None = None,
    webhook_url: str | None = None,
    webhook_url_env: str | None = None,
    webhook_url_file: str | None = None,
    dry_run: bool = True,
    allow_insecure_http: bool = False,
    timeout_seconds: int = 5,
    tick_interval_seconds: float = 5.0,
    visibility_timeout_seconds: int = 300,
    retry_delay_seconds: int = 300,
    max_notifications_per_tick: int = 1,
    max_ticks: int | None = None,
    runner: object | None = None,
    delivery_fn: Callable[..., dict[str, object]] | None = None,
    http_client_factory: Callable[..., object] = httpx.Client,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id = _validate_frontier_worker_lease_liveness_notification_worker_daemon_request(
        worker_id=worker_id,
        dry_run=dry_run,
        webhook_url=webhook_url,
        webhook_url_env=webhook_url_env,
        webhook_url_file=webhook_url_file,
        allow_insecure_http=allow_insecure_http,
        timeout_seconds=timeout_seconds,
        tick_interval_seconds=tick_interval_seconds,
        visibility_timeout_seconds=visibility_timeout_seconds,
        retry_delay_seconds=retry_delay_seconds,
        max_notifications_per_tick=max_notifications_per_tick,
        max_ticks=max_ticks,
    )
    resolved_webhook_url, webhook_url_source = _resolve_cli_webhook_url(
        webhook_url=webhook_url,
        webhook_url_env=webhook_url_env,
        webhook_url_file=webhook_url_file,
        require_value=not dry_run,
        allow_insecure_http=allow_insecure_http,
    )
    if target_key is not None and not isinstance(target_key, str):
        raise ValueError("target_key must be a string when provided")
    target_key = target_key.strip() if isinstance(target_key, str) and target_key.strip() else None
    if runner is None:
        from webarchiver.application.frontier import FrontierRunner

        runner = FrontierRunner()
    session_factory = session_factory or SessionLocal
    delivery_fn = delivery_fn or deliver_next_frontier_worker_lease_liveness_notification

    started_at = datetime.now(UTC)
    tick_count = 0
    notification_worker_call_count_total = 0
    retry_scheduled_notification_count_total = 0
    idle_tick_count_total = 0
    tick_result_counts: dict[str, int] = {}
    last_tick: object | None = None
    status = "stopped"
    try:
        while max_ticks is None or tick_count < max_ticks:
            tick_count += 1
            notifications_processed_this_tick = 0
            for _item_index in range(max_notifications_per_tick):
                db = session_factory()
                try:
                    if dry_run:
                        tick = runner.frontier_worker_lease_liveness_notification_worker_tick(
                            db,
                            worker_id=worker_id,
                            target_key=target_key,
                            visibility_timeout_seconds=visibility_timeout_seconds,
                            retry_delay_seconds=retry_delay_seconds,
                            dry_run=True,
                        )
                    else:
                        tick = delivery_fn(
                            db,
                            worker_id=worker_id,
                            webhook_url=resolved_webhook_url,
                            target_key=target_key,
                            visibility_timeout_seconds=visibility_timeout_seconds,
                            retry_delay_seconds=retry_delay_seconds,
                            timeout_seconds=timeout_seconds,
                            allow_insecure_http=allow_insecure_http,
                            runner=runner,
                            http_client_factory=http_client_factory,
                        )
                    _commit_session(db)
                except Exception:
                    _rollback_session(db)
                    raise
                finally:
                    _close_session(db)
                notification_worker_call_count_total += 1
                safe_tick = _sanitize_public_payload(tick)
                last_tick = safe_tick
                tick_result = tick.get("worker_tick_result") if isinstance(tick, dict) else None
                if not isinstance(tick_result, str) or not tick_result:
                    tick_result = "unknown"
                if tick_result == "no_pending_notification":
                    if notifications_processed_this_tick == 0:
                        idle_tick_count_total += 1
                        tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
                    break
                tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
                if tick_result == "dry_run_retry_scheduled":
                    retry_scheduled_notification_count_total += 1
                elif tick_result == "retry_scheduled":
                    retry_scheduled_notification_count_total += 1
                notifications_processed_this_tick += 1
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    stopped_at = datetime.now(UTC)
    return {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-worker-daemon-run-v1",
        "status": status,
        "worker_id_hash_prefix": hashlib.sha256(worker_id.encode("utf-8")).hexdigest()[:16],
        "target_key": target_key,
        "dry_run": dry_run,
        "webhook_url_hash_prefix": _stable_hash_prefix(resolved_webhook_url) if resolved_webhook_url else None,
        "webhook_url_source": webhook_url_source,
        "webhook_url_returned": False,
        "allow_insecure_http": allow_insecure_http,
        "timeout_seconds": timeout_seconds,
        "tick_interval_seconds": tick_interval_seconds,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "retry_delay_seconds": retry_delay_seconds,
        "max_notifications_per_tick": max_notifications_per_tick,
        "tick_count": tick_count,
        "notification_worker_call_count_total": notification_worker_call_count_total,
        "retry_scheduled_notification_count_total": retry_scheduled_notification_count_total,
        "idle_tick_count_total": idle_tick_count_total,
        "tick_result_counts": dict(sorted(tick_result_counts.items())),
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "execution_policy": {
            "queue": "frontier_worker_lease_liveness_notifications",
            "queue_consumer": "frontier_worker_lease_liveness_notification_worker_tick",
            "single_process_worker_daemon": True,
            "bounded_notifications_per_tick": True,
            "dry_run_default": True,
            "explicit_send_required": True,
            "notification_delivery_performed": not dry_run,
            "records_delivery_placeholder": dry_run,
            "webhook_url_required": not dry_run,
            "webhook_url_returned": False,
            "raw_webhook_url_source_returned": False,
            "webhook_url_hash_only_returned": True,
            "claim_token_returned": False,
            "raw_worker_identity_returned": False,
            "batch_commit": True,
        },
        "limitations": [
            "single_process_frontier_worker_lease_liveness_notification_worker_daemon",
            "bounded_frontier_worker_lease_liveness_notifications_per_tick",
            "dry_run_delivery_placeholder_only" if dry_run else "explicit_send_required",
            "webhook_url_hash_only_returned",
            "webhook_url_env_or_file_supported",
            "not_secret_manager",
            "not_alertmanager_delivery",
            "not_distributed_notification_worker_fleet",
            "not_exactly_once_worker_runtime",
            "raw_webhook_urls_not_returned",
            "raw_worker_identity_not_returned",
        ],
    }


def frontier_ready_queue_lag_notification_webhook_readiness_profile(
    *,
    webhook_url: str | None = None,
    webhook_url_env: str | None = None,
    webhook_url_file: str | None = None,
    allow_insecure_http: bool = False,
    timeout_seconds: int = 5,
    require_webhook_url: bool = True,
) -> dict[str, object]:
    return _notification_webhook_readiness_profile(
        profile="nats-jetstream-inspired-frontier-ready-queue-lag-notification-webhook-readiness-profile-v1",
        command="frontier-ready-queue-lag-notification-worker-daemon --send",
        limitation="frontier_ready_queue_lag_notification_webhook_readiness_profile",
        webhook_url=webhook_url,
        webhook_url_env=webhook_url_env,
        webhook_url_file=webhook_url_file,
        allow_insecure_http=allow_insecure_http,
        timeout_seconds=timeout_seconds,
        require_webhook_url=require_webhook_url,
    )


def generated_site_crawler_payload_quality_alert_notification_webhook_readiness_profile(
    *,
    webhook_url: str | None = None,
    webhook_url_env: str | None = None,
    webhook_url_file: str | None = None,
    allow_insecure_http: bool = False,
    timeout_seconds: int = 5,
    require_webhook_url: bool = True,
) -> dict[str, object]:
    return _notification_webhook_readiness_profile(
        profile="generated-site-crawler-payload-quality-alert-notification-webhook-readiness-profile-v1",
        command="generated-site-crawler-payload-quality-alert-notification-worker-daemon --send",
        limitation="generated_site_crawler_payload_quality_alert_notification_webhook_readiness_profile",
        webhook_url=webhook_url,
        webhook_url_env=webhook_url_env,
        webhook_url_file=webhook_url_file,
        allow_insecure_http=allow_insecure_http,
        timeout_seconds=timeout_seconds,
        require_webhook_url=require_webhook_url,
    )


def search_index_work_item_alert_notification_webhook_readiness_profile(
    *,
    webhook_url: str | None = None,
    webhook_url_env: str | None = None,
    webhook_url_file: str | None = None,
    allow_insecure_http: bool = False,
    timeout_seconds: int = 5,
    require_webhook_url: bool = True,
) -> dict[str, object]:
    return _notification_webhook_readiness_profile(
        profile="search-index-work-item-alert-notification-webhook-readiness-profile-v1",
        command="search-index-work-item-alert-notification-delivery-daemon --send",
        supported_sender_commands=[
            "search-index-work-item-alert-webhook-notify --send",
            "search-index-work-item-alert-notification-enqueue",
            "search-index-work-item-alert-notification-deliver-next --send",
            "search-index-work-item-alert-notification-delivery-daemon --send",
        ],
        limitation="search_index_work_item_alert_notification_webhook_readiness_profile",
        webhook_url=webhook_url,
        webhook_url_env=webhook_url_env,
        webhook_url_file=webhook_url_file,
        allow_insecure_http=allow_insecure_http,
        timeout_seconds=timeout_seconds,
        require_webhook_url=require_webhook_url,
    )


def frontier_worker_lease_liveness_notification_webhook_readiness_profile(
    *,
    webhook_url: str | None = None,
    webhook_url_env: str | None = None,
    webhook_url_file: str | None = None,
    allow_insecure_http: bool = False,
    timeout_seconds: int = 5,
    require_webhook_url: bool = True,
) -> dict[str, object]:
    return _notification_webhook_readiness_profile(
        profile="kubernetes-inspired-frontier-worker-lease-liveness-notification-webhook-readiness-profile-v1",
        command="frontier-worker-lease-liveness-notification-worker-daemon --send",
        limitation="frontier_worker_lease_liveness_notification_webhook_readiness_profile",
        webhook_url=webhook_url,
        webhook_url_env=webhook_url_env,
        webhook_url_file=webhook_url_file,
        allow_insecure_http=allow_insecure_http,
        timeout_seconds=timeout_seconds,
        require_webhook_url=require_webhook_url,
    )


def _notification_webhook_readiness_profile(
    *,
    profile: str,
    command: str,
    limitation: str,
    supported_sender_commands: list[str] | None = None,
    webhook_url: str | None,
    webhook_url_env: str | None,
    webhook_url_file: str | None,
    allow_insecure_http: bool,
    timeout_seconds: int,
    require_webhook_url: bool,
) -> dict[str, object]:
    blockers: list[str] = []
    warnings: list[str] = []
    resolved_webhook_url: str | None = None
    webhook_url_source: str | None = None
    webhook_scheme: str | None = None

    if not isinstance(allow_insecure_http, bool):
        blockers.append("allow_insecure_http_must_be_boolean")
    if isinstance(timeout_seconds, bool) or not 1 <= timeout_seconds <= 30:
        blockers.append("timeout_seconds_out_of_range")

    sources = [
        source
        for source, value in (
            ("argument", webhook_url),
            ("environment", webhook_url_env),
            ("file", webhook_url_file),
        )
        if isinstance(value, str) and value.strip()
    ]
    if len(sources) > 1:
        blockers.append("multiple_webhook_url_sources")
    elif not sources:
        if require_webhook_url:
            blockers.append("webhook_url_source_missing")
    else:
        webhook_url_source = sources[0]
        value: str | None = None
        if webhook_url_source == "argument":
            value = webhook_url.strip() if isinstance(webhook_url, str) else None
        elif webhook_url_source == "environment":
            try:
                env_name = _required_trimmed_text(webhook_url_env, field_name="webhook_url_env", max_length=255)
            except ValueError:
                blockers.append("webhook_url_env_invalid")
            else:
                env_value = os.environ.get(env_name)
                if isinstance(env_value, str) and env_value.strip():
                    value = env_value.strip()
                else:
                    blockers.append("webhook_url_env_unset_or_empty")
        else:
            try:
                file_path = _required_trimmed_text(webhook_url_file, field_name="webhook_url_file", max_length=2048)
            except ValueError:
                blockers.append("webhook_url_file_invalid")
            else:
                try:
                    value = Path(file_path).read_text(encoding="utf-8").strip()
                except (OSError, UnicodeError):
                    blockers.append("webhook_url_file_unreadable")
                if value == "":
                    blockers.append("webhook_url_file_empty")
        if value:
            try:
                resolved_webhook_url, parsed_url = _validated_cli_webhook_url(
                    value,
                    allow_insecure_http=allow_insecure_http,
                )
                webhook_scheme = parsed_url.scheme
            except ValueError as exc:
                message = str(exc)
                if "use https" in message:
                    blockers.append("webhook_url_insecure_http_blocked")
                elif "absolute https URL" in message:
                    blockers.append("webhook_url_not_absolute_http_url")
                else:
                    blockers.append("webhook_url_invalid")

    if allow_insecure_http:
        warnings.append("insecure_http_allowed_for_local_testing")
    readiness_status = "ready" if not blockers else "blocked"
    return {
        "profile": profile,
        "readiness_status": readiness_status,
        "webhook_url_source": webhook_url_source,
        "webhook_url_hash_prefix": _stable_hash_prefix(resolved_webhook_url) if resolved_webhook_url else None,
        "webhook_scheme": webhook_scheme,
        "webhook_url_returned": False,
        "raw_webhook_url_source_returned": False,
        "allow_insecure_http": allow_insecure_http,
        "timeout_seconds": timeout_seconds,
        "blockers": blockers,
        "warnings": warnings,
        "execution_policy": {
            "local_configuration_only": True,
            "notification_delivery_performed": False,
            "database_session_opened": False,
            "notification_claim_performed": False,
            "claim_token_returned": False,
            "webhook_url_required": require_webhook_url,
            "webhook_url_returned": False,
            "raw_webhook_url_source_returned": False,
            "webhook_url_hash_only_returned": True,
        },
        "required_sender_contract": {
            "command": command,
            "supported_sender_commands": supported_sender_commands or [command],
            "supported_webhook_url_sources": ["argument", "environment", "file"],
            "default_scheme": "https",
            "timeout_seconds_min": 1,
            "timeout_seconds_max": 30,
        },
        "limitations": [
            limitation,
            "local_configuration_only",
            "does_not_send_webhook",
            "does_not_claim_notification",
            "does_not_open_database_session",
            "webhook_url_hash_only_returned",
            "not_secret_manager",
            "not_token_rotation",
            "not_alertmanager_delivery",
            "not_distributed_notification_worker_fleet",
            "raw_webhook_urls_not_returned",
            "raw_webhook_url_sources_not_returned",
        ],
    }


def run_generated_site_crawler_schedule_worker_daemon(
    *,
    worker_id: str,
    tick_interval_seconds: float = 1.0,
    visibility_timeout_seconds: int = 300,
    max_ticks: int | None = None,
    complete_blocked_plan: bool = False,
    launch_ready_plan_crawl_job: bool = False,
    enqueue_ready_plan_seeds: bool = False,
    advance_terminal_cursor: bool = False,
    service: object | None = None,
    completion_service: object | None = None,
    frontier_runner: object | None = None,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id = _validate_generated_site_schedule_worker_daemon_request(
        worker_id=worker_id,
        tick_interval_seconds=tick_interval_seconds,
        visibility_timeout_seconds=visibility_timeout_seconds,
        max_ticks=max_ticks,
    )
    if service is None:
        from webarchiver.application.generated_site_crawlers import GeneratedSiteCrawlerService

        service = GeneratedSiteCrawlerService()
    if completion_service is None:
        from webarchiver.application.generated_runs import GeneratedScriptRunService

        completion_service = GeneratedScriptRunService()
    if not isinstance(complete_blocked_plan, bool):
        raise ValueError("complete_blocked_plan must be a boolean")
    if not isinstance(launch_ready_plan_crawl_job, bool):
        raise ValueError("launch_ready_plan_crawl_job must be a boolean")
    if not isinstance(enqueue_ready_plan_seeds, bool):
        raise ValueError("enqueue_ready_plan_seeds must be a boolean")
    if enqueue_ready_plan_seeds and not launch_ready_plan_crawl_job:
        raise ValueError("enqueue_ready_plan_seeds requires launch_ready_plan_crawl_job")
    if not isinstance(advance_terminal_cursor, bool):
        raise ValueError("advance_terminal_cursor must be a boolean")
    if frontier_runner is None and launch_ready_plan_crawl_job:
        from webarchiver.application.frontier import FrontierRunner

        frontier_runner = FrontierRunner()
    session_factory = session_factory or SessionLocal

    started_at = datetime.now(UTC)
    tick_count = 0
    tick_result_counts: dict[str, int] = {}
    plan_status_counts: dict[str, int] = {}
    blocked_plan_completion_count_total = 0
    ready_plan_crawl_job_count_total = 0
    ready_plan_seed_enqueue_count_total = 0
    schedule_cursor_advancement_count_total = 0
    completion_result_counts: dict[str, int] = {}
    seed_enqueue_result_counts: dict[str, int] = {}
    schedule_cursor_advancement_status_counts: dict[str, int] = {}
    last_tick: object | None = None
    status = "stopped"
    try:
        while max_ticks is None or tick_count < max_ticks:
            db = session_factory()
            try:
                tick = service.schedule_worker_tick(
                    db,
                    worker_id=worker_id,
                    visibility_timeout_seconds=visibility_timeout_seconds,
                )
                completion: object | None = None
                completion_request_id: int | None = None
                completion_result: str | None = None
                schedule_cursor_advancement: object | None = None
                ready_plan_launch: object | None = None
                ready_plan_seed_enqueue: object | None = None
                if complete_blocked_plan and isinstance(tick, dict) and tick.get("plan_status") == "blocked":
                    request = tick.get("request")
                    request_id = request.get("id") if isinstance(request, dict) else None
                    claim_token = tick.get("claim_token")
                    blockers = tick.get("blockers")
                    if isinstance(request_id, int) and not isinstance(request_id, bool) and isinstance(claim_token, str):
                        completion = completion_service.complete_generated_crawler_automation_request(
                            db,
                            request_id=request_id,
                            worker_id=worker_id,
                            claim_token=claim_token,
                            completion_status="failed",
                            completion_summary={
                                "profile": "generated-site-crawler-schedule-blocked-plan-completion-summary-v1",
                                "completion_reason": "blocked_execution_plan",
                                "blockers": blockers if isinstance(blockers, list) else [],
                                "launch_crawler": False,
                                "writes_payload": False,
                                "advances_cursor": False,
                            },
                        )
                        completion_result = str(
                            completion.get("completion_result")
                            if isinstance(completion, dict)
                            else "unknown"
                        )
                        completion_request_id = request_id
                        completion_result_counts[completion_result] = (
                            completion_result_counts.get(completion_result, 0) + 1
                        )
                        if completion_result == "failed":
                            blocked_plan_completion_count_total += 1
                elif (
                    launch_ready_plan_crawl_job
                    and frontier_runner is not None
                    and isinstance(tick, dict)
                    and tick.get("plan_status") == "ready"
                ):
                    request = tick.get("request")
                    execution_plan = tick.get("execution_plan")
                    request_id = request.get("id") if isinstance(request, dict) else None
                    claim_token = tick.get("claim_token")
                    site_crawler_id = (
                        execution_plan.get("site_crawler_id")
                        if isinstance(execution_plan, dict)
                        else None
                    )
                    if (
                        isinstance(request_id, int)
                        and not isinstance(request_id, bool)
                        and isinstance(site_crawler_id, int)
                        and not isinstance(site_crawler_id, bool)
                        and isinstance(claim_token, str)
                    ):
                        from webarchiver.db.models import GeneratedSiteCrawler

                        crawler = (
                            db.query(GeneratedSiteCrawler)
                            .filter(GeneratedSiteCrawler.id == site_crawler_id)
                            .one_or_none()
                        )
                        seed_urls = getattr(crawler, "seed_urls_json", None) if crawler is not None else None
                        seed_url_count = len(seed_urls) if isinstance(seed_urls, list) else 0
                        topic_objective = (
                            execution_plan.get("topic_objective")
                            if isinstance(execution_plan, dict)
                            and isinstance(execution_plan.get("topic_objective"), dict)
                            else {}
                        )
                        schedule = (
                            execution_plan.get("schedule")
                            if isinstance(execution_plan, dict)
                            and isinstance(execution_plan.get("schedule"), dict)
                            else {}
                        )
                        crawl_job = frontier_runner.create_crawl_job(
                            db,
                            name=f"generated-site-crawler-{site_crawler_id}-request-{request_id}",
                            topic=str(topic_objective.get("topic") or topic_objective.get("topic_name") or "")
                            or None,
                            objective=str(
                                topic_objective.get("objective")
                                or topic_objective.get("description")
                                or "generated_site_crawler_schedule"
                            ),
                            seed_urls=[str(url) for url in seed_urls] if isinstance(seed_urls, list) else [],
                            policy_snapshot={
                                "profile": "generated-site-crawler-frontier-crawl-job-policy-snapshot-v1",
                                "source": "generated_site_crawler_schedule_worker_daemon",
                                "site_crawler_id": site_crawler_id,
                                "schedule_request_id": request_id,
                                "schedule": schedule,
                                "raw_seed_urls_returned": False,
                            },
                        )
                        crawl_job_id = getattr(crawl_job, "id", None)
                        ready_plan_launch = {
                            "profile": "generated-site-crawler-schedule-ready-plan-crawl-job-launch-v1",
                            "launch_result": "crawl_job_created",
                            "site_crawler_id": site_crawler_id,
                            "schedule_request_id": request_id,
                            "crawl_job_id": crawl_job_id,
                            "crawl_job_name_hash_prefix": _stable_hash_prefix(str(getattr(crawl_job, "name", ""))),
                            "seed_url_count": seed_url_count,
                            "raw_seed_urls_returned": False,
                            "frontier_job_created": True,
                            "crawler_executed": False,
                            "payload_written": False,
                        }
                        if enqueue_ready_plan_seeds and crawl_job_id is not None:
                            ready_plan_seed_enqueue = frontier_runner.enqueue_crawl_job_seed_urls(
                                db,
                                crawl_job_id=crawl_job_id,
                                seed_urls=[str(url) for url in seed_urls] if isinstance(seed_urls, list) else [],
                            )
                            enqueue_result = str(
                                ready_plan_seed_enqueue.get("profile")
                                if isinstance(ready_plan_seed_enqueue, dict)
                                else "unknown"
                            )
                            seed_enqueue_result_counts[enqueue_result] = (
                                seed_enqueue_result_counts.get(enqueue_result, 0) + 1
                            )
                            enqueued_count = (
                                ready_plan_seed_enqueue.get("enqueued_seed_url_count")
                                if isinstance(ready_plan_seed_enqueue, dict)
                                else None
                            )
                            if isinstance(enqueued_count, int) and not isinstance(enqueued_count, bool):
                                ready_plan_seed_enqueue_count_total += enqueued_count
                        completion = completion_service.complete_generated_crawler_automation_request(
                            db,
                            request_id=request_id,
                            worker_id=worker_id,
                            claim_token=claim_token,
                            completion_status="completed",
                            completion_summary={
                                "profile": "generated-site-crawler-schedule-ready-plan-completion-summary-v1",
                                "completion_reason": "frontier_crawl_job_created",
                                "site_crawler_id": site_crawler_id,
                                "crawl_job_id": crawl_job_id,
                                "seed_url_count": seed_url_count,
                                "launch_crawler": False,
                                "frontier_job_created": True,
                                "frontier_seed_urls_enqueued": enqueue_ready_plan_seeds,
                                "writes_payload": False,
                                "advances_cursor": False,
                                "raw_seed_urls_returned": False,
                            },
                        )
                        completion_result = str(
                            completion.get("completion_result")
                            if isinstance(completion, dict)
                            else "unknown"
                        )
                        completion_request_id = request_id
                        completion_result_counts[completion_result] = (
                            completion_result_counts.get(completion_result, 0) + 1
                        )
                        if completion_result == "completed":
                            ready_plan_crawl_job_count_total += 1
                if (
                    advance_terminal_cursor
                    and completion_request_id is not None
                    and completion_result in {"completed", "failed"}
                ):
                    schedule_cursor_advancement = service.advance_schedule_cursor_from_request(
                        db,
                        request_id=completion_request_id,
                    )
                    advancement_status = str(
                        schedule_cursor_advancement.get("advancement_status")
                        if isinstance(schedule_cursor_advancement, dict)
                        else "unknown"
                    )
                    schedule_cursor_advancement_status_counts[advancement_status] = (
                        schedule_cursor_advancement_status_counts.get(advancement_status, 0) + 1
                    )
                    if advancement_status == "advanced":
                        schedule_cursor_advancement_count_total += 1
                if completion is not None and ready_plan_launch is None:
                    tick = {**tick, "blocked_plan_completion": completion}
                if ready_plan_launch is not None:
                    tick = {**tick, "ready_plan_crawl_job_launch": ready_plan_launch}
                if ready_plan_seed_enqueue is not None:
                    tick = {**tick, "ready_plan_seed_enqueue": ready_plan_seed_enqueue}
                if completion is not None and ready_plan_launch is not None:
                    tick = {**tick, "ready_plan_completion": completion}
                if schedule_cursor_advancement is not None:
                    tick = {**tick, "schedule_cursor_advancement": schedule_cursor_advancement}
            finally:
                _close_session(db)
            safe_tick = _sanitize_public_payload(tick)
            last_tick = safe_tick
            tick_count += 1
            tick_result = str(tick.get("tick_result") if isinstance(tick, dict) else "unknown")
            plan_status = str(tick.get("plan_status") if isinstance(tick, dict) else "unknown")
            tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
            plan_status_counts[plan_status] = plan_status_counts.get(plan_status, 0) + 1
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    stopped_at = datetime.now(UTC)
    return {
        "profile": "generated-site-crawler-schedule-worker-daemon-run-v1",
        "status": status,
        "worker_id": worker_id,
        "tick_interval_seconds": tick_interval_seconds,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "tick_count": tick_count,
        "tick_result_counts": tick_result_counts,
        "plan_status_counts": plan_status_counts,
        "blocked_plan_completion_count_total": blocked_plan_completion_count_total,
        "ready_plan_crawl_job_count_total": ready_plan_crawl_job_count_total,
        "ready_plan_seed_enqueue_count_total": ready_plan_seed_enqueue_count_total,
        "schedule_cursor_advancement_count_total": schedule_cursor_advancement_count_total,
        "completion_result_counts": completion_result_counts,
        "seed_enqueue_result_counts": seed_enqueue_result_counts,
        "schedule_cursor_advancement_status_counts": schedule_cursor_advancement_status_counts,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "execution_policy": {
            "claim_request": True,
            "launch_crawler": False,
            "writes_payload": False,
            "completes_request": complete_blocked_plan or launch_ready_plan_crawl_job,
            "complete_blocked_plan_only": complete_blocked_plan,
            "launch_ready_plan_crawl_job": launch_ready_plan_crawl_job,
            "enqueue_ready_plan_seeds": enqueue_ready_plan_seeds,
            "ready_plan_completion_after_frontier_job_created": launch_ready_plan_crawl_job,
            "advance_terminal_cursor": advance_terminal_cursor,
            "advances_cursor": advance_terminal_cursor,
        },
        "limitations": [
            "single_process_generated_site_crawler_schedule_worker_daemon",
            "claim_and_plan_only"
            if not complete_blocked_plan and not launch_ready_plan_crawl_job
            else "claim_plan_and_limited_completion_only",
            "not_generated_automation_worker_cluster",
            "not_crawler_execution",
            "not_payload_writer",
            "not_completion_protocol"
            if not complete_blocked_plan and not launch_ready_plan_crawl_job
            else "limited_completion_protocol",
            *(
                ["blocked_plan_completion_only"]
                if complete_blocked_plan
                else []
            ),
            *(
                ["frontier_crawl_job_launch_only", "not_frontier_worker_execution"]
                if launch_ready_plan_crawl_job
                else []
            ),
            *(
                ["frontier_seed_url_enqueue_only", "ready_queue_materialization_only"]
                if enqueue_ready_plan_seeds
                else []
            ),
            "cursor_advancement_gate_only"
            if advance_terminal_cursor
            else "not_cursor_advancement",
            "not_exactly_once_worker_runtime",
        ],
    }


def run_generated_site_crawler_selector_drift_repair_planner_daemon(
    *,
    worker_id: str,
    tick_interval_seconds: float = 5.0,
    visibility_timeout_seconds: int = 300,
    max_ticks: int | None = None,
    claim_service: object | None = None,
    repair_service: object | None = None,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id = _validate_generated_site_selector_drift_repair_planner_daemon_request(
        worker_id=worker_id,
        tick_interval_seconds=tick_interval_seconds,
        visibility_timeout_seconds=visibility_timeout_seconds,
        max_ticks=max_ticks,
    )
    if claim_service is None:
        from webarchiver.application.generated_runs import GeneratedScriptRunService

        claim_service = GeneratedScriptRunService()
    if repair_service is None:
        from webarchiver.application.generated_site_crawlers import GeneratedSiteCrawlerService

        repair_service = GeneratedSiteCrawlerService()
    session_factory = session_factory or SessionLocal

    started_at = datetime.now(UTC)
    tick_count = 0
    claim_result_counts: dict[str, int] = {}
    process_result_counts: dict[str, int] = {}
    claimed_count_total = 0
    completed_plan_count_total = 0
    claim_response_error_count_total = 0
    last_tick: object | None = None
    status = "stopped"
    try:
        while max_ticks is None or tick_count < max_ticks:
            db = session_factory()
            try:
                claim = claim_service.claim_next_generated_crawler_automation_request(
                    db,
                    worker_id=worker_id,
                    automation_kind="repair",
                    automation_status="selector_drift_repair_candidate",
                    visibility_timeout_seconds=visibility_timeout_seconds,
                )
                process: object | None = None
                process_result: str | None = None
                claim_result = str(claim.get("claim_next_result") if isinstance(claim, dict) else "unknown")
                if claim_result == "claimed":
                    request_id = claim.get("request_id") if isinstance(claim, dict) else None
                    claim_token = claim.get("claim_token") if isinstance(claim, dict) else None
                    if isinstance(request_id, int) and not isinstance(request_id, bool) and isinstance(claim_token, str):
                        process = repair_service.process_claimed_selector_drift_repair_request(
                            db,
                            request_id=request_id,
                            worker_id=worker_id,
                            claim_token=claim_token,
                        )
                        process_result = str(
                            process.get("process_result") if isinstance(process, dict) else "unknown"
                        )
                    else:
                        claim_response_error_count_total += 1
                        process_result = "claim_response_missing_request_or_token"
                        process = {
                            "profile": "generated-site-crawler-selector-drift-repair-planner-daemon-process-skip-v1",
                            "process_result": process_result,
                        }
                tick = {
                    "profile": "generated-site-crawler-selector-drift-repair-planner-daemon-tick-v1",
                    "claim_next_result": claim_result,
                    "process_result": process_result,
                    "claim": claim,
                    "process": process,
                }
            finally:
                _close_session(db)
            safe_tick = _sanitize_public_payload(tick)
            last_tick = safe_tick
            tick_count += 1
            claim_result_counts[claim_result] = claim_result_counts.get(claim_result, 0) + 1
            if claim_result == "claimed":
                claimed_count_total += 1
            if process_result is not None:
                process_result_counts[process_result] = process_result_counts.get(process_result, 0) + 1
            if process_result == "completed_plan_only":
                completed_plan_count_total += 1
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    stopped_at = datetime.now(UTC)
    return {
        "profile": "generated-site-crawler-selector-drift-repair-planner-daemon-run-v1",
        "status": status,
        "worker_id": worker_id,
        "tick_interval_seconds": tick_interval_seconds,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "tick_count": tick_count,
        "claim_result_counts": dict(sorted(claim_result_counts.items())),
        "process_result_counts": dict(sorted(process_result_counts.items())),
        "claimed_count_total": claimed_count_total,
        "completed_plan_count_total": completed_plan_count_total,
        "claim_response_error_count_total": claim_response_error_count_total,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "execution_policy": {
            "claim_request": True,
            "automation_kind_filter": "repair",
            "automation_status_filter": "selector_drift_repair_candidate",
            "plan_only": True,
            "llm_called": False,
            "selector_trial_started": False,
            "updates_selectors": False,
            "auto_promotes_script": False,
            "launch_crawler": False,
            "writes_payload": False,
        },
        "limitations": [
            "single_process_generated_site_crawler_selector_drift_repair_planner_daemon",
            "selector_drift_repair_requests_only",
            "plan_only",
            "not_llm_call",
            "not_selector_trial",
            "not_selector_update",
            "not_auto_script_promotion",
            "not_rollback_controller",
            "not_exactly_once_worker_runtime",
            "claim_token_not_returned",
        ],
    }


def run_generated_prompt_model_offline_replay_worker_daemon(
    *,
    worker_id: str,
    tick_interval_seconds: float = 5.0,
    visibility_timeout_seconds: int = 300,
    min_pass_rate: float = 0.8,
    complete: bool = True,
    max_ticks: int | None = None,
    service: object | None = None,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id = _validate_generated_prompt_model_offline_replay_worker_daemon_request(
        worker_id=worker_id,
        tick_interval_seconds=tick_interval_seconds,
        visibility_timeout_seconds=visibility_timeout_seconds,
        min_pass_rate=min_pass_rate,
        complete=complete,
        max_ticks=max_ticks,
    )
    if service is None:
        from webarchiver.application.generated_runs import GeneratedScriptRunService

        service = GeneratedScriptRunService()
    session_factory = session_factory or SessionLocal

    started_at = datetime.now(UTC)
    tick_count = 0
    tick_result_counts: dict[str, int] = {}
    claimed_work_item_count_total = 0
    processed_work_item_count_total = 0
    result_ledger_write_count_total = 0
    completed_work_item_count_total = 0
    idle_tick_count_total = 0
    last_tick: object | None = None
    status = "stopped"
    try:
        while max_ticks is None or tick_count < max_ticks:
            db = session_factory()
            try:
                tick = service.prompt_model_offline_replay_worker_tick(
                    db,
                    worker_id=worker_id,
                    visibility_timeout_seconds=visibility_timeout_seconds,
                    complete=complete,
                    min_pass_rate=min_pass_rate,
                )
            finally:
                _close_session(db)
            safe_tick = _sanitize_public_payload(tick)
            last_tick = safe_tick
            tick_count += 1
            tick_result = str(tick.get("worker_tick_result") if isinstance(tick, dict) else "unknown")
            tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
            if tick_result == "no_pending_work_item":
                idle_tick_count_total += 1
            claim = tick.get("claim_result") if isinstance(tick, dict) else None
            if isinstance(claim, dict) and claim.get("claim_next_result") == "claimed":
                claimed_work_item_count_total += 1
            process = tick.get("process_result") if isinstance(tick, dict) else None
            if isinstance(process, dict):
                processed_work_item_count_total += 1
                execution_policy = process.get("execution_policy")
                if isinstance(execution_policy, dict) and execution_policy.get("result_ledger_write") is True:
                    result_ledger_write_count_total += 1
                completion = process.get("completion_record")
                if isinstance(completion, dict) and completion.get("completion_result") in {"completed", "failed"}:
                    completed_work_item_count_total += 1
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    stopped_at = datetime.now(UTC)
    return {
        "profile": "generated-prompt-model-offline-replay-worker-daemon-run-v1",
        "status": status,
        "worker_id_hash_prefix": hashlib.sha256(worker_id.encode("utf-8")).hexdigest()[:16],
        "tick_interval_seconds": tick_interval_seconds,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "min_pass_rate": min_pass_rate,
        "complete": complete,
        "tick_count": tick_count,
        "claimed_work_item_count_total": claimed_work_item_count_total,
        "processed_work_item_count_total": processed_work_item_count_total,
        "result_ledger_write_count_total": result_ledger_write_count_total,
        "completed_work_item_count_total": completed_work_item_count_total,
        "idle_tick_count_total": idle_tick_count_total,
        "tick_result_counts": dict(sorted(tick_result_counts.items())),
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "execution_policy": {
            "queue": "generated_prompt_model_offline_replay_work_items",
            "worker_tick": "prompt_model_offline_replay_worker_tick",
            "single_process_daemon": True,
            "single_synchronous_tick": True,
            "claim_token_returned": False,
            "raw_claim_token_returned": False,
            "offline_replay_executed_by_endpoint": False,
            "generated_script_executed": False,
            "payload_bytes_read_by_endpoint": False,
            "prompt_config_changed": False,
            "model_registry_write": False,
        },
        "limitations": [
            "single_process_generated_prompt_model_offline_replay_worker_daemon",
            "compact_metadata_replay_processor",
            "claim_token_not_returned",
            "not_background_heartbeat_loop",
            "not_distributed_worker_fleet",
            "not_true_holdout_replay_executor",
            "not_generated_script_execution",
            "not_payload_reader",
            "not_prompt_config_writer",
            "not_model_registry",
            "not_auto_rollback",
            "not_training_job",
        ],
    }


def run_generated_learning_snapshot_export_worker_daemon(
    *,
    worker_id: str,
    tick_interval_seconds: float = 5.0,
    visibility_timeout_seconds: int = 300,
    complete: bool = True,
    max_ticks: int | None = None,
    service: object | None = None,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id = _validate_generated_learning_snapshot_export_worker_daemon_request(
        worker_id=worker_id,
        tick_interval_seconds=tick_interval_seconds,
        visibility_timeout_seconds=visibility_timeout_seconds,
        complete=complete,
        max_ticks=max_ticks,
    )
    if service is None:
        from webarchiver.application.generated_runs import GeneratedScriptRunService

        service = GeneratedScriptRunService()
    session_factory = session_factory or SessionLocal

    started_at = datetime.now(UTC)
    tick_count = 0
    tick_result_counts: dict[str, int] = {}
    claimed_work_item_count_total = 0
    processed_work_item_count_total = 0
    result_ledger_write_count_total = 0
    completed_work_item_count_total = 0
    idle_tick_count_total = 0
    last_tick: object | None = None
    status = "stopped"
    try:
        while max_ticks is None or tick_count < max_ticks:
            db = session_factory()
            try:
                tick = service.learning_snapshot_export_worker_tick(
                    db,
                    worker_id=worker_id,
                    visibility_timeout_seconds=visibility_timeout_seconds,
                    complete=complete,
                )
            finally:
                _close_session(db)
            safe_tick = _sanitize_public_payload(tick)
            last_tick = safe_tick
            tick_count += 1
            tick_result = str(tick.get("worker_tick_result") if isinstance(tick, dict) else "unknown")
            tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
            if tick_result == "no_pending_work_item":
                idle_tick_count_total += 1
            claim = tick.get("claim_result") if isinstance(tick, dict) else None
            if isinstance(claim, dict) and claim.get("claim_next_result") == "claimed":
                claimed_work_item_count_total += 1
            process = tick.get("process_result") if isinstance(tick, dict) else None
            if isinstance(process, dict):
                processed_work_item_count_total += 1
                result_record = process.get("result_record")
                if isinstance(result_record, dict) and result_record.get("record_result") == "recorded":
                    result_ledger_write_count_total += 1
                completion = process.get("completion_record")
                if isinstance(completion, dict) and completion.get("completion_result") in {"completed", "failed"}:
                    completed_work_item_count_total += 1
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    stopped_at = datetime.now(UTC)
    return {
        "profile": "generated-learning-snapshot-export-worker-daemon-run-v1",
        "status": status,
        "worker_id_hash_prefix": hashlib.sha256(worker_id.encode("utf-8")).hexdigest()[:16],
        "tick_interval_seconds": tick_interval_seconds,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "complete": complete,
        "tick_count": tick_count,
        "claimed_work_item_count_total": claimed_work_item_count_total,
        "processed_work_item_count_total": processed_work_item_count_total,
        "result_ledger_write_count_total": result_ledger_write_count_total,
        "completed_work_item_count_total": completed_work_item_count_total,
        "idle_tick_count_total": idle_tick_count_total,
        "tick_result_counts": dict(sorted(tick_result_counts.items())),
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "execution_policy": {
            "queue": "generated_learning_snapshot_export_work_items",
            "worker_tick": "learning_snapshot_export_worker_tick",
            "single_process_daemon": True,
            "single_synchronous_tick": True,
            "claim_token_returned": False,
            "raw_claim_token_returned": False,
            "snapshot_writer_executed_by_endpoint": False,
            "raw_sample_bytes_read_by_endpoint": False,
            "delta_table_written": False,
            "lineage_server_write": False,
            "training_job_started": False,
        },
        "limitations": [
            "single_process_generated_learning_snapshot_export_worker_daemon",
            "compact_metadata_export_processor",
            "claim_token_not_returned",
            "not_background_heartbeat_loop",
            "not_distributed_worker_fleet",
            "not_snapshot_writer",
            "not_delta_table",
            "not_lineage_server",
            "not_raw_sample_warehouse",
            "not_training_job",
        ],
    }


def deliver_next_generated_site_crawler_payload_quality_alert_notification(
    db: object,
    *,
    worker_id: str,
    webhook_url: str | None,
    target_key: str | None = None,
    visibility_timeout_seconds: int = 300,
    retry_delay_seconds: int = 300,
    timeout_seconds: int = 5,
    allow_insecure_http: bool = False,
    service: object | None = None,
    http_client_factory: Callable[..., object] = httpx.Client,
    now: datetime | None = None,
) -> dict[str, object]:
    delivery_now = now or datetime.now(UTC)
    worker_id = _required_trimmed_text(worker_id, field_name="worker_id", max_length=255)
    webhook_url_text, parsed_url = _validated_cli_webhook_url(
        webhook_url,
        allow_insecure_http=allow_insecure_http,
    )
    if isinstance(visibility_timeout_seconds, bool) or not 1 <= visibility_timeout_seconds <= 3600:
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
        raise ValueError("retry_delay_seconds must be between 0 and 86400")
    if isinstance(timeout_seconds, bool) or not 1 <= timeout_seconds <= 30:
        raise ValueError("timeout_seconds must be between 1 and 30")
    if service is None:
        from webarchiver.application.generated_site_crawlers import GeneratedSiteCrawlerService

        service = GeneratedSiteCrawlerService()

    claim = service.claim_next_payload_quality_alert_notification(
        db,
        worker_id=worker_id,
        target_key=target_key,
        visibility_timeout_seconds=visibility_timeout_seconds,
        now=delivery_now,
    )
    claim_next_result = str(claim.get("claim_next_result") if isinstance(claim, dict) else "unknown")
    if claim_next_result != "claimed":
        return {
            "profile": "generated-site-crawler-payload-quality-alert-notification-delivery-worker-tick-v1",
            "source": "generated_site_crawler_payload_quality_alert_notifications",
            "worker_tick_result": claim_next_result,
            "delivery_result": "idle",
            "sent": False,
            "target_key": target_key,
            "webhook_url_hash_prefix": _stable_hash_prefix(webhook_url_text),
            "webhook_url_returned": False,
            "notification_claim": _payload_quality_public_claim(claim),
            "delivery_record": None,
            "execution_policy": _payload_quality_notification_delivery_worker_policy(notification_delivery=False),
            "limitations": _payload_quality_notification_delivery_worker_limitations(),
        }

    notification = claim.get("notification") if isinstance(claim, dict) else None
    notification_id = notification.get("notification_id") if isinstance(notification, dict) else None
    claim_token = claim.get("claim_token") if isinstance(claim, dict) else None
    if not isinstance(notification_id, int) or isinstance(notification_id, bool) or not isinstance(claim_token, str):
        raise ValueError("claim response missing notification_id or claim_token")
    expected_endpoint_hash = (
        notification.get("target_endpoint_hash_prefix")
        if isinstance(notification, dict) and isinstance(notification.get("target_endpoint_hash_prefix"), str)
        else None
    )
    actual_endpoint_hash = _stable_hash_prefix(webhook_url_text)
    if expected_endpoint_hash and expected_endpoint_hash != actual_endpoint_hash:
        delivery_record = service.record_payload_quality_alert_notification_delivery_result(
            db,
            notification_id=notification_id,
            delivery_result="retry_scheduled",
            error_kind="target_endpoint_hash_mismatch",
            retry_delay_seconds=retry_delay_seconds,
            worker_id=worker_id,
            claim_token=claim_token,
            now=delivery_now,
        )
        return {
            "profile": "generated-site-crawler-payload-quality-alert-notification-delivery-worker-tick-v1",
            "source": "generated_site_crawler_payload_quality_alert_notifications",
            "worker_tick_result": "target_endpoint_hash_mismatch",
            "delivery_result": "retry_scheduled",
            "sent": False,
            "target_key": target_key,
            "notification_id": notification_id,
            "webhook_url_hash_prefix": actual_endpoint_hash,
            "expected_target_endpoint_hash_prefix": expected_endpoint_hash,
            "webhook_url_returned": False,
            "notification_claim": _payload_quality_public_claim(claim),
            "delivery_record": delivery_record,
            "execution_policy": _payload_quality_notification_delivery_worker_policy(notification_delivery=False),
            "limitations": _payload_quality_notification_delivery_worker_limitations(),
        }

    payload = claim.get("payload") if isinstance(claim, dict) and isinstance(claim.get("payload"), dict) else {}
    http_status: int | None = None
    error_kind: str | None = None
    try:
        with http_client_factory(timeout=timeout_seconds) as client:
            response = client.post(
                webhook_url_text,
                json=payload,
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "webarchiver-generated-payload-quality-alert/1",
                },
            )
        status_code = getattr(response, "status_code", None)
        http_status = status_code if isinstance(status_code, int) and not isinstance(status_code, bool) else None
    except httpx.HTTPError as exc:
        error_kind = exc.__class__.__name__
    sent = http_status is not None and 200 <= http_status < 300
    current_attempt_count = (
        notification.get("attempt_count")
        if isinstance(notification, dict) and isinstance(notification.get("attempt_count"), int)
        else 0
    )
    max_attempts = (
        notification.get("max_attempts")
        if isinstance(notification, dict) and isinstance(notification.get("max_attempts"), int)
        else 3
    )
    if sent:
        delivery_result = "sent"
        record_error_kind = None
    elif current_attempt_count + 1 >= max_attempts:
        delivery_result = "failed"
        record_error_kind = error_kind or (f"http_{http_status}" if http_status is not None else "delivery_failed")
    else:
        delivery_result = "retry_scheduled"
        record_error_kind = error_kind or (f"http_{http_status}" if http_status is not None else "delivery_failed")
    delivery_record = service.record_payload_quality_alert_notification_delivery_result(
        db,
        notification_id=notification_id,
        delivery_result=delivery_result,
        http_status=http_status,
        error_kind=record_error_kind,
        retry_delay_seconds=retry_delay_seconds,
        worker_id=worker_id,
        claim_token=claim_token,
        now=delivery_now,
    )
    return {
        "profile": "generated-site-crawler-payload-quality-alert-notification-delivery-worker-tick-v1",
        "source": "generated_site_crawler_payload_quality_alert_notifications",
        "worker_tick_result": delivery_result,
        "delivery_result": delivery_result,
        "sent": sent,
        "target_key": target_key,
        "notification_id": notification_id,
        "webhook_url_hash_prefix": actual_endpoint_hash,
        "webhook_scheme": parsed_url.scheme,
        "webhook_url_returned": False,
        "payload_profile": payload.get("profile"),
        "http_status": http_status,
        "error_kind": record_error_kind,
        "notification_claim": _payload_quality_public_claim(claim),
        "delivery_record": delivery_record,
        "execution_policy": _payload_quality_notification_delivery_worker_policy(notification_delivery=True),
        "limitations": _payload_quality_notification_delivery_worker_limitations(),
    }


def run_generated_site_crawler_payload_quality_alert_notification_worker_daemon(
    *,
    worker_id: str,
    target_key: str | None = None,
    webhook_url: str | None = None,
    webhook_url_env: str | None = None,
    webhook_url_file: str | None = None,
    dry_run: bool = True,
    allow_insecure_http: bool = False,
    timeout_seconds: int = 5,
    tick_interval_seconds: float = 5.0,
    visibility_timeout_seconds: int = 300,
    retry_delay_seconds: int = 300,
    max_notifications_per_tick: int = 1,
    max_ticks: int | None = None,
    service: object | None = None,
    delivery_fn: Callable[..., dict[str, object]] | None = None,
    http_client_factory: Callable[..., object] = httpx.Client,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id = _validate_generated_site_payload_quality_notification_worker_daemon_request(
        worker_id=worker_id,
        dry_run=dry_run,
        webhook_url=webhook_url,
        webhook_url_env=webhook_url_env,
        webhook_url_file=webhook_url_file,
        allow_insecure_http=allow_insecure_http,
        timeout_seconds=timeout_seconds,
        tick_interval_seconds=tick_interval_seconds,
        visibility_timeout_seconds=visibility_timeout_seconds,
        retry_delay_seconds=retry_delay_seconds,
        max_notifications_per_tick=max_notifications_per_tick,
        max_ticks=max_ticks,
    )
    resolved_webhook_url, webhook_url_source = _resolve_cli_webhook_url(
        webhook_url=webhook_url,
        webhook_url_env=webhook_url_env,
        webhook_url_file=webhook_url_file,
        require_value=not dry_run,
        allow_insecure_http=allow_insecure_http,
    )
    if target_key is not None and not isinstance(target_key, str):
        raise ValueError("target_key must be a string when provided")
    target_key = target_key.strip() if isinstance(target_key, str) and target_key.strip() else None
    if service is None:
        from webarchiver.application.generated_site_crawlers import GeneratedSiteCrawlerService

        service = GeneratedSiteCrawlerService()
    session_factory = session_factory or SessionLocal
    delivery_fn = delivery_fn or deliver_next_generated_site_crawler_payload_quality_alert_notification

    started_at = datetime.now(UTC)
    tick_count = 0
    notification_worker_call_count_total = 0
    sent_notification_count_total = 0
    retry_scheduled_notification_count_total = 0
    failed_notification_count_total = 0
    target_hash_mismatch_count_total = 0
    idle_tick_count_total = 0
    tick_result_counts: dict[str, int] = {}
    last_tick: object | None = None
    status = "stopped"
    try:
        while max_ticks is None or tick_count < max_ticks:
            tick_count += 1
            notifications_processed_this_tick = 0
            for _item_index in range(max_notifications_per_tick):
                db = session_factory()
                try:
                    if dry_run:
                        tick = service.payload_quality_alert_notification_worker_tick(
                            db,
                            worker_id=worker_id,
                            target_key=target_key,
                            visibility_timeout_seconds=visibility_timeout_seconds,
                            retry_delay_seconds=retry_delay_seconds,
                            dry_run=True,
                        )
                    else:
                        tick = delivery_fn(
                            db,
                            worker_id=worker_id,
                            webhook_url=resolved_webhook_url,
                            target_key=target_key,
                            visibility_timeout_seconds=visibility_timeout_seconds,
                            retry_delay_seconds=retry_delay_seconds,
                            timeout_seconds=timeout_seconds,
                            allow_insecure_http=allow_insecure_http,
                            service=service,
                            http_client_factory=http_client_factory,
                        )
                    _commit_session(db)
                except Exception:
                    _rollback_session(db)
                    raise
                finally:
                    _close_session(db)
                notification_worker_call_count_total += 1
                safe_tick = _sanitize_public_payload(tick)
                last_tick = safe_tick
                tick_result = tick.get("worker_tick_result") if isinstance(tick, dict) else None
                if not isinstance(tick_result, str) or not tick_result:
                    tick_result = "unknown"
                if tick_result == "no_pending_notification":
                    if notifications_processed_this_tick == 0:
                        idle_tick_count_total += 1
                        tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
                    break
                tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
                if tick_result == "dry_run_retry_scheduled":
                    retry_scheduled_notification_count_total += 1
                elif tick_result == "sent":
                    sent_notification_count_total += 1
                elif tick_result == "retry_scheduled":
                    retry_scheduled_notification_count_total += 1
                elif tick_result == "failed":
                    failed_notification_count_total += 1
                elif tick_result == "target_endpoint_hash_mismatch":
                    target_hash_mismatch_count_total += 1
                notifications_processed_this_tick += 1
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    stopped_at = datetime.now(UTC)
    return {
        "profile": "generated-site-crawler-payload-quality-alert-notification-worker-daemon-run-v1",
        "status": status,
        "worker_id_hash_prefix": hashlib.sha256(worker_id.encode("utf-8")).hexdigest()[:16],
        "target_key": target_key,
        "dry_run": dry_run,
        "webhook_url_hash_prefix": _stable_hash_prefix(resolved_webhook_url) if resolved_webhook_url else None,
        "webhook_url_source": webhook_url_source,
        "webhook_url_returned": False,
        "allow_insecure_http": allow_insecure_http,
        "timeout_seconds": timeout_seconds,
        "tick_interval_seconds": tick_interval_seconds,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "retry_delay_seconds": retry_delay_seconds,
        "max_notifications_per_tick": max_notifications_per_tick,
        "tick_count": tick_count,
        "notification_worker_call_count_total": notification_worker_call_count_total,
        "sent_notification_count_total": sent_notification_count_total,
        "retry_scheduled_notification_count_total": retry_scheduled_notification_count_total,
        "failed_notification_count_total": failed_notification_count_total,
        "target_hash_mismatch_count_total": target_hash_mismatch_count_total,
        "idle_tick_count_total": idle_tick_count_total,
        "tick_result_counts": dict(sorted(tick_result_counts.items())),
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "execution_policy": {
            "queue": "generated_site_crawler_payload_quality_alert_notifications",
            "queue_consumer": "payload_quality_alert_notification_worker_tick",
            "single_process_worker_daemon": True,
            "bounded_notifications_per_tick": True,
            "dry_run_default": True,
            "explicit_send_required": True,
            "notification_delivery_performed": not dry_run,
            "records_delivery_placeholder": dry_run,
            "webhook_url_required": not dry_run,
            "webhook_url_returned": False,
            "raw_webhook_url_source_returned": False,
            "webhook_url_hash_only_returned": True,
            "claim_token_returned": False,
            "raw_worker_identity_returned": False,
            "batch_commit": True,
        },
        "limitations": [
            "single_process_generated_site_crawler_payload_quality_alert_notification_worker_daemon",
            "bounded_payload_quality_alert_notifications_per_tick",
            "dry_run_delivery_placeholder_only" if dry_run else "explicit_send_required",
            "webhook_url_hash_only_returned",
            "webhook_url_env_or_file_supported",
            "not_secret_manager",
            "not_alertmanager_delivery",
            "not_on_call_rotation_system",
            "not_distributed_notification_worker_fleet",
            "not_exactly_once_worker_runtime",
            "raw_webhook_urls_not_returned",
        ],
    }


def run_generated_site_crawler_frontier_payload_extraction_writer_daemon(
    *,
    crawler_id: int,
    worker_id: str,
    tick_interval_seconds: float = 1.0,
    limit: int = 100,
    max_source_bytes: int = 262_144,
    max_text_chars: int = 20_000,
    apply: bool = False,
    use_work_items: bool = False,
    worker_group: str = "default",
    worker_lease_duration_seconds: int = 30,
    worker_heartbeat_interval_seconds: int = 10,
    worker_lease_enabled: bool = True,
    visibility_timeout_seconds: int = 300,
    retry_delay_seconds: int = 300,
    max_ticks: int | None = None,
    service: object | None = None,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id, worker_group = _validate_generated_site_frontier_payload_writer_daemon_request(
        crawler_id=crawler_id,
        worker_id=worker_id,
        tick_interval_seconds=tick_interval_seconds,
        limit=limit,
        max_source_bytes=max_source_bytes,
        max_text_chars=max_text_chars,
        apply=apply,
        use_work_items=use_work_items,
        worker_group=worker_group,
        worker_lease_duration_seconds=worker_lease_duration_seconds,
        worker_heartbeat_interval_seconds=worker_heartbeat_interval_seconds,
        worker_lease_enabled=worker_lease_enabled,
        visibility_timeout_seconds=visibility_timeout_seconds,
        retry_delay_seconds=retry_delay_seconds,
        max_ticks=max_ticks,
    )
    if service is None:
        from webarchiver.application.generated_site_crawlers import GeneratedSiteCrawlerService

        service = GeneratedSiteCrawlerService()
    session_factory = session_factory or SessionLocal

    started_at = datetime.now(UTC)
    tick_count = 0
    execution_status_counts: dict[str, int] = {}
    writer_storage_decision_counts: dict[str, int] = {}
    payload_written_count_total = 0
    payload_bytes_read_count_total = 0
    work_item_claimed_count_total = 0
    work_item_completed_count_total = 0
    work_item_retried_count_total = 0
    worker_lease_generation: int | None = None
    worker_lease_acquire_count_total = 0
    worker_lease_renewal_count_total = 0
    worker_lease_renewal_not_active_count_total = 0
    worker_lease_release_count_total = 0
    worker_lease_release_not_active_count_total = 0
    worker_lease_release_error_count_total = 0
    last_tick: object | None = None
    last_worker_lease_event: object | None = None
    last_worker_lease_release_event: object | None = None
    status = "stopped"

    def _call_worker_lease(method_name: str, **kwargs: object) -> dict[str, object]:
        db = session_factory()
        try:
            method = getattr(service, method_name)
            lease_event = method(db, **kwargs)
            _commit_session(db)
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        return lease_event

    def _remember_worker_lease_event(event: dict[str, object]) -> None:
        nonlocal last_worker_lease_event
        last_worker_lease_event = _sanitize_public_payload(event)

    def _extract_worker_lease_generation(event: dict[str, object]) -> int:
        generation = event.get("lease_generation")
        if not isinstance(generation, int) or isinstance(generation, bool) or generation < 1:
            raise ValueError("payload extraction worker lease did not include a valid lease_generation")
        return generation

    def _acquire_worker_lease() -> None:
        nonlocal worker_lease_generation, worker_lease_acquire_count_total
        lease_event = _call_worker_lease(
            "acquire_payload_extraction_worker_lease",
            worker_id=worker_id,
            worker_group=worker_group,
            lease_duration_seconds=worker_lease_duration_seconds,
            heartbeat_interval_seconds=worker_heartbeat_interval_seconds,
        )
        worker_lease_generation = _extract_worker_lease_generation(lease_event)
        worker_lease_acquire_count_total += 1
        _remember_worker_lease_event(lease_event)

    def _renew_worker_lease_before_tick() -> None:
        nonlocal worker_lease_renewal_count_total, worker_lease_renewal_not_active_count_total
        if worker_lease_generation is None:
            _acquire_worker_lease()
            return
        lease_event = _call_worker_lease(
            "renew_payload_extraction_worker_lease",
            worker_id=worker_id,
            worker_group=worker_group,
            lease_generation=worker_lease_generation,
        )
        _remember_worker_lease_event(lease_event)
        if lease_event.get("renewal_result") == "renewed":
            worker_lease_renewal_count_total += 1
            return
        worker_lease_renewal_not_active_count_total += 1
        _acquire_worker_lease()

    def _release_worker_lease_on_shutdown() -> None:
        nonlocal worker_lease_release_count_total
        nonlocal worker_lease_release_not_active_count_total
        nonlocal worker_lease_release_error_count_total
        nonlocal last_worker_lease_event, last_worker_lease_release_event
        if worker_lease_generation is None:
            return
        try:
            lease_event = _call_worker_lease(
                "release_payload_extraction_worker_lease",
                worker_id=worker_id,
                worker_group=worker_group,
                lease_generation=worker_lease_generation,
            )
        except Exception as exc:
            worker_lease_release_error_count_total += 1
            release_event = {
                "profile": "generated-site-crawler-payload-extraction-worker-lease-release-v1",
                "source": "generated_site_crawler_payload_extraction_worker_leases",
                "release_result": "release_failed",
                "worker_id_hash_prefix": hashlib.sha256(worker_id.encode("utf-8")).hexdigest()[:16],
                "worker_group": worker_group,
                "lease_generation": worker_lease_generation,
                "error_kind": exc.__class__.__name__,
                "raw_worker_identity_returned": False,
                "execution_policy": {
                    "lease_mutation": False,
                    "raw_worker_identity_returned": False,
                },
                "limitations": [
                    "worker_lease_release_best_effort",
                    "generated_site_crawler_payload_extraction_worker_lease_liveness_only",
                    "raw_worker_identity_not_returned",
                ],
            }
            last_worker_lease_release_event = _sanitize_public_payload(release_event)
            last_worker_lease_event = last_worker_lease_release_event
            return
        release_result = lease_event.get("release_result")
        if release_result == "released":
            worker_lease_release_count_total += 1
        elif release_result == "not_active":
            worker_lease_release_not_active_count_total += 1
        last_worker_lease_release_event = _sanitize_public_payload(lease_event)
        last_worker_lease_event = last_worker_lease_release_event

    try:
        if worker_lease_enabled:
            _acquire_worker_lease()
        try:
            while max_ticks is None or tick_count < max_ticks:
                if worker_lease_enabled:
                    _renew_worker_lease_before_tick()
                db = session_factory()
                try:
                    if use_work_items:
                        claim = service.claim_next_payload_extraction_work_item(
                            db,
                            worker_id=worker_id,
                            crawler_id=crawler_id,
                            visibility_timeout_seconds=visibility_timeout_seconds,
                        )
                        if isinstance(claim, dict) and claim.get("claim_next_result") == "claimed":
                            work_item = claim.get("work_item")
                            work_item_id = work_item.get("work_item_id") if isinstance(work_item, dict) else None
                            claim_token = claim.get("claim_token")
                            if isinstance(work_item_id, int) and isinstance(claim_token, str):
                                processed = service.process_claimed_payload_extraction_work_item(
                                    db,
                                    work_item_id=work_item_id,
                                    worker_id=worker_id,
                                    claim_token=claim_token,
                                    max_source_bytes=max_source_bytes,
                                    max_text_chars=max_text_chars,
                                    apply=apply,
                                    retry_delay_seconds=retry_delay_seconds,
                                )
                            else:
                                processed = {
                                    "profile": "generated-site-crawler-payload-extraction-work-item-process-claimed-v1",
                                    "process_result": "claim_response_missing_work_item_or_token",
                                }
                            tick = {
                                "profile": "generated-site-crawler-frontier-payload-extraction-writer-daemon-tick-v1",
                                "execution_status": str(
                                    processed.get("process_result") if isinstance(processed, dict) else "unknown"
                                ),
                                "payload_written": _nested_payload_written(processed),
                                "payload_bytes_read": _nested_payload_bytes_read(processed),
                                "payload_writer_result": _nested_payload_writer_result(processed),
                                "work_item_claim": claim,
                                "work_item_process": processed,
                            }
                        else:
                            tick = {
                                "profile": "generated-site-crawler-frontier-payload-extraction-writer-daemon-tick-v1",
                                "execution_status": str(
                                    claim.get("claim_next_result") if isinstance(claim, dict) else "unknown"
                                ),
                                "payload_written": False,
                                "payload_bytes_read": False,
                                "work_item_claim": claim,
                                "payload_writer_result": None,
                            }
                    else:
                        tick = service.write_next_frontier_payload_candidate(
                            db,
                            crawler_id=crawler_id,
                            limit=limit,
                            max_source_bytes=max_source_bytes,
                            max_text_chars=max_text_chars,
                            apply=apply,
                        )
                    if worker_lease_enabled and isinstance(tick, dict):
                        tick = {**tick, "worker_lease_event": last_worker_lease_event}
                finally:
                    _close_session(db)
                safe_tick = _sanitize_public_payload(tick)
                last_tick = safe_tick
                tick_count += 1
                execution_status = str(
                    tick.get("execution_status")
                    if isinstance(tick, dict)
                    else "unknown"
                )
                execution_status_counts[execution_status] = execution_status_counts.get(execution_status, 0) + 1
                if isinstance(tick, dict) and tick.get("payload_bytes_read") is True:
                    payload_bytes_read_count_total += 1
                if isinstance(tick, dict) and tick.get("payload_written") is True:
                    payload_written_count_total += 1
                if use_work_items and isinstance(tick, dict):
                    claim = tick.get("work_item_claim")
                    if isinstance(claim, dict) and claim.get("claim_next_result") == "claimed":
                        work_item_claimed_count_total += 1
                    process = tick.get("work_item_process")
                    if isinstance(process, dict) and process.get("process_result") == "completed":
                        work_item_completed_count_total += 1
                    if isinstance(process, dict) and process.get("process_result") == "retry":
                        work_item_retried_count_total += 1
                writer_result = tick.get("payload_writer_result") if isinstance(tick, dict) else None
                if isinstance(writer_result, dict):
                    storage_decision = str(writer_result.get("storage_decision") or "unknown")
                    writer_storage_decision_counts[storage_decision] = (
                        writer_storage_decision_counts.get(storage_decision, 0) + 1
                    )
                if max_ticks is None or tick_count < max_ticks:
                    sleep_fn(tick_interval_seconds)
        except KeyboardInterrupt:
            status = "interrupted"
        else:
            status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    finally:
        if worker_lease_enabled:
            _release_worker_lease_on_shutdown()
    stopped_at = datetime.now(UTC)
    return {
        "profile": "generated-site-crawler-frontier-payload-extraction-writer-daemon-run-v1",
        "status": status,
        "worker_id": worker_id,
        "site_crawler_id": crawler_id,
        "tick_interval_seconds": tick_interval_seconds,
        "limit": limit,
        "max_source_bytes": max_source_bytes,
        "max_text_chars": max_text_chars,
        "apply": apply,
        "use_work_items": use_work_items,
        "worker_group": worker_group,
        "worker_lease_enabled": worker_lease_enabled,
        "worker_lease_generation": worker_lease_generation,
        "worker_lease_duration_seconds": worker_lease_duration_seconds,
        "worker_heartbeat_interval_seconds": worker_heartbeat_interval_seconds,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "retry_delay_seconds": retry_delay_seconds,
        "tick_count": tick_count,
        "execution_status_counts": dict(sorted(execution_status_counts.items())),
        "writer_storage_decision_counts": dict(sorted(writer_storage_decision_counts.items())),
        "payload_written_count_total": payload_written_count_total,
        "payload_bytes_read_count_total": payload_bytes_read_count_total,
        "work_item_claimed_count_total": work_item_claimed_count_total,
        "work_item_completed_count_total": work_item_completed_count_total,
        "work_item_retried_count_total": work_item_retried_count_total,
        "worker_lease_acquire_count_total": worker_lease_acquire_count_total,
        "worker_lease_renewal_count_total": worker_lease_renewal_count_total,
        "worker_lease_renewal_not_active_count_total": worker_lease_renewal_not_active_count_total,
        "worker_lease_release_count_total": worker_lease_release_count_total,
        "worker_lease_release_not_active_count_total": worker_lease_release_not_active_count_total,
        "worker_lease_release_error_count_total": worker_lease_release_error_count_total,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_worker_lease_event": last_worker_lease_event,
        "last_worker_lease_release_event": last_worker_lease_release_event,
        "last_tick": last_tick,
        "execution_policy": {
            "single_site_crawler": True,
            "single_candidate_per_tick": True,
            "apply": apply,
            "dry_run_default": not apply,
            "reads_source_payload_bytes": True,
            "writes_payload": apply,
            "claim_candidate": use_work_items,
            "consumes_payload_extraction_work_items": use_work_items,
            "worker_lease_table": "generated_site_crawler_payload_extraction_worker_leases",
            "worker_lease_enabled": worker_lease_enabled,
            "worker_lease_acquire_on_start": worker_lease_enabled,
            "worker_lease_renewal_before_tick": worker_lease_enabled,
            "worker_lease_reacquire_when_not_active": worker_lease_enabled,
            "worker_lease_release_on_shutdown": worker_lease_enabled,
            "worker_lease_release_best_effort": worker_lease_enabled,
            "worker_lease_does_not_replace_work_item_claim": True,
            "heartbeat": use_work_items,
            "reclaim": False,
        },
        "limitations": [
            "single_process_generated_site_crawler_frontier_payload_extraction_writer_daemon",
            "single_site_crawler_only",
            "single_candidate_per_tick",
            "baseline_text_extractor_only",
            "explicit_apply_required" if apply else "dry_run_default",
            "not_ai_site_specific_extractor",
            "uses_payload_extraction_work_item_claim" if use_work_items else "not_candidate_claim",
            "generated_site_crawler_payload_extraction_worker_lease_liveness_only",
            "worker_lease_release_best_effort",
            "not_background_heartbeat_loop",
            "not_worker_process_probe",
            "not_worker_membership_controller",
            "not_candidate_reclaim",
            "not_distributed_worker_cluster",
            "not_exactly_once_worker_runtime",
            "raw_urls_not_returned",
            "source_payload_bytes_not_returned",
            "extracted_payload_body_not_returned",
            "idempotency_key_not_returned",
        ],
    }


def run_search_indexer_daemon(
    *,
    worker_id: str = "search-indexer-local-0",
    batch_size: int = 500,
    tick_interval_seconds: float = 5.0,
    max_ticks: int | None = None,
    indexer_fn: Callable[..., dict[str, object]] = rebuild_search_documents,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id = _validate_search_indexer_daemon_request(
        worker_id=worker_id,
        batch_size=batch_size,
        tick_interval_seconds=tick_interval_seconds,
        max_ticks=max_ticks,
    )
    session_factory = session_factory or SessionLocal

    started_at = datetime.now(UTC)
    tick_count = 0
    indexed_count_total = 0
    tick_result_counts: dict[str, int] = {}
    last_tick: object | None = None
    status = "stopped"
    try:
        while max_ticks is None or tick_count < max_ticks:
            db = session_factory()
            try:
                tick = indexer_fn(db, limit=batch_size)
                _commit_session(db)
            except Exception:
                _rollback_session(db)
                raise
            finally:
                _close_session(db)
            safe_tick = _sanitize_public_payload(tick)
            last_tick = safe_tick
            tick_count += 1
            indexed_count = tick.get("indexed_count") if isinstance(tick, dict) else None
            if isinstance(indexed_count, int) and not isinstance(indexed_count, bool):
                indexed_count_total += indexed_count
            tick_result = "indexed" if indexed_count else "idle"
            tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    stopped_at = datetime.now(UTC)
    return {
        "profile": "search-indexer-daemon-run-v1",
        "status": status,
        "worker_id": worker_id,
        "batch_size": batch_size,
        "tick_interval_seconds": tick_interval_seconds,
        "tick_count": tick_count,
        "indexed_count_total": indexed_count_total,
        "tick_result_counts": tick_result_counts,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "execution_policy": {
            "indexer": "rebuild_search_documents",
            "batch_commit": True,
            "incremental_queue": False,
            "search_backend": "postgres_fts_capture_and_useful_payload_search_documents",
            "indexed_document_kinds": ["get", "post", "site_payload"],
        },
        "limitations": [
            "single_process_search_indexer_daemon",
            "bounded_recent_capture_reindex",
            "not_incremental_index_queue",
            "not_distributed_search_backend",
            "not_lucene_tantivy_opensearch_vespa_writer",
            "not_segment_merge_scheduler",
            "not_query_fanout_executor",
            "not_exactly_once_worker_runtime",
        ],
    }


def apply_search_index_worker_fleet_target_kubernetes_scale(
    *,
    target: object,
    kubernetes_api_server_url: str | None,
    kubernetes_namespace: str | None,
    kubernetes_deployment_name: str | None,
    claim: dict[str, object] | None = None,
    kubernetes_bearer_token_env: str | None = None,
    kubernetes_bearer_token_file: str | None = None,
    kubernetes_insecure_skip_tls_verify: bool = False,
    kubernetes_timeout_seconds: int = 10,
    http_client_factory: Callable[..., object] = httpx.Client,
) -> dict[str, object]:
    (
        api_server_url,
        namespace,
        deployment_name,
        bearer_token,
        bearer_token_source,
        bearer_token_file_hash_prefix,
        verify_tls,
        timeout_seconds,
    ) = _validate_search_index_worker_fleet_target_kubernetes_scale_request(
        kubernetes_api_server_url=kubernetes_api_server_url,
        kubernetes_namespace=kubernetes_namespace,
        kubernetes_deployment_name=kubernetes_deployment_name,
        kubernetes_bearer_token_env=kubernetes_bearer_token_env,
        kubernetes_bearer_token_file=kubernetes_bearer_token_file,
        kubernetes_insecure_skip_tls_verify=kubernetes_insecure_skip_tls_verify,
        kubernetes_timeout_seconds=kubernetes_timeout_seconds,
    )

    target_payload = target if isinstance(target, dict) else {}
    desired_worker_count = target_payload.get("desired_worker_count")
    current_worker_count = target_payload.get("current_worker_count")
    normalized_current_worker_count = (
        current_worker_count
        if isinstance(current_worker_count, int)
        and not isinstance(current_worker_count, bool)
        and current_worker_count >= 0
        else None
    )
    target_id = claim.get("target_id") if isinstance(claim, dict) else None
    target_key_hash_prefix = target_payload.get("target_key_hash_prefix")
    endpoint_url = (
        f"{api_server_url}/apis/apps/v1/namespaces/{quote(namespace, safe='')}"
        f"/deployments/{quote(deployment_name, safe='')}/scale"
    )
    result: dict[str, object] = {
        "profile": "search-index-worker-fleet-target-kubernetes-scale-apply-v1",
        "application_backend": "kubernetes_deployment_scale_subresource",
        "application_result": "failed",
        "completion_status": "failed",
        "target_id": target_id if isinstance(target_id, int) and not isinstance(target_id, bool) else None,
        "target_key_hash_prefix": target_key_hash_prefix if isinstance(target_key_hash_prefix, str) else None,
        "worker_group": target_payload.get("worker_group") if isinstance(target_payload.get("worker_group"), str) else None,
        "orchestration_action": target_payload.get("orchestration_action")
        if isinstance(target_payload.get("orchestration_action"), str)
        else None,
        "desired_worker_count": desired_worker_count
        if isinstance(desired_worker_count, int) and not isinstance(desired_worker_count, bool)
        else None,
        "current_worker_count": normalized_current_worker_count,
        "observed_worker_count": None,
        "error_kind": None,
        "kubernetes_api_called": False,
        "kubernetes_scale_mutation": False,
        "worker_process_mutation": False,
        "kubernetes_api_server_url_hash_prefix": _stable_hash_prefix(api_server_url),
        "kubernetes_scale_endpoint_hash_prefix": _stable_hash_prefix(endpoint_url),
        "kubernetes_scale_target_hash_prefix": _stable_hash_prefix(f"{namespace}/{deployment_name}"),
        "kubernetes_api_version": "apps/v1",
        "kubernetes_resource": "deployment/scale",
        "kubernetes_tls_verified": verify_tls,
        "kubernetes_bearer_token_configured": bearer_token is not None,
        "kubernetes_bearer_token_source": bearer_token_source,
        "kubernetes_bearer_token_file_hash_prefix": bearer_token_file_hash_prefix,
        "raw_bearer_token_returned": False,
        "raw_bearer_token_file_path_returned": False,
        "raw_claim_token_returned": False,
    }
    if (
        not isinstance(desired_worker_count, int)
        or isinstance(desired_worker_count, bool)
        or desired_worker_count < 0
    ):
        result["error_kind"] = "desired_worker_count_invalid"
        return result

    headers = {"Content-Type": "application/merge-patch+json"}
    if bearer_token is not None:
        headers["Authorization"] = f"Bearer {bearer_token}"
    patch_body = {"spec": {"replicas": desired_worker_count}}

    try:
        with http_client_factory(timeout=timeout_seconds, verify=verify_tls) as client:
            response = client.patch(endpoint_url, headers=headers, json=patch_body)
    except httpx.HTTPError as exc:
        result.update(
            {
                "kubernetes_api_called": True,
                "error_kind": f"kubernetes_{exc.__class__.__name__}",
            }
        )
        return result

    status_code = getattr(response, "status_code", None)
    result["kubernetes_api_called"] = True
    result["kubernetes_http_status_code"] = status_code if isinstance(status_code, int) else None
    if not isinstance(status_code, int) or isinstance(status_code, bool):
        result["error_kind"] = "kubernetes_http_status_invalid"
        return result
    if not 200 <= status_code <= 299:
        result["error_kind"] = f"kubernetes_http_{status_code}"
        return result

    observed_worker_count = desired_worker_count
    response_payload = _httpx_response_json_object(response)
    response_spec = response_payload.get("spec") if isinstance(response_payload, dict) else None
    response_replicas = response_spec.get("replicas") if isinstance(response_spec, dict) else None
    if isinstance(response_replicas, int) and not isinstance(response_replicas, bool) and response_replicas >= 0:
        observed_worker_count = response_replicas
    result.update(
        {
            "application_result": "applied",
            "completion_status": "applied",
            "observed_worker_count": observed_worker_count,
            "kubernetes_scale_mutation": True,
        }
    )
    return result


def search_index_worker_fleet_target_kubernetes_scale_readiness_profile(
    *,
    kubernetes_api_server_url: str | None,
    kubernetes_namespace: str | None,
    kubernetes_deployment_name: str | None,
    kubernetes_bearer_token_env: str | None = None,
    kubernetes_bearer_token_file: str | None = None,
    require_bearer_token: bool = False,
    kubernetes_insecure_skip_tls_verify: bool = False,
    kubernetes_timeout_seconds: int = 10,
) -> dict[str, object]:
    if not isinstance(require_bearer_token, bool):
        raise ValueError("require_bearer_token must be a boolean")
    if not isinstance(kubernetes_insecure_skip_tls_verify, bool):
        raise ValueError("kubernetes_insecure_skip_tls_verify must be a boolean")

    blockers: list[str] = []
    warnings: list[str] = []
    api_server_url = _optional_trimmed_text(kubernetes_api_server_url)
    namespace = _optional_trimmed_text(kubernetes_namespace)
    deployment_name = _optional_trimmed_text(kubernetes_deployment_name)
    bearer_token_env = _optional_trimmed_text(kubernetes_bearer_token_env)
    bearer_token_file = _optional_trimmed_text(kubernetes_bearer_token_file)
    timeout_seconds: int | None = None

    if api_server_url is None:
        blockers.append("kubernetes_api_server_url_required")
    elif not api_server_url.startswith(("https://", "http://")):
        blockers.append("kubernetes_api_server_url_invalid_scheme")
    elif api_server_url.startswith("http://"):
        warnings.append("kubernetes_api_server_url_not_https")
    if namespace is None:
        blockers.append("kubernetes_namespace_required")
    if deployment_name is None:
        blockers.append("kubernetes_deployment_name_required")
    if (
        isinstance(kubernetes_timeout_seconds, bool)
        or not isinstance(kubernetes_timeout_seconds, int)
        or not 1 <= kubernetes_timeout_seconds <= 30
    ):
        blockers.append("kubernetes_timeout_seconds_invalid")
    else:
        timeout_seconds = kubernetes_timeout_seconds
    if kubernetes_insecure_skip_tls_verify:
        warnings.append("kubernetes_tls_verification_disabled")

    bearer_token_configured = False
    bearer_token_env_configured = bearer_token_env is not None
    bearer_token_file_configured = bearer_token_file is not None
    bearer_token_source = "none"
    bearer_token_file_hash_prefix = _stable_hash_prefix(bearer_token_file) if bearer_token_file is not None else None
    if bearer_token_env is not None and bearer_token_file is not None:
        blockers.append("kubernetes_bearer_token_source_ambiguous")
    elif bearer_token_env is not None:
        token_from_env = os.environ.get(bearer_token_env)
        if token_from_env is None or not token_from_env.strip():
            blockers.append("kubernetes_bearer_token_env_not_set")
        else:
            bearer_token_configured = True
            bearer_token_source = "env"
    elif bearer_token_file is not None:
        try:
            _read_kubernetes_bearer_token_file(bearer_token_file)
        except ValueError as exc:
            blockers.append(str(exc))
        else:
            bearer_token_configured = True
            bearer_token_source = "file"
    elif require_bearer_token:
        blockers.append("kubernetes_bearer_token_required")
    else:
        warnings.append("kubernetes_bearer_token_not_configured")

    scale_endpoint_hash_prefix = None
    scale_target_hash_prefix = None
    if api_server_url is not None and namespace is not None and deployment_name is not None:
        normalized_api_server_url = api_server_url.rstrip("/")
        scale_endpoint = (
            f"{normalized_api_server_url}/apis/apps/v1/namespaces/{quote(namespace, safe='')}"
            f"/deployments/{quote(deployment_name, safe='')}/scale"
        )
        scale_endpoint_hash_prefix = _stable_hash_prefix(scale_endpoint)
        scale_target_hash_prefix = _stable_hash_prefix(f"{namespace}/{deployment_name}")

    readiness_status = "ready"
    if blockers:
        readiness_status = "blocked"
    elif warnings:
        readiness_status = "warning"

    return {
        "profile": "search-index-worker-fleet-target-kubernetes-scale-readiness-profile-v1",
        "readiness_status": readiness_status,
        "can_apply_kubernetes_scale": not blockers,
        "blockers": blockers,
        "warnings": warnings,
        "kubernetes_api_server_url_hash_prefix": _stable_hash_prefix(api_server_url) if api_server_url else None,
        "kubernetes_namespace_hash_prefix": _stable_hash_prefix(namespace) if namespace else None,
        "kubernetes_deployment_name_hash_prefix": _stable_hash_prefix(deployment_name) if deployment_name else None,
        "kubernetes_scale_target_hash_prefix": scale_target_hash_prefix,
        "kubernetes_scale_endpoint_hash_prefix": scale_endpoint_hash_prefix,
        "kubernetes_api_version": "apps/v1",
        "kubernetes_resource": "deployments/scale",
        "kubernetes_patch_content_type": "application/merge-patch+json",
        "kubernetes_patch_body_shape": {"spec": {"replicas": "<desired_worker_count>"}},
        "kubernetes_timeout_seconds": timeout_seconds,
        "kubernetes_tls_verified": not kubernetes_insecure_skip_tls_verify,
        "kubernetes_bearer_token_env_configured": bearer_token_env_configured,
        "kubernetes_bearer_token_file_configured": bearer_token_file_configured,
        "kubernetes_bearer_token_configured": bearer_token_configured,
        "kubernetes_bearer_token_source": bearer_token_source,
        "kubernetes_bearer_token_file_hash_prefix": bearer_token_file_hash_prefix,
        "require_bearer_token": require_bearer_token,
        "required_kubernetes_rbac": [
            {
                "api_group": "apps",
                "resource": "deployments/scale",
                "verbs": ["get", "patch"],
                "resource_name_hash_prefix": _stable_hash_prefix(deployment_name) if deployment_name else None,
            }
        ],
        "execution_policy": {
            "readiness_profile_only": True,
            "does_not_call_kubernetes_api": True,
            "does_not_claim_target": True,
            "does_not_complete_target": True,
            "raw_kubernetes_api_server_url_returned": False,
            "raw_bearer_token_returned": False,
            "raw_bearer_token_file_path_returned": False,
            "raw_claim_token_returned": False,
            "mounted_token_file_supported": True,
        },
        "limitations": [
            "kubernetes_scale_readiness_profile",
            "local_configuration_only",
            "does_not_call_kubernetes_api",
            "mounted_bearer_token_file_supported",
            "not_subject_access_review",
            "not_secret_manager",
            "not_hpa_adapter",
            "not_autoscaler",
            "not_worker_membership_registry",
            "not_worker_process_probe",
            "raw_kubernetes_api_server_url_not_returned",
            "raw_bearer_token_not_returned",
        ],
    }


def check_search_index_worker_fleet_target_kubernetes_scale_rbac(
    *,
    kubernetes_api_server_url: str | None,
    kubernetes_namespace: str | None,
    kubernetes_deployment_name: str | None,
    kubernetes_bearer_token_env: str | None = None,
    kubernetes_bearer_token_file: str | None = None,
    kubernetes_insecure_skip_tls_verify: bool = False,
    kubernetes_timeout_seconds: int = 10,
    http_client_factory: Callable[..., object] = httpx.Client,
) -> dict[str, object]:
    (
        api_server_url,
        namespace,
        deployment_name,
        bearer_token,
        bearer_token_source,
        bearer_token_file_hash_prefix,
        verify_tls,
        timeout_seconds,
    ) = _validate_search_index_worker_fleet_target_kubernetes_scale_request(
        kubernetes_api_server_url=kubernetes_api_server_url,
        kubernetes_namespace=kubernetes_namespace,
        kubernetes_deployment_name=kubernetes_deployment_name,
        kubernetes_bearer_token_env=kubernetes_bearer_token_env,
        kubernetes_bearer_token_file=kubernetes_bearer_token_file,
        kubernetes_insecure_skip_tls_verify=kubernetes_insecure_skip_tls_verify,
        kubernetes_timeout_seconds=kubernetes_timeout_seconds,
    )
    review_endpoint_url = f"{api_server_url}/apis/authorization.k8s.io/v1/selfsubjectaccessreviews"
    headers = {"Content-Type": "application/json"}
    if bearer_token is not None:
        headers["Authorization"] = f"Bearer {bearer_token}"

    verb_results: list[dict[str, object]] = []
    api_called = False
    try:
        with http_client_factory(timeout=timeout_seconds, verify=verify_tls) as client:
            for verb in ("get", "patch"):
                body = _kubernetes_scale_self_subject_access_review_body(
                    namespace=namespace,
                    deployment_name=deployment_name,
                    verb=verb,
                )
                response = client.post(review_endpoint_url, headers=headers, json=body)
                api_called = True
                verb_results.append(
                    _kubernetes_scale_self_subject_access_review_result(
                        verb=verb,
                        response=response,
                    )
                )
    except httpx.HTTPError as exc:
        verb_results.append(
            {
                "verb": "unknown",
                "check_result": "failed",
                "allowed": False,
                "denied": False,
                "error_kind": f"kubernetes_{exc.__class__.__name__}",
                "kubernetes_http_status_code": None,
            }
        )
        api_called = True

    allowed_verbs = [
        str(result["verb"])
        for result in verb_results
        if result.get("check_result") == "allowed" and isinstance(result.get("verb"), str)
    ]
    denied_verbs = [
        str(result["verb"])
        for result in verb_results
        if result.get("check_result") == "denied" and isinstance(result.get("verb"), str)
    ]
    failed_verbs = [
        str(result["verb"])
        for result in verb_results
        if result.get("check_result") == "failed" and isinstance(result.get("verb"), str)
    ]
    if failed_verbs:
        check_result = "failed"
    elif denied_verbs:
        check_result = "denied"
    elif set(allowed_verbs) == {"get", "patch"}:
        check_result = "allowed"
    else:
        check_result = "incomplete"

    return {
        "profile": "search-index-worker-fleet-target-kubernetes-scale-rbac-check-v1",
        "check_result": check_result,
        "can_apply_kubernetes_scale": check_result == "allowed",
        "kubernetes_api_called": api_called,
        "kubernetes_authorization_api_version": "authorization.k8s.io/v1",
        "kubernetes_authorization_resource": "selfsubjectaccessreviews",
        "kubernetes_api_server_url_hash_prefix": _stable_hash_prefix(api_server_url),
        "kubernetes_self_subject_access_review_endpoint_hash_prefix": _stable_hash_prefix(review_endpoint_url),
        "kubernetes_scale_target_hash_prefix": _stable_hash_prefix(f"{namespace}/{deployment_name}"),
        "kubernetes_namespace_hash_prefix": _stable_hash_prefix(namespace),
        "kubernetes_deployment_name_hash_prefix": _stable_hash_prefix(deployment_name),
        "kubernetes_tls_verified": verify_tls,
        "kubernetes_bearer_token_configured": bearer_token is not None,
        "kubernetes_bearer_token_source": bearer_token_source,
        "kubernetes_bearer_token_file_hash_prefix": bearer_token_file_hash_prefix,
        "required_kubernetes_rbac": [
            {
                "api_group": "apps",
                "resource": "deployments",
                "subresource": "scale",
                "verbs": ["get", "patch"],
                "resource_name_hash_prefix": _stable_hash_prefix(deployment_name),
            }
        ],
        "allowed_verbs": allowed_verbs,
        "denied_verbs": denied_verbs,
        "failed_verbs": failed_verbs,
        "verb_results": verb_results,
        "execution_policy": {
            "kubernetes_self_subject_access_review": True,
            "does_not_mutate_kubernetes_scale": True,
            "does_not_claim_target": True,
            "does_not_complete_target": True,
            "raw_kubernetes_api_server_url_returned": False,
            "raw_bearer_token_returned": False,
            "raw_bearer_token_file_path_returned": False,
            "raw_claim_token_returned": False,
            "mounted_token_file_supported": True,
        },
        "limitations": [
            "kubernetes_self_subject_access_review_only",
            "authorization_check_only",
            "mounted_bearer_token_file_supported",
            "not_subject_access_review_for_other_user",
            "not_secret_manager",
            "not_hpa_adapter",
            "not_autoscaler",
            "not_worker_membership_registry",
            "not_worker_process_probe",
            "raw_kubernetes_api_server_url_not_returned",
            "raw_bearer_token_not_returned",
        ],
    }


def search_index_worker_fleet_target_kubernetes_scale_current_profile(
    *,
    kubernetes_api_server_url: str | None,
    kubernetes_namespace: str | None,
    kubernetes_deployment_name: str | None,
    kubernetes_bearer_token_env: str | None = None,
    kubernetes_bearer_token_file: str | None = None,
    kubernetes_insecure_skip_tls_verify: bool = False,
    kubernetes_timeout_seconds: int = 10,
    http_client_factory: Callable[..., object] = httpx.Client,
) -> dict[str, object]:
    (
        api_server_url,
        namespace,
        deployment_name,
        bearer_token,
        bearer_token_source,
        bearer_token_file_hash_prefix,
        verify_tls,
        timeout_seconds,
    ) = _validate_search_index_worker_fleet_target_kubernetes_scale_request(
        kubernetes_api_server_url=kubernetes_api_server_url,
        kubernetes_namespace=kubernetes_namespace,
        kubernetes_deployment_name=kubernetes_deployment_name,
        kubernetes_bearer_token_env=kubernetes_bearer_token_env,
        kubernetes_bearer_token_file=kubernetes_bearer_token_file,
        kubernetes_insecure_skip_tls_verify=kubernetes_insecure_skip_tls_verify,
        kubernetes_timeout_seconds=kubernetes_timeout_seconds,
    )

    endpoint_url = (
        f"{api_server_url}/apis/apps/v1/namespaces/{quote(namespace, safe='')}"
        f"/deployments/{quote(deployment_name, safe='')}/scale"
    )
    result: dict[str, object] = {
        "profile": "search-index-worker-fleet-target-kubernetes-scale-current-profile-v1",
        "observation_result": "failed",
        "kubernetes_api_called": False,
        "kubernetes_scale_mutation": False,
        "worker_process_mutation": False,
        "error_kind": None,
        "kubernetes_api_server_url_hash_prefix": _stable_hash_prefix(api_server_url),
        "kubernetes_scale_endpoint_hash_prefix": _stable_hash_prefix(endpoint_url),
        "kubernetes_scale_target_hash_prefix": _stable_hash_prefix(f"{namespace}/{deployment_name}"),
        "kubernetes_namespace_hash_prefix": _stable_hash_prefix(namespace),
        "kubernetes_deployment_name_hash_prefix": _stable_hash_prefix(deployment_name),
        "kubernetes_api_version": "apps/v1",
        "kubernetes_resource": "deployment/scale",
        "kubernetes_tls_verified": verify_tls,
        "kubernetes_bearer_token_configured": bearer_token is not None,
        "kubernetes_bearer_token_source": bearer_token_source,
        "kubernetes_bearer_token_file_hash_prefix": bearer_token_file_hash_prefix,
        "scale_spec_replicas": None,
        "scale_status_replicas": None,
        "current_worker_count": None,
        "desired_worker_count": None,
        "scale_selector_present": False,
        "scale_selector_hash_prefix": None,
        "execution_policy": {
            "scale_observation_only": True,
            "does_not_mutate_kubernetes_scale": True,
            "does_not_claim_target": True,
            "does_not_complete_target": True,
            "raw_kubernetes_api_server_url_returned": False,
            "raw_bearer_token_returned": False,
            "raw_bearer_token_file_path_returned": False,
            "raw_scale_selector_returned": False,
            "raw_claim_token_returned": False,
            "mounted_token_file_supported": True,
        },
        "limitations": [
            "kubernetes_scale_current_profile",
            "kubernetes_scale_subresource_get_only",
            "scale_observation_only",
            "mounted_bearer_token_file_supported",
            "not_hpa_adapter",
            "not_autoscaler",
            "not_worker_membership_registry",
            "not_worker_process_probe",
            "not_worker_process_mutation",
            "raw_kubernetes_api_server_url_not_returned",
            "raw_bearer_token_not_returned",
            "raw_scale_selector_not_returned",
        ],
    }

    headers = {"Accept": "application/json"}
    if bearer_token is not None:
        headers["Authorization"] = f"Bearer {bearer_token}"

    try:
        with http_client_factory(timeout=timeout_seconds, verify=verify_tls) as client:
            response = client.get(endpoint_url, headers=headers)
    except httpx.HTTPError as exc:
        result.update(
            {
                "kubernetes_api_called": True,
                "error_kind": f"kubernetes_{exc.__class__.__name__}",
            }
        )
        return result

    status_code = getattr(response, "status_code", None)
    result["kubernetes_api_called"] = True
    result["kubernetes_http_status_code"] = status_code if isinstance(status_code, int) else None
    if not isinstance(status_code, int) or isinstance(status_code, bool):
        result["error_kind"] = "kubernetes_http_status_invalid"
        return result
    if not 200 <= status_code <= 299:
        result["error_kind"] = f"kubernetes_http_{status_code}"
        return result

    response_payload = _httpx_response_json_object(response)
    response_spec = response_payload.get("spec") if isinstance(response_payload, dict) else None
    response_status = response_payload.get("status") if isinstance(response_payload, dict) else None
    spec_replicas = response_spec.get("replicas") if isinstance(response_spec, dict) else None
    status_replicas = response_status.get("replicas") if isinstance(response_status, dict) else None
    selector = response_status.get("selector") if isinstance(response_status, dict) else None
    normalized_spec_replicas = (
        spec_replicas
        if isinstance(spec_replicas, int) and not isinstance(spec_replicas, bool) and spec_replicas >= 0
        else None
    )
    normalized_status_replicas = (
        status_replicas
        if isinstance(status_replicas, int) and not isinstance(status_replicas, bool) and status_replicas >= 0
        else None
    )
    result.update(
        {
            "observation_result": "observed",
            "scale_spec_replicas": normalized_spec_replicas,
            "scale_status_replicas": normalized_status_replicas,
            "desired_worker_count": normalized_spec_replicas,
            "current_worker_count": normalized_status_replicas,
            "scale_selector_present": isinstance(selector, str) and bool(selector.strip()),
            "scale_selector_hash_prefix": _stable_hash_prefix(selector) if isinstance(selector, str) else None,
        }
    )
    return result


def search_index_worker_fleet_target_kubernetes_scale_reconciliation_profile(
    *,
    desired_worker_count: int,
    kubernetes_api_server_url: str | None,
    kubernetes_namespace: str | None,
    kubernetes_deployment_name: str | None,
    kubernetes_bearer_token_env: str | None = None,
    kubernetes_bearer_token_file: str | None = None,
    kubernetes_insecure_skip_tls_verify: bool = False,
    kubernetes_timeout_seconds: int = 10,
    http_client_factory: Callable[..., object] = httpx.Client,
) -> dict[str, object]:
    if (
        isinstance(desired_worker_count, bool)
        or not isinstance(desired_worker_count, int)
        or not 0 <= desired_worker_count <= 100_000
    ):
        raise ValueError("desired_worker_count must be between 0 and 100000")

    current_profile = search_index_worker_fleet_target_kubernetes_scale_current_profile(
        kubernetes_api_server_url=kubernetes_api_server_url,
        kubernetes_namespace=kubernetes_namespace,
        kubernetes_deployment_name=kubernetes_deployment_name,
        kubernetes_bearer_token_env=kubernetes_bearer_token_env,
        kubernetes_bearer_token_file=kubernetes_bearer_token_file,
        kubernetes_insecure_skip_tls_verify=kubernetes_insecure_skip_tls_verify,
        kubernetes_timeout_seconds=kubernetes_timeout_seconds,
        http_client_factory=http_client_factory,
    )
    spec_replicas = current_profile.get("scale_spec_replicas")
    status_replicas = current_profile.get("scale_status_replicas")
    normalized_spec_replicas = (
        spec_replicas
        if isinstance(spec_replicas, int) and not isinstance(spec_replicas, bool) and spec_replicas >= 0
        else None
    )
    normalized_status_replicas = (
        status_replicas
        if isinstance(status_replicas, int) and not isinstance(status_replicas, bool) and status_replicas >= 0
        else None
    )

    reconciliation_result = "observation_failed"
    would_patch_kubernetes_scale: bool | None = None
    can_determine_patch_required = False
    if current_profile.get("observation_result") == "observed":
        if normalized_spec_replicas is None:
            reconciliation_result = "scale_observation_incomplete"
        elif normalized_spec_replicas != desired_worker_count:
            reconciliation_result = "patch_required"
            would_patch_kubernetes_scale = True
            can_determine_patch_required = True
        elif normalized_status_replicas is None:
            reconciliation_result = "spec_at_desired_status_unknown"
            would_patch_kubernetes_scale = False
            can_determine_patch_required = True
        elif normalized_status_replicas != desired_worker_count:
            reconciliation_result = "status_converging"
            would_patch_kubernetes_scale = False
            can_determine_patch_required = True
        else:
            reconciliation_result = "at_desired"
            would_patch_kubernetes_scale = False
            can_determine_patch_required = True

    return {
        "profile": "search-index-worker-fleet-target-kubernetes-scale-reconciliation-profile-v1",
        "reconciliation_result": reconciliation_result,
        "desired_worker_count": desired_worker_count,
        "observed_scale_spec_replicas": normalized_spec_replicas,
        "observed_scale_status_replicas": normalized_status_replicas,
        "replica_delta_from_spec": desired_worker_count - normalized_spec_replicas
        if normalized_spec_replicas is not None
        else None,
        "replica_delta_from_status": desired_worker_count - normalized_status_replicas
        if normalized_status_replicas is not None
        else None,
        "can_determine_patch_required": can_determine_patch_required,
        "would_patch_kubernetes_scale": would_patch_kubernetes_scale,
        "kubernetes_current_observation_result": current_profile.get("observation_result"),
        "kubernetes_current_error_kind": current_profile.get("error_kind"),
        "kubernetes_api_called": current_profile.get("kubernetes_api_called") is True,
        "kubernetes_scale_mutation": False,
        "worker_process_mutation": False,
        "kubernetes_http_status_code": current_profile.get("kubernetes_http_status_code"),
        "kubernetes_api_server_url_hash_prefix": current_profile.get("kubernetes_api_server_url_hash_prefix"),
        "kubernetes_scale_endpoint_hash_prefix": current_profile.get("kubernetes_scale_endpoint_hash_prefix"),
        "kubernetes_scale_target_hash_prefix": current_profile.get("kubernetes_scale_target_hash_prefix"),
        "kubernetes_namespace_hash_prefix": current_profile.get("kubernetes_namespace_hash_prefix"),
        "kubernetes_deployment_name_hash_prefix": current_profile.get("kubernetes_deployment_name_hash_prefix"),
        "kubernetes_tls_verified": current_profile.get("kubernetes_tls_verified"),
        "kubernetes_bearer_token_configured": current_profile.get("kubernetes_bearer_token_configured"),
        "kubernetes_bearer_token_source": current_profile.get("kubernetes_bearer_token_source"),
        "kubernetes_bearer_token_file_hash_prefix": current_profile.get(
            "kubernetes_bearer_token_file_hash_prefix"
        ),
        "scale_selector_present": current_profile.get("scale_selector_present") is True,
        "scale_selector_hash_prefix": current_profile.get("scale_selector_hash_prefix"),
        "execution_policy": {
            "reconciliation_profile_only": True,
            "uses_kubernetes_scale_current_profile": True,
            "scale_observation_only": True,
            "does_not_mutate_kubernetes_scale": True,
            "does_not_claim_target": True,
            "does_not_complete_target": True,
            "raw_kubernetes_api_server_url_returned": False,
            "raw_bearer_token_returned": False,
            "raw_bearer_token_file_path_returned": False,
            "raw_scale_selector_returned": False,
            "raw_claim_token_returned": False,
            "mounted_token_file_supported": True,
        },
        "limitations": [
            "kubernetes_scale_reconciliation_profile",
            "hpa_control_loop_evidence_only",
            "kubernetes_scale_current_profile_dependency",
            "kubernetes_scale_subresource_get_only",
            "scale_observation_only",
            "mounted_bearer_token_file_supported",
            "not_hpa_adapter",
            "not_autoscaler",
            "not_worker_membership_registry",
            "not_worker_process_probe",
            "not_worker_process_mutation",
            "raw_kubernetes_api_server_url_not_returned",
            "raw_bearer_token_not_returned",
            "raw_scale_selector_not_returned",
        ],
    }


def search_index_worker_fleet_target_kubernetes_scale_control_loop_profile(
    *,
    desired_worker_count: int,
    kubernetes_api_server_url: str | None,
    kubernetes_namespace: str | None,
    kubernetes_deployment_name: str | None,
    kubernetes_bearer_token_env: str | None = None,
    kubernetes_bearer_token_file: str | None = None,
    require_bearer_token: bool = False,
    kubernetes_insecure_skip_tls_verify: bool = False,
    kubernetes_timeout_seconds: int = 10,
    http_client_factory: Callable[..., object] = httpx.Client,
) -> dict[str, object]:
    if (
        isinstance(desired_worker_count, bool)
        or not isinstance(desired_worker_count, int)
        or not 0 <= desired_worker_count <= 100_000
    ):
        raise ValueError("desired_worker_count must be between 0 and 100000")
    if not isinstance(require_bearer_token, bool):
        raise ValueError("require_bearer_token must be a boolean")

    readiness_profile = search_index_worker_fleet_target_kubernetes_scale_readiness_profile(
        kubernetes_api_server_url=kubernetes_api_server_url,
        kubernetes_namespace=kubernetes_namespace,
        kubernetes_deployment_name=kubernetes_deployment_name,
        kubernetes_bearer_token_env=kubernetes_bearer_token_env,
        kubernetes_bearer_token_file=kubernetes_bearer_token_file,
        require_bearer_token=require_bearer_token,
        kubernetes_insecure_skip_tls_verify=kubernetes_insecure_skip_tls_verify,
        kubernetes_timeout_seconds=kubernetes_timeout_seconds,
    )
    readiness_status = readiness_profile.get("readiness_status")
    blockers = readiness_profile.get("blockers")
    warnings = readiness_profile.get("warnings")
    normalized_blockers = list(blockers) if isinstance(blockers, list) else []
    normalized_warnings = list(warnings) if isinstance(warnings, list) else []

    rbac_check: dict[str, object] | None = None
    reconciliation_profile: dict[str, object] | None = None
    control_loop_result = "blocked_by_readiness"
    recommended_action = "fix_readiness_blockers"

    if readiness_status != "blocked":
        rbac_check = check_search_index_worker_fleet_target_kubernetes_scale_rbac(
            kubernetes_api_server_url=kubernetes_api_server_url,
            kubernetes_namespace=kubernetes_namespace,
            kubernetes_deployment_name=kubernetes_deployment_name,
            kubernetes_bearer_token_env=kubernetes_bearer_token_env,
            kubernetes_bearer_token_file=kubernetes_bearer_token_file,
            kubernetes_insecure_skip_tls_verify=kubernetes_insecure_skip_tls_verify,
            kubernetes_timeout_seconds=kubernetes_timeout_seconds,
            http_client_factory=http_client_factory,
        )
        rbac_check_result = rbac_check.get("check_result")
        if rbac_check_result == "allowed":
            reconciliation_profile = search_index_worker_fleet_target_kubernetes_scale_reconciliation_profile(
                desired_worker_count=desired_worker_count,
                kubernetes_api_server_url=kubernetes_api_server_url,
                kubernetes_namespace=kubernetes_namespace,
                kubernetes_deployment_name=kubernetes_deployment_name,
                kubernetes_bearer_token_env=kubernetes_bearer_token_env,
                kubernetes_bearer_token_file=kubernetes_bearer_token_file,
                kubernetes_insecure_skip_tls_verify=kubernetes_insecure_skip_tls_verify,
                kubernetes_timeout_seconds=kubernetes_timeout_seconds,
                http_client_factory=http_client_factory,
            )
            reconciliation_result = reconciliation_profile.get("reconciliation_result")
            if reconciliation_result == "patch_required":
                control_loop_result = "patch_scale"
                recommended_action = "patch_kubernetes_scale"
            elif reconciliation_result == "status_converging":
                control_loop_result = "wait_for_status_convergence"
                recommended_action = "wait_for_status_convergence"
            elif reconciliation_result == "at_desired":
                control_loop_result = "hold_at_desired"
                recommended_action = "hold"
            elif reconciliation_result == "spec_at_desired_status_unknown":
                control_loop_result = "hold_spec_at_desired_status_unknown"
                recommended_action = "observe_status"
            elif reconciliation_result == "scale_observation_incomplete":
                control_loop_result = "scale_observation_incomplete"
                recommended_action = "inspect_scale_response"
            else:
                control_loop_result = "observation_failed"
                recommended_action = "inspect_scale_observation"
        elif rbac_check_result == "denied":
            control_loop_result = "blocked_by_rbac"
            recommended_action = "fix_kubernetes_rbac"
        else:
            control_loop_result = "rbac_check_failed"
            recommended_action = "inspect_kubernetes_rbac_check"

    would_patch_kubernetes_scale = (
        reconciliation_profile.get("would_patch_kubernetes_scale") if reconciliation_profile is not None else None
    )
    can_patch_kubernetes_scale = (
        readiness_status != "blocked"
        and rbac_check is not None
        and rbac_check.get("check_result") == "allowed"
        and would_patch_kubernetes_scale is True
    )

    return {
        "profile": "search-index-worker-fleet-target-kubernetes-scale-control-loop-profile-v1",
        "control_loop_result": control_loop_result,
        "recommended_action": recommended_action,
        "desired_worker_count": desired_worker_count,
        "readiness_status": readiness_status,
        "readiness_blockers": normalized_blockers,
        "readiness_warnings": normalized_warnings,
        "rbac_check_result": rbac_check.get("check_result") if rbac_check is not None else None,
        "rbac_allowed_verbs": rbac_check.get("allowed_verbs") if rbac_check is not None else [],
        "rbac_denied_verbs": rbac_check.get("denied_verbs") if rbac_check is not None else [],
        "rbac_failed_verbs": rbac_check.get("failed_verbs") if rbac_check is not None else [],
        "reconciliation_result": (
            reconciliation_profile.get("reconciliation_result") if reconciliation_profile is not None else None
        ),
        "observed_scale_spec_replicas": (
            reconciliation_profile.get("observed_scale_spec_replicas")
            if reconciliation_profile is not None
            else None
        ),
        "observed_scale_status_replicas": (
            reconciliation_profile.get("observed_scale_status_replicas")
            if reconciliation_profile is not None
            else None
        ),
        "replica_delta_from_spec": (
            reconciliation_profile.get("replica_delta_from_spec") if reconciliation_profile is not None else None
        ),
        "replica_delta_from_status": (
            reconciliation_profile.get("replica_delta_from_status") if reconciliation_profile is not None else None
        ),
        "can_determine_patch_required": (
            reconciliation_profile.get("can_determine_patch_required") is True
            if reconciliation_profile is not None
            else False
        ),
        "would_patch_kubernetes_scale": would_patch_kubernetes_scale,
        "can_patch_kubernetes_scale": can_patch_kubernetes_scale,
        "kubernetes_rbac_api_called": rbac_check.get("kubernetes_api_called") is True
        if rbac_check is not None
        else False,
        "kubernetes_scale_api_called": reconciliation_profile.get("kubernetes_api_called") is True
        if reconciliation_profile is not None
        else False,
        "kubernetes_scale_mutation": False,
        "worker_process_mutation": False,
        "kubernetes_current_error_kind": (
            reconciliation_profile.get("kubernetes_current_error_kind")
            if reconciliation_profile is not None
            else None
        ),
        "kubernetes_http_status_code": (
            reconciliation_profile.get("kubernetes_http_status_code")
            if reconciliation_profile is not None
            else None
        ),
        "kubernetes_api_server_url_hash_prefix": readiness_profile.get("kubernetes_api_server_url_hash_prefix"),
        "kubernetes_scale_endpoint_hash_prefix": readiness_profile.get("kubernetes_scale_endpoint_hash_prefix"),
        "kubernetes_scale_target_hash_prefix": readiness_profile.get("kubernetes_scale_target_hash_prefix"),
        "kubernetes_namespace_hash_prefix": readiness_profile.get("kubernetes_namespace_hash_prefix"),
        "kubernetes_deployment_name_hash_prefix": readiness_profile.get("kubernetes_deployment_name_hash_prefix"),
        "kubernetes_tls_verified": readiness_profile.get("kubernetes_tls_verified"),
        "kubernetes_bearer_token_configured": readiness_profile.get("kubernetes_bearer_token_configured"),
        "kubernetes_bearer_token_source": readiness_profile.get("kubernetes_bearer_token_source"),
        "kubernetes_bearer_token_file_hash_prefix": readiness_profile.get(
            "kubernetes_bearer_token_file_hash_prefix"
        ),
        "required_kubernetes_rbac": readiness_profile.get("required_kubernetes_rbac"),
        "execution_policy": {
            "control_loop_profile_only": True,
            "readiness_check_before_kubernetes_api": True,
            "uses_kubernetes_scale_readiness_profile": True,
            "uses_kubernetes_self_subject_access_review": rbac_check is not None,
            "uses_kubernetes_scale_reconciliation_profile": reconciliation_profile is not None,
            "does_not_mutate_kubernetes_scale": True,
            "does_not_claim_target": True,
            "does_not_complete_target": True,
            "raw_kubernetes_api_server_url_returned": False,
            "raw_bearer_token_returned": False,
            "raw_bearer_token_file_path_returned": False,
            "raw_scale_selector_returned": False,
            "raw_claim_token_returned": False,
            "mounted_token_file_supported": True,
        },
        "limitations": [
            "kubernetes_scale_control_loop_profile",
            "evidence_only_control_loop",
            "kubernetes_scale_readiness_profile_dependency",
            "kubernetes_self_subject_access_review_only",
            "kubernetes_scale_reconciliation_profile",
            "hpa_control_loop_evidence_only",
            "kubernetes_scale_subresource_get_only",
            "scale_observation_only",
            "mounted_bearer_token_file_supported",
            "not_kubernetes_scale_patch_executor",
            "not_hpa_adapter",
            "not_autoscaler",
            "not_worker_membership_registry",
            "not_worker_process_probe",
            "not_worker_process_mutation",
            "raw_kubernetes_api_server_url_not_returned",
            "raw_bearer_token_not_returned",
            "raw_scale_selector_not_returned",
        ],
    }


def search_index_worker_fleet_target_kubernetes_scale_control_loop_apply(
    *,
    desired_worker_count: int,
    kubernetes_api_server_url: str | None,
    kubernetes_namespace: str | None,
    kubernetes_deployment_name: str | None,
    apply: bool = False,
    kubernetes_bearer_token_env: str | None = None,
    kubernetes_bearer_token_file: str | None = None,
    require_bearer_token: bool = False,
    kubernetes_insecure_skip_tls_verify: bool = False,
    kubernetes_timeout_seconds: int = 10,
    http_client_factory: Callable[..., object] = httpx.Client,
) -> dict[str, object]:
    if (
        isinstance(desired_worker_count, bool)
        or not isinstance(desired_worker_count, int)
        or not 0 <= desired_worker_count <= 100_000
    ):
        raise ValueError("desired_worker_count must be between 0 and 100000")
    if not isinstance(apply, bool):
        raise ValueError("apply must be a boolean")

    control_loop_profile = search_index_worker_fleet_target_kubernetes_scale_control_loop_profile(
        desired_worker_count=desired_worker_count,
        kubernetes_api_server_url=kubernetes_api_server_url,
        kubernetes_namespace=kubernetes_namespace,
        kubernetes_deployment_name=kubernetes_deployment_name,
        kubernetes_bearer_token_env=kubernetes_bearer_token_env,
        kubernetes_bearer_token_file=kubernetes_bearer_token_file,
        require_bearer_token=require_bearer_token,
        kubernetes_insecure_skip_tls_verify=kubernetes_insecure_skip_tls_verify,
        kubernetes_timeout_seconds=kubernetes_timeout_seconds,
        http_client_factory=http_client_factory,
    )
    control_loop_result = control_loop_profile.get("control_loop_result")
    can_patch_kubernetes_scale = control_loop_profile.get("can_patch_kubernetes_scale") is True
    patch_result: dict[str, object] | None = None
    kubernetes_patch_executed = False
    apply_result = "skipped"
    error_kind: object | None = None
    observed_worker_count: object | None = control_loop_profile.get("observed_scale_status_replicas")

    if can_patch_kubernetes_scale and not apply:
        apply_result = "dry_run_patch_required"
    elif can_patch_kubernetes_scale and apply:
        patch_target = {
            "worker_group": "kubernetes-scale-control-loop",
            "orchestration_action": "scale_search_index_workers",
            "desired_worker_count": desired_worker_count,
            "current_worker_count": control_loop_profile.get("observed_scale_status_replicas"),
            "target_key_hash_prefix": control_loop_profile.get("kubernetes_scale_target_hash_prefix"),
        }
        patch_result = apply_search_index_worker_fleet_target_kubernetes_scale(
            target=patch_target,
            kubernetes_api_server_url=kubernetes_api_server_url,
            kubernetes_namespace=kubernetes_namespace,
            kubernetes_deployment_name=kubernetes_deployment_name,
            kubernetes_bearer_token_env=kubernetes_bearer_token_env,
            kubernetes_bearer_token_file=kubernetes_bearer_token_file,
            kubernetes_insecure_skip_tls_verify=kubernetes_insecure_skip_tls_verify,
            kubernetes_timeout_seconds=kubernetes_timeout_seconds,
            http_client_factory=http_client_factory,
        )
        kubernetes_patch_executed = patch_result.get("kubernetes_api_called") is True
        apply_result = str(patch_result.get("application_result") or "failed")
        error_kind = patch_result.get("error_kind")
        observed_worker_count = patch_result.get("observed_worker_count")
    elif control_loop_result == "blocked_by_readiness":
        apply_result = "blocked_by_readiness"
    elif control_loop_result == "blocked_by_rbac":
        apply_result = "blocked_by_rbac"
    elif control_loop_result == "rbac_check_failed":
        apply_result = "rbac_check_failed"
    elif control_loop_result == "observation_failed":
        apply_result = "observation_failed"
        error_kind = control_loop_profile.get("kubernetes_current_error_kind")
    elif control_loop_result == "scale_observation_incomplete":
        apply_result = "scale_observation_incomplete"
    elif control_loop_result in {
        "wait_for_status_convergence",
        "hold_at_desired",
        "hold_spec_at_desired_status_unknown",
    }:
        apply_result = "not_required"

    return {
        "profile": "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply-v1",
        "apply_result": apply_result,
        "apply_requested": apply,
        "kubernetes_patch_executed": kubernetes_patch_executed,
        "control_loop_result": control_loop_result,
        "recommended_action": control_loop_profile.get("recommended_action"),
        "desired_worker_count": desired_worker_count,
        "observed_worker_count": observed_worker_count
        if isinstance(observed_worker_count, int) and not isinstance(observed_worker_count, bool)
        else None,
        "observed_scale_spec_replicas": control_loop_profile.get("observed_scale_spec_replicas"),
        "observed_scale_status_replicas": control_loop_profile.get("observed_scale_status_replicas"),
        "replica_delta_from_spec": control_loop_profile.get("replica_delta_from_spec"),
        "replica_delta_from_status": control_loop_profile.get("replica_delta_from_status"),
        "readiness_status": control_loop_profile.get("readiness_status"),
        "readiness_blockers": control_loop_profile.get("readiness_blockers"),
        "readiness_warnings": control_loop_profile.get("readiness_warnings"),
        "rbac_check_result": control_loop_profile.get("rbac_check_result"),
        "rbac_allowed_verbs": control_loop_profile.get("rbac_allowed_verbs"),
        "rbac_denied_verbs": control_loop_profile.get("rbac_denied_verbs"),
        "rbac_failed_verbs": control_loop_profile.get("rbac_failed_verbs"),
        "reconciliation_result": control_loop_profile.get("reconciliation_result"),
        "can_patch_kubernetes_scale": can_patch_kubernetes_scale,
        "would_patch_kubernetes_scale": control_loop_profile.get("would_patch_kubernetes_scale"),
        "kubernetes_rbac_api_called": control_loop_profile.get("kubernetes_rbac_api_called") is True,
        "kubernetes_scale_api_called": control_loop_profile.get("kubernetes_scale_api_called") is True,
        "kubernetes_patch_http_status_code": patch_result.get("kubernetes_http_status_code")
        if patch_result is not None
        else None,
        "kubernetes_scale_mutation": patch_result.get("kubernetes_scale_mutation") is True
        if patch_result is not None
        else False,
        "worker_process_mutation": False,
        "error_kind": error_kind,
        "kubernetes_api_server_url_hash_prefix": control_loop_profile.get("kubernetes_api_server_url_hash_prefix"),
        "kubernetes_scale_endpoint_hash_prefix": control_loop_profile.get("kubernetes_scale_endpoint_hash_prefix"),
        "kubernetes_scale_target_hash_prefix": control_loop_profile.get("kubernetes_scale_target_hash_prefix"),
        "kubernetes_namespace_hash_prefix": control_loop_profile.get("kubernetes_namespace_hash_prefix"),
        "kubernetes_deployment_name_hash_prefix": control_loop_profile.get(
            "kubernetes_deployment_name_hash_prefix"
        ),
        "kubernetes_tls_verified": control_loop_profile.get("kubernetes_tls_verified"),
        "kubernetes_bearer_token_configured": control_loop_profile.get("kubernetes_bearer_token_configured"),
        "kubernetes_bearer_token_source": control_loop_profile.get("kubernetes_bearer_token_source"),
        "kubernetes_bearer_token_file_hash_prefix": control_loop_profile.get(
            "kubernetes_bearer_token_file_hash_prefix"
        ),
        "execution_policy": {
            "single_shot_control_loop_apply": True,
            "explicit_apply_required": True,
            "uses_kubernetes_scale_control_loop_profile": True,
            "patch_only_when_control_loop_recommends_patch": True,
            "does_not_claim_target": True,
            "does_not_complete_target": True,
            "raw_kubernetes_api_server_url_returned": False,
            "raw_bearer_token_returned": False,
            "raw_bearer_token_file_path_returned": False,
            "raw_scale_selector_returned": False,
            "raw_claim_token_returned": False,
            "mounted_token_file_supported": True,
        },
        "limitations": [
            "kubernetes_scale_control_loop_apply",
            "single_shot_kubernetes_scale_patch_executor",
            "explicit_apply_required",
            "kubernetes_scale_control_loop_profile_dependency",
            "kubernetes_self_subject_access_review_only",
            "kubernetes_scale_reconciliation_profile",
            "kubernetes_scale_subresource_only",
            "mounted_bearer_token_file_supported",
            "not_hpa_adapter",
            "not_autoscaler",
            "not_distributed_target_applier",
            "not_target_ledger_claim",
            "not_target_completion",
            "not_secret_manager",
            "not_worker_membership_registry",
            "not_worker_process_probe",
            "not_worker_process_mutation",
            "raw_kubernetes_api_server_url_not_returned",
            "raw_bearer_token_not_returned",
            "raw_scale_selector_not_returned",
        ],
    }


def apply_search_index_worker_fleet_target_kubernetes_scale_control_loop(
    *,
    target: object,
    kubernetes_api_server_url: str | None,
    kubernetes_namespace: str | None,
    kubernetes_deployment_name: str | None,
    claim: dict[str, object] | None = None,
    apply: bool = True,
    kubernetes_bearer_token_env: str | None = None,
    kubernetes_bearer_token_file: str | None = None,
    require_bearer_token: bool = False,
    kubernetes_insecure_skip_tls_verify: bool = False,
    kubernetes_timeout_seconds: int = 10,
    http_client_factory: Callable[..., object] = httpx.Client,
) -> dict[str, object]:
    target_payload = target if isinstance(target, dict) else {}
    desired_worker_count = target_payload.get("desired_worker_count")
    current_worker_count = target_payload.get("current_worker_count")
    normalized_current_worker_count = (
        current_worker_count
        if isinstance(current_worker_count, int)
        and not isinstance(current_worker_count, bool)
        and current_worker_count >= 0
        else None
    )
    target_id = claim.get("target_id") if isinstance(claim, dict) else None
    target_key_hash_prefix = target_payload.get("target_key_hash_prefix")
    result: dict[str, object] = {
        "profile": "search-index-worker-fleet-target-kubernetes-scale-control-loop-target-apply-v1",
        "application_backend": "kubernetes_deployment_scale_control_loop",
        "application_result": "failed",
        "completion_status": "failed",
        "target_id": target_id if isinstance(target_id, int) and not isinstance(target_id, bool) else None,
        "target_key_hash_prefix": target_key_hash_prefix if isinstance(target_key_hash_prefix, str) else None,
        "worker_group": target_payload.get("worker_group") if isinstance(target_payload.get("worker_group"), str) else None,
        "orchestration_action": target_payload.get("orchestration_action")
        if isinstance(target_payload.get("orchestration_action"), str)
        else None,
        "desired_worker_count": desired_worker_count
        if isinstance(desired_worker_count, int) and not isinstance(desired_worker_count, bool)
        else None,
        "current_worker_count": normalized_current_worker_count,
        "observed_worker_count": None,
        "error_kind": None,
        "control_loop_result": None,
        "control_loop_apply_result": None,
        "kubernetes_api_called": False,
        "kubernetes_rbac_api_called": False,
        "kubernetes_scale_api_called": False,
        "kubernetes_patch_executed": False,
        "kubernetes_scale_mutation": False,
        "worker_process_mutation": False,
        "raw_bearer_token_returned": False,
        "raw_bearer_token_file_path_returned": False,
        "raw_claim_token_returned": False,
    }
    if (
        not isinstance(desired_worker_count, int)
        or isinstance(desired_worker_count, bool)
        or not 0 <= desired_worker_count <= 100_000
    ):
        result["error_kind"] = "desired_worker_count_invalid"
        return result

    control_loop_apply = search_index_worker_fleet_target_kubernetes_scale_control_loop_apply(
        desired_worker_count=desired_worker_count,
        apply=apply,
        kubernetes_api_server_url=kubernetes_api_server_url,
        kubernetes_namespace=kubernetes_namespace,
        kubernetes_deployment_name=kubernetes_deployment_name,
        kubernetes_bearer_token_env=kubernetes_bearer_token_env,
        kubernetes_bearer_token_file=kubernetes_bearer_token_file,
        require_bearer_token=require_bearer_token,
        kubernetes_insecure_skip_tls_verify=kubernetes_insecure_skip_tls_verify,
        kubernetes_timeout_seconds=kubernetes_timeout_seconds,
        http_client_factory=http_client_factory,
    )
    apply_result = control_loop_apply.get("apply_result")
    error_kind = control_loop_apply.get("error_kind")
    completion_status = "failed"
    application_result = "failed"
    if apply_result == "applied":
        completion_status = "applied"
        application_result = "applied"
    elif apply_result == "not_required":
        completion_status = "applied"
        application_result = "already_at_desired"
    elif apply_result == "dry_run_patch_required":
        completion_status = "rejected"
        application_result = "dry_run"
        error_kind = "dry_run_not_applied"
    elif isinstance(apply_result, str) and apply_result:
        error_kind = error_kind if isinstance(error_kind, str) and error_kind else apply_result

    result.update(
        {
            "application_result": application_result,
            "completion_status": completion_status,
            "observed_worker_count": control_loop_apply.get("observed_worker_count")
            if isinstance(control_loop_apply.get("observed_worker_count"), int)
            and not isinstance(control_loop_apply.get("observed_worker_count"), bool)
            else None,
            "error_kind": error_kind if isinstance(error_kind, str) and error_kind else None,
            "control_loop_result": control_loop_apply.get("control_loop_result"),
            "control_loop_apply_result": apply_result if isinstance(apply_result, str) else None,
            "recommended_action": control_loop_apply.get("recommended_action"),
            "readiness_status": control_loop_apply.get("readiness_status"),
            "readiness_blockers": control_loop_apply.get("readiness_blockers"),
            "rbac_check_result": control_loop_apply.get("rbac_check_result"),
            "rbac_allowed_verbs": control_loop_apply.get("rbac_allowed_verbs"),
            "rbac_denied_verbs": control_loop_apply.get("rbac_denied_verbs"),
            "rbac_failed_verbs": control_loop_apply.get("rbac_failed_verbs"),
            "reconciliation_result": control_loop_apply.get("reconciliation_result"),
            "observed_scale_spec_replicas": control_loop_apply.get("observed_scale_spec_replicas"),
            "observed_scale_status_replicas": control_loop_apply.get("observed_scale_status_replicas"),
            "replica_delta_from_spec": control_loop_apply.get("replica_delta_from_spec"),
            "replica_delta_from_status": control_loop_apply.get("replica_delta_from_status"),
            "kubernetes_api_called": control_loop_apply.get("kubernetes_rbac_api_called") is True
            or control_loop_apply.get("kubernetes_scale_api_called") is True
            or control_loop_apply.get("kubernetes_patch_executed") is True,
            "kubernetes_rbac_api_called": control_loop_apply.get("kubernetes_rbac_api_called") is True,
            "kubernetes_scale_api_called": control_loop_apply.get("kubernetes_scale_api_called") is True,
            "kubernetes_patch_executed": control_loop_apply.get("kubernetes_patch_executed") is True,
            "kubernetes_patch_http_status_code": control_loop_apply.get("kubernetes_patch_http_status_code"),
            "kubernetes_scale_mutation": control_loop_apply.get("kubernetes_scale_mutation") is True,
            "kubernetes_api_server_url_hash_prefix": control_loop_apply.get(
                "kubernetes_api_server_url_hash_prefix"
            ),
            "kubernetes_scale_endpoint_hash_prefix": control_loop_apply.get(
                "kubernetes_scale_endpoint_hash_prefix"
            ),
            "kubernetes_scale_target_hash_prefix": control_loop_apply.get(
                "kubernetes_scale_target_hash_prefix"
            ),
            "kubernetes_bearer_token_source": control_loop_apply.get("kubernetes_bearer_token_source"),
            "kubernetes_bearer_token_file_hash_prefix": control_loop_apply.get(
                "kubernetes_bearer_token_file_hash_prefix"
            ),
            "control_loop_apply": _sanitize_public_payload(control_loop_apply),
        }
    )
    return result


def _advisory_lock_id(key: str) -> int:
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=False) & ((1 << 63) - 1)


def _try_acquire_transaction_advisory_lock(session: object, key: str) -> bool:
    execute = getattr(session, "execute", None)
    if not callable(execute):
        raise ValueError("session does not support advisory lock execution")
    result = execute(
        text("SELECT pg_try_advisory_xact_lock(:lock_id)"),
        {"lock_id": _advisory_lock_id(key)},
    )
    scalar_one = getattr(result, "scalar_one", None)
    if not callable(scalar_one):
        raise ValueError("advisory lock result does not support scalar_one")
    return bool(scalar_one())


def run_search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon(
    *,
    desired_worker_count: int,
    kubernetes_api_server_url: str | None,
    kubernetes_namespace: str | None,
    kubernetes_deployment_name: str | None,
    apply: bool = False,
    tick_interval_seconds: float = 30.0,
    max_ticks: int | None = None,
    kubernetes_bearer_token_env: str | None = None,
    kubernetes_bearer_token_file: str | None = None,
    require_bearer_token: bool = False,
    kubernetes_insecure_skip_tls_verify: bool = False,
    kubernetes_timeout_seconds: int = 10,
    apply_fn: Callable[..., dict[str, object]] = search_index_worker_fleet_target_kubernetes_scale_control_loop_apply,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    if (
        isinstance(desired_worker_count, bool)
        or not isinstance(desired_worker_count, int)
        or not 0 <= desired_worker_count <= 100_000
    ):
        raise ValueError("desired_worker_count must be between 0 and 100000")
    if not isinstance(apply, bool):
        raise ValueError("apply must be a boolean")
    if isinstance(tick_interval_seconds, bool) or tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")

    started_at = datetime.now(UTC)
    tick_count = 0
    apply_result_counts: dict[str, int] = {}
    control_loop_result_counts: dict[str, int] = {}
    patch_executed_count_total = 0
    scale_mutation_count_total = 0
    last_tick: object | None = None
    status = "stopped"

    try:
        while max_ticks is None or tick_count < max_ticks:
            tick = apply_fn(
                desired_worker_count=desired_worker_count,
                apply=apply,
                kubernetes_api_server_url=kubernetes_api_server_url,
                kubernetes_namespace=kubernetes_namespace,
                kubernetes_deployment_name=kubernetes_deployment_name,
                kubernetes_bearer_token_env=kubernetes_bearer_token_env,
                kubernetes_bearer_token_file=kubernetes_bearer_token_file,
                require_bearer_token=require_bearer_token,
                kubernetes_insecure_skip_tls_verify=kubernetes_insecure_skip_tls_verify,
                kubernetes_timeout_seconds=kubernetes_timeout_seconds,
            )
            safe_tick = _sanitize_public_payload(tick)
            last_tick = safe_tick
            tick_count += 1

            apply_result = tick.get("apply_result") if isinstance(tick, dict) else None
            apply_result_key = apply_result if isinstance(apply_result, str) and apply_result else "unknown"
            apply_result_counts[apply_result_key] = apply_result_counts.get(apply_result_key, 0) + 1

            control_loop_result = tick.get("control_loop_result") if isinstance(tick, dict) else None
            control_loop_result_key = (
                control_loop_result
                if isinstance(control_loop_result, str) and control_loop_result
                else "unknown"
            )
            control_loop_result_counts[control_loop_result_key] = (
                control_loop_result_counts.get(control_loop_result_key, 0) + 1
            )
            if isinstance(tick, dict) and tick.get("kubernetes_patch_executed") is True:
                patch_executed_count_total += 1
            if isinstance(tick, dict) and tick.get("kubernetes_scale_mutation") is True:
                scale_mutation_count_total += 1
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"

    stopped_at = datetime.now(UTC)
    return {
        "profile": "search-index-worker-fleet-target-kubernetes-scale-control-loop-daemon-run-v1",
        "status": status,
        "desired_worker_count": desired_worker_count,
        "apply_requested": apply,
        "tick_interval_seconds": tick_interval_seconds,
        "tick_count": tick_count,
        "apply_result_counts": apply_result_counts,
        "control_loop_result_counts": control_loop_result_counts,
        "patch_executed_count_total": patch_executed_count_total,
        "scale_mutation_count_total": scale_mutation_count_total,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "execution_policy": {
            "single_process_control_loop_daemon": True,
            "uses_single_shot_control_loop_apply": True,
            "explicit_apply_required": True,
            "patch_only_when_control_loop_recommends_patch": True,
            "does_not_claim_target": True,
            "does_not_complete_target": True,
            "raw_kubernetes_api_server_url_returned": False,
            "raw_bearer_token_returned": False,
            "raw_bearer_token_file_path_returned": False,
            "raw_scale_selector_returned": False,
            "raw_claim_token_returned": False,
            "mounted_token_file_supported": True,
        },
        "limitations": [
            "single_process_kubernetes_scale_control_loop_daemon",
            "uses_single_shot_kubernetes_scale_patch_executor",
            "explicit_apply_required",
            "not_hpa_adapter",
            "not_distributed_target_applier",
            "not_leader_election",
            "not_target_ledger_claim",
            "not_target_completion",
            "not_secret_manager",
            "not_worker_membership_registry",
            "not_worker_process_probe",
            "not_worker_process_mutation",
            "not_exactly_once_worker_runtime",
        ],
    }


def run_search_index_worker_fleet_target_applier_daemon(
    *,
    orchestrator_id: str = "search-worker-fleet-target-applier-local-0",
    worker_group: str | None = None,
    visibility_timeout_seconds: int = 300,
    tick_interval_seconds: float = 5.0,
    max_targets_per_tick: int = 1,
    max_ticks: int | None = None,
    dry_run: bool = True,
    complete_dry_run: bool = False,
    observed_worker_count: int | None = None,
    advisory_lock_key: str | None = None,
    claim_fn: Callable[..., dict[str, object]] = claim_next_search_index_worker_fleet_target,
    complete_fn: Callable[..., dict[str, object]] = complete_search_index_worker_fleet_target,
    target_apply_fn: Callable[..., dict[str, object]] | None = None,
    kubernetes_scale_apply_enabled: bool = False,
    kubernetes_scale_control_loop_apply_enabled: bool = False,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    orchestrator_id, normalized_worker_group = _validate_search_index_worker_fleet_target_applier_daemon_request(
        orchestrator_id=orchestrator_id,
        worker_group=worker_group,
        visibility_timeout_seconds=visibility_timeout_seconds,
        tick_interval_seconds=tick_interval_seconds,
        max_targets_per_tick=max_targets_per_tick,
        max_ticks=max_ticks,
        dry_run=dry_run,
        complete_dry_run=complete_dry_run,
        observed_worker_count=observed_worker_count,
    )
    if not isinstance(kubernetes_scale_apply_enabled, bool):
        raise ValueError("kubernetes_scale_apply_enabled must be a boolean")
    if not isinstance(kubernetes_scale_control_loop_apply_enabled, bool):
        raise ValueError("kubernetes_scale_control_loop_apply_enabled must be a boolean")
    if kubernetes_scale_control_loop_apply_enabled and not kubernetes_scale_apply_enabled:
        raise ValueError("kubernetes_scale_control_loop_apply_enabled requires kubernetes_scale_apply_enabled")
    if kubernetes_scale_apply_enabled and (dry_run or target_apply_fn is None):
        raise ValueError("kubernetes_scale_apply_enabled requires dry_run=False and target_apply_fn")
    normalized_advisory_lock_key = _optional_trimmed_text(advisory_lock_key)
    if normalized_advisory_lock_key is not None and len(normalized_advisory_lock_key) > 200:
        raise ValueError("advisory_lock_key must be <= 200 characters")
    session_factory = session_factory or SessionLocal
    effective_max_targets_per_tick = 1 if dry_run and not complete_dry_run else max_targets_per_tick

    started_at = datetime.now(UTC)
    advisory_lock_session: object | None = None
    advisory_lock_acquired: bool | None = None
    advisory_lock_skipped_count = 0
    tick_count = 0
    target_claim_call_count_total = 0
    claimed_target_count_total = 0
    completed_target_count_total = 0
    dry_run_target_count_total = 0
    dry_run_uncompleted_target_count_total = 0
    applied_target_count_total = 0
    failed_target_count_total = 0
    rejected_target_count_total = 0
    idle_tick_count_total = 0
    tick_result_counts: dict[str, int] = {}
    last_tick: object | None = None
    status = "stopped"
    target_apply_backend = "dry_run"
    if kubernetes_scale_control_loop_apply_enabled:
        target_apply_backend = "kubernetes_deployment_scale_control_loop"
    elif kubernetes_scale_apply_enabled:
        target_apply_backend = "kubernetes_deployment_scale_subresource"
    elif target_apply_fn is not None:
        target_apply_backend = "external_adapter_fn"

    def _call_with_session(
        fn: Callable[..., dict[str, object]],
        **kwargs: object,
    ) -> dict[str, object]:
        db = session_factory()
        try:
            result = fn(db, **kwargs)
            _commit_session(db)
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        return result

    def _completion_from_apply_result(
        apply_result: dict[str, object],
    ) -> tuple[str, int | None, str | None]:
        completion_status = apply_result.get("completion_status")
        if completion_status not in {"applied", "failed", "rejected"}:
            completion_status = "failed"
        apply_observed_worker_count = apply_result.get("observed_worker_count")
        normalized_observed_worker_count = (
            apply_observed_worker_count
            if isinstance(apply_observed_worker_count, int) and not isinstance(apply_observed_worker_count, bool)
            else observed_worker_count
        )
        error_kind = apply_result.get("error_kind")
        normalized_error_kind = str(error_kind) if isinstance(error_kind, str) and error_kind else None
        return str(completion_status), normalized_observed_worker_count, normalized_error_kind

    try:
        if normalized_advisory_lock_key is not None:
            advisory_lock_session = session_factory()
            advisory_lock_acquired = _try_acquire_transaction_advisory_lock(
                advisory_lock_session,
                normalized_advisory_lock_key,
            )
            if not advisory_lock_acquired:
                advisory_lock_skipped_count = 1
                status = "skipped_advisory_lock_busy"
                return {
                    "profile": "search-index-worker-fleet-target-applier-daemon-run-v1",
                    "status": status,
                    "orchestrator_id_hash_prefix": hashlib.sha256(orchestrator_id.encode("utf-8")).hexdigest()[:16],
                    "worker_group": normalized_worker_group,
                    "dry_run": dry_run,
                    "complete_dry_run": complete_dry_run,
                    "visibility_timeout_seconds": visibility_timeout_seconds,
                    "tick_interval_seconds": tick_interval_seconds,
                    "max_targets_per_tick": max_targets_per_tick,
                    "effective_max_targets_per_tick": effective_max_targets_per_tick,
                    "tick_count": 0,
                    "target_claim_call_count_total": 0,
                    "claimed_target_count_total": 0,
                    "completed_target_count_total": 0,
                    "dry_run_target_count_total": 0,
                    "dry_run_uncompleted_target_count_total": 0,
                    "applied_target_count_total": 0,
                    "failed_target_count_total": 0,
                    "rejected_target_count_total": 0,
                    "idle_tick_count_total": 0,
                    "tick_result_counts": {"advisory_lock_busy": 1},
                    "started_at": started_at.isoformat(),
                    "stopped_at": datetime.now(UTC).isoformat(),
                    "last_tick": {
                        "profile": "search-index-worker-fleet-target-applier-daemon-tick-v1",
                        "claim_result": "skipped",
                        "application_result": "advisory_lock_busy",
                    },
                    "advisory_lock": {
                        "enabled": True,
                        "key_hash_prefix": _stable_hash_prefix(normalized_advisory_lock_key),
                        "acquired": False,
                        "skipped_count": advisory_lock_skipped_count,
                        "postgres_transaction_scope": True,
                    },
                    "execution_policy": {
                        "target_ledger": "search_index_worker_fleet_targets",
                        "target_claim": "claim_next_search_index_worker_fleet_target",
                        "target_completion": "complete_search_index_worker_fleet_target",
                        "single_process_target_applier_daemon": True,
                        "dry_run_default": True,
                        "dry_run_leaves_claim_for_reclaim_unless_complete_dry_run": dry_run and not complete_dry_run,
                        "bounded_targets_per_tick": True,
                        "external_adapter_fn_configured": target_apply_fn is not None,
                        "target_apply_backend": target_apply_backend,
                        "kubernetes_scale_apply_enabled": kubernetes_scale_apply_enabled,
                        "kubernetes_scale_control_loop_apply_enabled": kubernetes_scale_control_loop_apply_enabled,
                        "kubernetes_api_called_by_webarchiver": False,
                        "advisory_lock_enabled": True,
                        "advisory_lock_required_before_claim": True,
                        "worker_process_probe": False,
                        "worker_process_mutation_by_webarchiver": False,
                        "raw_orchestrator_id_returned": False,
                    },
                    "limitations": [
                        "single_process_search_index_worker_fleet_target_applier_daemon",
                        "postgres_transaction_advisory_lock_guard",
                        "advisory_lock_only",
                        "not_leader_election",
                        "not_distributed_target_applier",
                        "not_hpa_adapter",
                        "not_autoscaler",
                        "not_worker_membership_registry",
                        "not_worker_process_probe",
                        "not_worker_process_mutation",
                        "not_exactly_once_worker_runtime",
                    ],
                }
        while max_ticks is None or tick_count < max_ticks:
            tick_count += 1
            targets_processed_this_tick = 0
            for _target_index in range(effective_max_targets_per_tick):
                claim = _call_with_session(
                    claim_fn,
                    orchestrator_id=orchestrator_id,
                    worker_group=normalized_worker_group,
                    visibility_timeout_seconds=visibility_timeout_seconds,
                )
                target_claim_call_count_total += 1
                claim_result = claim.get("claim_result")
                if not isinstance(claim_result, str) or not claim_result:
                    claim_result = "unknown"
                if claim_result != "claimed":
                    if targets_processed_this_tick == 0 and claim_result == "no_pending_target":
                        idle_tick_count_total += 1
                    tick_result_counts[claim_result] = tick_result_counts.get(claim_result, 0) + 1
                    last_tick = {
                        "profile": "search-index-worker-fleet-target-applier-daemon-tick-v1",
                        "claim_result": claim_result,
                        "application_result": "idle" if claim_result == "no_pending_target" else "not_claimed",
                        "claim": _sanitize_public_payload(claim),
                    }
                    break
                claimed_target_count_total += 1
                targets_processed_this_tick += 1
                target_id = claim.get("target_id")
                claim_token = claim.get("claim_token")
                if not isinstance(target_id, int) or isinstance(target_id, bool) or not isinstance(claim_token, str):
                    raise ValueError("claimed search index worker fleet target did not include target_id and claim_token")

                completion: dict[str, object] | None = None
                application_result = "dry_run"
                apply_result: dict[str, object] = {
                    "profile": "search-index-worker-fleet-target-applier-result-v1",
                    "application_result": "dry_run",
                    "completion_status": "rejected",
                    "observed_worker_count": observed_worker_count,
                    "error_kind": "dry_run_not_applied",
                    "kubernetes_api_called": False,
                    "worker_process_mutation": False,
                }
                if dry_run:
                    dry_run_target_count_total += 1
                    if complete_dry_run:
                        completion = _call_with_session(
                            complete_fn,
                            target_id=target_id,
                            orchestrator_id=orchestrator_id,
                            claim_token=claim_token,
                            completion_status="rejected",
                            observed_worker_count=observed_worker_count,
                            error_kind="dry_run_not_applied",
                        )
                    else:
                        dry_run_uncompleted_target_count_total += 1
                else:
                    if target_apply_fn is None:
                        apply_result = {
                            "profile": "search-index-worker-fleet-target-applier-result-v1",
                            "application_result": "failed",
                            "completion_status": "failed",
                            "observed_worker_count": observed_worker_count,
                            "error_kind": "target_apply_fn_not_configured",
                            "kubernetes_api_called": False,
                            "worker_process_mutation": False,
                        }
                    else:
                        apply_result = target_apply_fn(target=claim.get("target"), claim=claim)
                    application_result = str(apply_result.get("application_result") or "unknown")
                    completion_status, complete_observed_worker_count, error_kind = _completion_from_apply_result(
                        apply_result
                    )
                    completion = _call_with_session(
                        complete_fn,
                        target_id=target_id,
                        orchestrator_id=orchestrator_id,
                        claim_token=claim_token,
                        completion_status=completion_status,
                        observed_worker_count=complete_observed_worker_count,
                        error_kind=error_kind,
                    )

                tick_result = application_result
                if completion is not None:
                    completed_target_count_total += 1
                    completion_status = completion.get("completion_status")
                    if completion_status == "applied":
                        applied_target_count_total += 1
                    elif completion_status == "failed":
                        failed_target_count_total += 1
                    elif completion_status == "rejected":
                        rejected_target_count_total += 1
                    tick_result = f"completed_{completion_status}" if isinstance(completion_status, str) else "completed"
                tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
                last_tick = {
                    "profile": "search-index-worker-fleet-target-applier-daemon-tick-v1",
                    "claim_result": "claimed",
                    "application_result": application_result,
                    "dry_run": dry_run,
                    "complete_dry_run": complete_dry_run,
                    "apply_result": _sanitize_public_payload(apply_result),
                    "claim": _sanitize_public_payload(claim),
                    "completion": _sanitize_public_payload(completion) if completion is not None else None,
                }
                if dry_run and not complete_dry_run:
                    break
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    finally:
        if advisory_lock_session is not None:
            _rollback_session(advisory_lock_session)
            _close_session(advisory_lock_session)
    stopped_at = datetime.now(UTC)
    limitations = [
        "single_process_search_index_worker_fleet_target_applier_daemon",
        "search_index_worker_fleet_target_applier_dry_run_default",
        "bounded_search_index_worker_fleet_targets_per_tick",
        "external_orchestrator_consumption_protocol",
        "external_orchestrator_consumption_recovery",
    ]
    if kubernetes_scale_apply_enabled:
        limitations.extend(
            [
                "explicit_kubernetes_scale_patch",
                "kubernetes_scale_subresource_only",
            ]
        )
        if kubernetes_scale_control_loop_apply_enabled:
            limitations.extend(
                [
                    "kubernetes_scale_control_loop_apply",
                    "single_shot_kubernetes_scale_patch_executor",
                    "target_ledger_control_loop_apply",
                    "kubernetes_self_subject_access_review_only",
                    "kubernetes_scale_reconciliation_profile",
                ]
            )
    else:
        limitations.append("not_kubernetes_api_call")
    if normalized_advisory_lock_key is not None:
        limitations.extend(
            [
                "postgres_transaction_advisory_lock_guard",
                "advisory_lock_only",
            ]
        )
    limitations.extend(
        [
            "not_hpa_adapter",
            "not_autoscaler",
            "not_worker_membership_registry",
            "not_worker_process_probe",
            "not_worker_process_mutation",
            "not_distributed_search_backend",
            "not_exactly_once_worker_runtime",
            "raw_orchestrator_ids_not_returned",
            "raw_worker_ids_not_returned",
        ]
    )
    return {
        "profile": "search-index-worker-fleet-target-applier-daemon-run-v1",
        "status": status,
        "orchestrator_id_hash_prefix": hashlib.sha256(orchestrator_id.encode("utf-8")).hexdigest()[:16],
        "worker_group": normalized_worker_group,
        "dry_run": dry_run,
        "complete_dry_run": complete_dry_run,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "tick_interval_seconds": tick_interval_seconds,
        "max_targets_per_tick": max_targets_per_tick,
        "effective_max_targets_per_tick": effective_max_targets_per_tick,
        "tick_count": tick_count,
        "target_claim_call_count_total": target_claim_call_count_total,
        "claimed_target_count_total": claimed_target_count_total,
        "completed_target_count_total": completed_target_count_total,
        "dry_run_target_count_total": dry_run_target_count_total,
        "dry_run_uncompleted_target_count_total": dry_run_uncompleted_target_count_total,
        "applied_target_count_total": applied_target_count_total,
        "failed_target_count_total": failed_target_count_total,
        "rejected_target_count_total": rejected_target_count_total,
        "idle_tick_count_total": idle_tick_count_total,
        "tick_result_counts": tick_result_counts,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "advisory_lock": {
            "enabled": normalized_advisory_lock_key is not None,
            "key_hash_prefix": _stable_hash_prefix(normalized_advisory_lock_key)
            if normalized_advisory_lock_key is not None
            else None,
            "acquired": advisory_lock_acquired,
            "skipped_count": advisory_lock_skipped_count,
            "postgres_transaction_scope": normalized_advisory_lock_key is not None,
        },
        "execution_policy": {
            "target_ledger": "search_index_worker_fleet_targets",
            "target_claim": "claim_next_search_index_worker_fleet_target",
            "target_completion": "complete_search_index_worker_fleet_target",
            "single_process_target_applier_daemon": True,
            "dry_run_default": True,
            "dry_run_leaves_claim_for_reclaim_unless_complete_dry_run": dry_run and not complete_dry_run,
            "bounded_targets_per_tick": True,
            "external_adapter_fn_configured": target_apply_fn is not None,
            "target_apply_backend": target_apply_backend,
            "kubernetes_scale_apply_enabled": kubernetes_scale_apply_enabled,
            "kubernetes_scale_control_loop_apply_enabled": kubernetes_scale_control_loop_apply_enabled,
            "kubernetes_api_called_by_webarchiver": kubernetes_scale_apply_enabled,
            "advisory_lock_enabled": normalized_advisory_lock_key is not None,
            "advisory_lock_required_before_claim": normalized_advisory_lock_key is not None,
            "worker_process_probe": False,
            "worker_process_mutation_by_webarchiver": False,
            "raw_orchestrator_id_returned": False,
        },
        "limitations": limitations,
    }


def run_search_index_alert_notification_delivery_daemon(
    *,
    worker_id: str = "search-index-alert-notification-local-0",
    webhook_url: str | None = None,
    webhook_url_env: str | None = None,
    webhook_url_file: str | None = None,
    target_key: str = "default",
    dry_run: bool = True,
    retry_delay_seconds: int = 300,
    timeout_seconds: int = 5,
    tick_interval_seconds: float = 5.0,
    max_notifications_per_tick: int = 1,
    max_ticks: int | None = None,
    allow_insecure_http: bool = False,
    delivery_fn: Callable[..., dict[str, object]] = deliver_next_search_index_work_item_alert_notification,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id = _validate_search_index_alert_notification_delivery_daemon_request(
        worker_id=worker_id,
        dry_run=dry_run,
        webhook_url=webhook_url,
        webhook_url_env=webhook_url_env,
        webhook_url_file=webhook_url_file,
        allow_insecure_http=allow_insecure_http,
        tick_interval_seconds=tick_interval_seconds,
        retry_delay_seconds=retry_delay_seconds,
        timeout_seconds=timeout_seconds,
        max_notifications_per_tick=max_notifications_per_tick,
        max_ticks=max_ticks,
    )
    resolved_webhook_url, webhook_url_source = _resolve_cli_webhook_url(
        webhook_url=webhook_url,
        webhook_url_env=webhook_url_env,
        webhook_url_file=webhook_url_file,
        require_value=True,
        allow_insecure_http=allow_insecure_http,
    )
    session_factory = session_factory or SessionLocal
    effective_max_notifications_per_tick = 1 if dry_run else max_notifications_per_tick

    started_at = datetime.now(UTC)
    tick_count = 0
    delivery_call_count_total = 0
    sent_notification_count_total = 0
    retry_scheduled_notification_count_total = 0
    failed_notification_count_total = 0
    dry_run_notification_count_total = 0
    target_hash_mismatch_count_total = 0
    idle_tick_count_total = 0
    tick_result_counts: dict[str, int] = {}
    last_tick: object | None = None
    status = "stopped"
    try:
        while max_ticks is None or tick_count < max_ticks:
            tick_count += 1
            notifications_processed_this_tick = 0
            for _item_index in range(effective_max_notifications_per_tick):
                db = session_factory()
                try:
                    tick = delivery_fn(
                        db,
                        webhook_url=resolved_webhook_url,
                        target_key=target_key,
                        dry_run=dry_run,
                        retry_delay_seconds=retry_delay_seconds,
                        timeout_seconds=timeout_seconds,
                        allow_insecure_http=allow_insecure_http,
                    )
                    _commit_session(db)
                except Exception:
                    _rollback_session(db)
                    raise
                finally:
                    _close_session(db)
                delivery_call_count_total += 1
                safe_tick = _sanitize_public_payload(tick)
                last_tick = safe_tick
                tick_result = tick.get("delivery_result") if isinstance(tick, dict) else None
                if not isinstance(tick_result, str) or not tick_result:
                    tick_result = "unknown"
                if tick_result == "idle":
                    if notifications_processed_this_tick == 0:
                        idle_tick_count_total += 1
                        tick_result_counts["idle"] = tick_result_counts.get("idle", 0) + 1
                    break
                tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
                if tick_result == "sent":
                    sent_notification_count_total += 1
                elif tick_result == "retry_scheduled":
                    retry_scheduled_notification_count_total += 1
                elif tick_result == "failed":
                    failed_notification_count_total += 1
                elif tick_result == "dry_run":
                    dry_run_notification_count_total += 1
                elif tick_result == "target_url_hash_mismatch":
                    target_hash_mismatch_count_total += 1
                    break
                notifications_processed_this_tick += 1
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    stopped_at = datetime.now(UTC)
    return {
        "profile": "search-index-work-item-alert-notification-delivery-daemon-run-v1",
        "status": status,
        "worker_id": worker_id,
        "target_key": target_key,
        "dry_run": dry_run,
        "webhook_url_hash_prefix": _stable_hash_prefix(resolved_webhook_url),
        "webhook_url_source": webhook_url_source,
        "webhook_url_returned": False,
        "tick_interval_seconds": tick_interval_seconds,
        "retry_delay_seconds": retry_delay_seconds,
        "timeout_seconds": timeout_seconds,
        "max_notifications_per_tick": max_notifications_per_tick,
        "effective_max_notifications_per_tick": effective_max_notifications_per_tick,
        "tick_count": tick_count,
        "notification_delivery_call_count_total": delivery_call_count_total,
        "sent_notification_count_total": sent_notification_count_total,
        "retry_scheduled_notification_count_total": retry_scheduled_notification_count_total,
        "failed_notification_count_total": failed_notification_count_total,
        "dry_run_notification_count_total": dry_run_notification_count_total,
        "target_hash_mismatch_count_total": target_hash_mismatch_count_total,
        "idle_tick_count_total": idle_tick_count_total,
        "tick_result_counts": tick_result_counts,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "execution_policy": {
            "queue": "search_index_alert_notifications",
            "queue_consumer": "deliver_next_search_index_work_item_alert_notification",
            "single_process_delivery_daemon": True,
            "bounded_notifications_per_tick": True,
            "dry_run_default": True,
            "explicit_send_required": True,
            "webhook_url_hash_only_persisted": True,
            "webhook_url_required_at_delivery_time": True,
            "webhook_url_returned": False,
            "raw_webhook_url_source_returned": False,
            "webhook_url_hash_only_returned": True,
            "batch_commit": True,
        },
        "limitations": [
            "single_process_search_index_alert_notification_delivery_daemon",
            "bounded_search_index_alert_notifications_per_tick",
            "search_index_work_item_alert_notification_delivery_queue",
            "webhook_url_hash_only_persisted",
            "webhook_url_hash_only_returned",
            "webhook_url_env_or_file_supported",
            "webhook_url_required_at_delivery_time",
            "not_raw_webhook_url_store",
            "not_secret_manager",
            "not_alertmanager_delivery",
            "not_on_call_rotation_system",
            "not_distributed_notification_worker_fleet",
            "not_exactly_once_worker_runtime",
        ],
    }


def run_search_index_work_item_daemon(
    *,
    worker_id: str = "search-index-work-item-local-0",
    worker_group: str = "default",
    worker_lease_duration_seconds: int = 30,
    worker_heartbeat_interval_seconds: int = 10,
    worker_lease_enabled: bool = True,
    tick_interval_seconds: float = 5.0,
    visibility_timeout_seconds: int = 300,
    retry_delay_seconds: int = 300,
    max_work_items_per_tick: int = 1,
    max_ticks: int | None = None,
    work_item_fn: Callable[..., dict[str, object]] = process_next_search_index_work_item,
    worker_lease_acquire_fn: Callable[..., dict[str, object]] = acquire_search_index_worker_lease,
    worker_lease_renew_fn: Callable[..., dict[str, object]] = renew_search_index_worker_lease,
    worker_lease_release_fn: Callable[..., dict[str, object]] = release_search_index_worker_lease,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id, worker_group = _validate_search_index_work_item_daemon_request(
        worker_id=worker_id,
        worker_group=worker_group,
        worker_lease_duration_seconds=worker_lease_duration_seconds,
        worker_heartbeat_interval_seconds=worker_heartbeat_interval_seconds,
        worker_lease_enabled=worker_lease_enabled,
        tick_interval_seconds=tick_interval_seconds,
        visibility_timeout_seconds=visibility_timeout_seconds,
        retry_delay_seconds=retry_delay_seconds,
        max_work_items_per_tick=max_work_items_per_tick,
        max_ticks=max_ticks,
    )
    session_factory = session_factory or SessionLocal

    started_at = datetime.now(UTC)
    tick_count = 0
    indexed_count_total = 0
    completed_work_item_count_total = 0
    retried_work_item_count_total = 0
    failed_work_item_count_total = 0
    idle_tick_count_total = 0
    work_item_consumer_call_count_total = 0
    worker_lease_generation: int | None = None
    worker_lease_acquire_count_total = 0
    worker_lease_renewal_count_total = 0
    worker_lease_renewal_not_active_count_total = 0
    worker_lease_release_count_total = 0
    worker_lease_release_not_active_count_total = 0
    worker_lease_release_error_count_total = 0
    tick_result_counts: dict[str, int] = {}
    last_tick: object | None = None
    last_worker_lease_event: object | None = None
    last_worker_lease_release_event: object | None = None
    status = "stopped"

    def _call_worker_lease(
        lease_fn: Callable[..., dict[str, object]],
        **kwargs: object,
    ) -> dict[str, object]:
        db = session_factory()
        try:
            lease_result = lease_fn(db, **kwargs)
            _commit_session(db)
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        return lease_result

    def _remember_worker_lease_event(event: dict[str, object]) -> None:
        nonlocal last_worker_lease_event
        last_worker_lease_event = _sanitize_public_payload(event)

    def _extract_worker_lease_generation(event: dict[str, object]) -> int:
        generation = event.get("lease_generation")
        if not isinstance(generation, int) or isinstance(generation, bool) or generation < 1:
            raise ValueError("search index worker lease did not include a valid lease_generation")
        return generation

    def _acquire_worker_lease() -> None:
        nonlocal worker_lease_generation, worker_lease_acquire_count_total
        lease_event = _call_worker_lease(
            worker_lease_acquire_fn,
            worker_id=worker_id,
            worker_group=worker_group,
            lease_duration_seconds=worker_lease_duration_seconds,
            heartbeat_interval_seconds=worker_heartbeat_interval_seconds,
        )
        worker_lease_generation = _extract_worker_lease_generation(lease_event)
        worker_lease_acquire_count_total += 1
        _remember_worker_lease_event(lease_event)

    def _renew_worker_lease_before_tick() -> None:
        nonlocal worker_lease_renewal_count_total, worker_lease_renewal_not_active_count_total
        if worker_lease_generation is None:
            _acquire_worker_lease()
            return
        lease_event = _call_worker_lease(
            worker_lease_renew_fn,
            worker_id=worker_id,
            worker_group=worker_group,
            lease_generation=worker_lease_generation,
        )
        _remember_worker_lease_event(lease_event)
        if lease_event.get("lease_result") == "renewed":
            worker_lease_renewal_count_total += 1
            return
        worker_lease_renewal_not_active_count_total += 1
        _acquire_worker_lease()

    def _release_worker_lease_on_shutdown() -> None:
        nonlocal worker_lease_release_count_total
        nonlocal worker_lease_release_not_active_count_total
        nonlocal worker_lease_release_error_count_total
        nonlocal last_worker_lease_event, last_worker_lease_release_event
        if worker_lease_generation is None:
            return
        try:
            lease_event = _call_worker_lease(
                worker_lease_release_fn,
                worker_id=worker_id,
                worker_group=worker_group,
                lease_generation=worker_lease_generation,
            )
        except Exception as exc:
            worker_lease_release_error_count_total += 1
            release_event = {
                "profile": "search-index-worker-lease-release-v1",
                "source": "search_index_worker_leases",
                "lease_result": "release_failed",
                "worker_id_hash_prefix": hashlib.sha256(worker_id.encode("utf-8")).hexdigest()[:16],
                "worker_group": worker_group,
                "lease_generation": worker_lease_generation,
                "error_kind": exc.__class__.__name__,
                "raw_worker_id_returned": False,
                "execution_policy": {
                    "lease_mutation": False,
                    "raw_worker_id_returned": False,
                },
                "limitations": [
                    "worker_lease_release_best_effort",
                    "search_index_worker_lease_liveness_only",
                    "raw_worker_ids_not_returned",
                ],
            }
            last_worker_lease_release_event = _sanitize_public_payload(release_event)
            last_worker_lease_event = last_worker_lease_release_event
            return
        release_result = lease_event.get("lease_result") or lease_event.get("release_result")
        if release_result == "released":
            worker_lease_release_count_total += 1
        elif release_result == "not_active":
            worker_lease_release_not_active_count_total += 1
        last_worker_lease_release_event = _sanitize_public_payload(lease_event)
        last_worker_lease_event = last_worker_lease_release_event

    try:
        if worker_lease_enabled:
            _acquire_worker_lease()
        try:
            while max_ticks is None or tick_count < max_ticks:
                tick_count += 1
                work_items_processed_this_tick = 0
                if worker_lease_enabled:
                    _renew_worker_lease_before_tick()
                for _item_index in range(max_work_items_per_tick):
                    db = session_factory()
                    try:
                        tick = work_item_fn(
                            db,
                            worker_id=worker_id,
                            visibility_timeout_seconds=visibility_timeout_seconds,
                            retry_delay_seconds=retry_delay_seconds,
                        )
                        _commit_session(db)
                    except Exception:
                        _rollback_session(db)
                        raise
                    finally:
                        _close_session(db)
                    work_item_consumer_call_count_total += 1
                    safe_tick = _sanitize_public_payload(tick)
                    last_tick = safe_tick
                    tick_result = tick.get("queue_consumer_result") if isinstance(tick, dict) else None
                    if not isinstance(tick_result, str) or not tick_result:
                        tick_result = "unknown"
                    if tick_result == "idle":
                        if work_items_processed_this_tick == 0:
                            idle_tick_count_total += 1
                            tick_result_counts["idle"] = tick_result_counts.get("idle", 0) + 1
                        break
                    tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
                    indexed_count = tick.get("indexed_count") if isinstance(tick, dict) else None
                    if isinstance(indexed_count, int) and not isinstance(indexed_count, bool):
                        indexed_count_total += indexed_count
                    if tick_result == "completed":
                        completed_work_item_count_total += 1
                    elif tick_result == "retry":
                        retried_work_item_count_total += 1
                    elif tick_result == "failed":
                        failed_work_item_count_total += 1
                    work_items_processed_this_tick += 1
                if max_ticks is None or tick_count < max_ticks:
                    sleep_fn(tick_interval_seconds)
        except KeyboardInterrupt:
            status = "interrupted"
        else:
            status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    finally:
        if worker_lease_enabled:
            _release_worker_lease_on_shutdown()
    stopped_at = datetime.now(UTC)
    return {
        "profile": "search-index-work-item-daemon-run-v1",
        "status": status,
        "worker_id": worker_id,
        "tick_interval_seconds": tick_interval_seconds,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "retry_delay_seconds": retry_delay_seconds,
        "max_work_items_per_tick": max_work_items_per_tick,
        "worker_group": worker_group,
        "worker_lease_enabled": worker_lease_enabled,
        "worker_lease_generation": worker_lease_generation,
        "worker_lease_duration_seconds": worker_lease_duration_seconds,
        "worker_heartbeat_interval_seconds": worker_heartbeat_interval_seconds,
        "worker_lease_acquire_count_total": worker_lease_acquire_count_total,
        "worker_lease_renewal_count_total": worker_lease_renewal_count_total,
        "worker_lease_renewal_not_active_count_total": worker_lease_renewal_not_active_count_total,
        "worker_lease_release_count_total": worker_lease_release_count_total,
        "worker_lease_release_not_active_count_total": worker_lease_release_not_active_count_total,
        "worker_lease_release_error_count_total": worker_lease_release_error_count_total,
        "tick_count": tick_count,
        "work_item_consumer_call_count_total": work_item_consumer_call_count_total,
        "indexed_count_total": indexed_count_total,
        "completed_work_item_count_total": completed_work_item_count_total,
        "retried_work_item_count_total": retried_work_item_count_total,
        "failed_work_item_count_total": failed_work_item_count_total,
        "idle_tick_count_total": idle_tick_count_total,
        "tick_result_counts": tick_result_counts,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_worker_lease_event": last_worker_lease_event,
        "last_worker_lease_release_event": last_worker_lease_release_event,
        "last_tick": last_tick,
        "execution_policy": {
            "queue": "search_index_work_items",
            "queue_consumer": "process_next_search_index_work_item",
            "worker_lease_table": "search_index_worker_leases",
            "worker_lease_enabled": worker_lease_enabled,
            "worker_lease_acquire_on_start": worker_lease_enabled,
            "worker_lease_renewal_before_tick": worker_lease_enabled,
            "worker_lease_reacquire_when_not_active": worker_lease_enabled,
            "worker_lease_release_on_shutdown": worker_lease_enabled,
            "worker_lease_release_best_effort": worker_lease_enabled,
            "worker_lease_does_not_replace_work_item_claim": True,
            "single_work_item_per_tick": max_work_items_per_tick == 1,
            "bounded_work_items_per_tick": True,
            "max_work_items_per_tick": max_work_items_per_tick,
            "batch_commit": True,
            "bounded_payload_preview_read": True,
            "search_backend": "postgres_fts_capture_search_documents",
        },
        "limitations": [
            "single_process_search_index_work_item_daemon",
            "single_search_index_work_item_consumer",
            "search_index_worker_lease_liveness_only",
            "worker_lease_release_best_effort",
            "metadata_only_search_index_worker_lease_liveness_profile",
            "not_work_item_claim",
            "not_worker_process_probe",
            "not_worker_membership_registry",
            "bounded_search_index_work_items_per_tick",
            "durable_incremental_search_index_queue",
            "bounded_payload_preview_read",
            "postgres_fts_capture_search_documents_only",
            "postgres_fts_capture_and_useful_payload_search_documents_only",
            "not_distributed_search_backend",
            "not_lucene_tantivy_opensearch_vespa_writer",
            "not_segment_merge_scheduler",
            "not_query_fanout_executor",
            "not_exactly_once_worker_runtime",
        ],
    }


def run_artifact_storage_fixity_sample_daemon(
    *,
    worker_id: str = "artifact-storage-fixity-sample-local-0",
    tick_interval_seconds: float = 3600.0,
    daily_sample_rate: float = 0.001,
    rolling_rescan_interval_days: int = 365,
    sample_day: str | None = None,
    sample_seed: str = "webarchiver-payload-fixity-sample-v1",
    digest_prefix_length: int = 16,
    limit: int = 100,
    max_ticks: int | None = None,
    sample_profile_fn: Callable[..., dict[str, object]] = artifact_storage_payload_fixity_sample_profile,
    work_queue_writer_fn: Callable[..., dict[str, object]] | None = enqueue_artifact_storage_payload_fixity_work_items,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id = _validate_artifact_storage_fixity_sample_daemon_request(
        worker_id=worker_id,
        tick_interval_seconds=tick_interval_seconds,
        daily_sample_rate=daily_sample_rate,
        rolling_rescan_interval_days=rolling_rescan_interval_days,
        sample_day=sample_day,
        sample_seed=sample_seed,
        digest_prefix_length=digest_prefix_length,
        limit=limit,
        max_ticks=max_ticks,
    )
    sample_seed = sample_seed.strip()
    sample_day = sample_day.strip() if isinstance(sample_day, str) else None
    session_factory = session_factory or SessionLocal

    started_at = datetime.now(UTC)
    tick_count = 0
    eligible_sample_count_total = 0
    sample_row_count_total = 0
    enqueued_work_item_count_total = 0
    skipped_existing_work_item_count_total = 0
    tick_result_counts: dict[str, int] = {}
    last_tick: object | None = None
    status = "stopped"
    try:
        while max_ticks is None or tick_count < max_ticks:
            db = session_factory()
            try:
                tick = sample_profile_fn(
                    db,
                    daily_sample_rate=daily_sample_rate,
                    rolling_rescan_interval_days=rolling_rescan_interval_days,
                    sample_day=sample_day,
                    sample_seed=sample_seed,
                    digest_prefix_length=digest_prefix_length,
                    limit=limit,
                )
                work_queue = (
                    work_queue_writer_fn(db, tick, worker_id=worker_id)
                    if work_queue_writer_fn is not None
                    else None
                )
                _commit_session(db)
            except Exception:
                _rollback_session(db)
                raise
            finally:
                _close_session(db)
            safe_tick = _sanitize_public_payload(tick)
            if isinstance(safe_tick, dict) and work_queue is not None:
                safe_tick["work_queue"] = _sanitize_public_payload(work_queue)
            last_tick = safe_tick
            tick_count += 1
            eligible_sample_count = tick.get("eligible_sample_count") if isinstance(tick, dict) else None
            sample_row_count = tick.get("sample_row_count") if isinstance(tick, dict) else None
            enqueued_work_item_count = work_queue.get("enqueued_work_item_count") if isinstance(work_queue, dict) else None
            skipped_existing_work_item_count = (
                work_queue.get("skipped_existing_work_item_count") if isinstance(work_queue, dict) else None
            )
            if isinstance(eligible_sample_count, int) and not isinstance(eligible_sample_count, bool):
                eligible_sample_count_total += eligible_sample_count
            if isinstance(sample_row_count, int) and not isinstance(sample_row_count, bool):
                sample_row_count_total += sample_row_count
            if isinstance(enqueued_work_item_count, int) and not isinstance(enqueued_work_item_count, bool):
                enqueued_work_item_count_total += enqueued_work_item_count
            if isinstance(skipped_existing_work_item_count, int) and not isinstance(
                skipped_existing_work_item_count, bool
            ):
                skipped_existing_work_item_count_total += skipped_existing_work_item_count
            tick_result = "selected" if eligible_sample_count else "idle"
            tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    stopped_at = datetime.now(UTC)
    return {
        "profile": "artifact-storage-fixity-sample-daemon-run-v1",
        "status": status,
        "worker_id": worker_id,
        "tick_interval_seconds": tick_interval_seconds,
        "daily_sample_rate": daily_sample_rate,
        "rolling_rescan_interval_days": rolling_rescan_interval_days,
        "sample_day": sample_day,
        "sample_seed_hash_prefix": hashlib.sha256(sample_seed.encode("utf-8")).hexdigest()[:16],
        "digest_prefix_length": digest_prefix_length,
        "limit": limit,
        "tick_count": tick_count,
        "eligible_sample_count_total": eligible_sample_count_total,
        "sample_row_count_total": sample_row_count_total,
        "enqueued_work_item_count_total": enqueued_work_item_count_total,
        "skipped_existing_work_item_count_total": skipped_existing_work_item_count_total,
        "tick_result_counts": tick_result_counts,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "execution_policy": {
            "sample_profile": "artifact_storage_payload_fixity_sample_profile",
            "durable_work_queue_write": work_queue_writer_fn is not None,
            "metadata_only": True,
            "payload_bytes_read": False,
            "storage_inventory_read": False,
            "object_lock_verified": False,
            "repair_execution": False,
        },
        "limitations": [
            "single_process_artifact_storage_fixity_sample_daemon",
            "metadata_only_sample_selection",
            "durable_work_queue_enqueue_only",
            "payload_bytes_not_read",
            "not_runtime_fixity_verifier",
            "not_storage_inventory_reader",
            "not_payload_fixity_queue_consumer",
            "not_repair_executor",
            "not_object_lock_verification",
            "not_exactly_once_worker_runtime",
        ],
    }


def _validate_artifact_storage_fixity_sample_daemon_request(
    *,
    worker_id: str,
    tick_interval_seconds: float,
    daily_sample_rate: float,
    rolling_rescan_interval_days: int,
    sample_day: str | None,
    sample_seed: str,
    digest_prefix_length: int,
    limit: int,
    max_ticks: int | None,
) -> tuple[str, str]:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if isinstance(tick_interval_seconds, bool) or tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if isinstance(daily_sample_rate, bool) or not 0 <= daily_sample_rate <= 1:
        raise ValueError("daily_sample_rate must be between 0 and 1")
    if isinstance(rolling_rescan_interval_days, bool) or rolling_rescan_interval_days < 1:
        raise ValueError("rolling_rescan_interval_days must be >= 1")
    if sample_day is not None and (not isinstance(sample_day, str) or not sample_day.strip()):
        raise ValueError("sample_day must be a non-empty string when provided")
    if not isinstance(sample_seed, str) or not sample_seed.strip():
        raise ValueError("sample_seed must be non-empty")
    if isinstance(digest_prefix_length, bool) or digest_prefix_length < 8 or digest_prefix_length > 64:
        raise ValueError("digest_prefix_length must be between 8 and 64")
    if isinstance(limit, bool) or limit < 0:
        raise ValueError("limit must be non-negative")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip()


def run_artifact_storage_payload_fixity_verifier_daemon(
    *,
    worker_id: str = "artifact-storage-payload-fixity-verifier-local-0",
    tick_interval_seconds: float = 3600.0,
    daily_sample_rate: float = 0.001,
    rolling_rescan_interval_days: int = 365,
    sample_day: str | None = None,
    sample_seed: str = "webarchiver-payload-fixity-verifier-v1",
    digest_prefix_length: int = 16,
    limit: int = 100,
    max_payload_bytes: int = 10 * 1024 * 1024,
    max_ticks: int | None = None,
    verifier_profile_fn: Callable[..., dict[str, object]] = artifact_storage_payload_fixity_verifier_profile,
    result_ledger_writer_fn: Callable[..., dict[str, object]] | None = record_artifact_storage_payload_fixity_result_ledger,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id = _validate_artifact_storage_payload_fixity_verifier_daemon_request(
        worker_id=worker_id,
        tick_interval_seconds=tick_interval_seconds,
        daily_sample_rate=daily_sample_rate,
        rolling_rescan_interval_days=rolling_rescan_interval_days,
        sample_day=sample_day,
        sample_seed=sample_seed,
        digest_prefix_length=digest_prefix_length,
        limit=limit,
        max_payload_bytes=max_payload_bytes,
        max_ticks=max_ticks,
    )
    sample_seed = sample_seed.strip()
    sample_day = sample_day.strip() if isinstance(sample_day, str) else None
    session_factory = session_factory or SessionLocal

    started_at = datetime.now(UTC)
    tick_count = 0
    eligible_verification_count_total = 0
    selected_verification_count_total = 0
    payload_bytes_read_total = 0
    result_ledger_write_count_total = 0
    verification_status_counts: dict[str, int] = {}
    tick_result_counts: dict[str, int] = {}
    last_tick: object | None = None
    status = "stopped"
    try:
        while max_ticks is None or tick_count < max_ticks:
            db = session_factory()
            try:
                tick = verifier_profile_fn(
                    db,
                    daily_sample_rate=daily_sample_rate,
                    rolling_rescan_interval_days=rolling_rescan_interval_days,
                    sample_day=sample_day,
                    sample_seed=sample_seed,
                    digest_prefix_length=digest_prefix_length,
                    limit=limit,
                    max_payload_bytes=max_payload_bytes,
                )
                result_ledger = (
                    result_ledger_writer_fn(db, tick, worker_id=worker_id)
                    if result_ledger_writer_fn is not None
                    else None
                )
                _commit_session(db)
            except Exception:
                _rollback_session(db)
                raise
            finally:
                _close_session(db)
            if isinstance(tick, dict) and isinstance(result_ledger, dict):
                tick_for_summary = dict(tick)
                tick_for_summary["result_ledger"] = result_ledger
            else:
                tick_for_summary = tick
            safe_tick = _sanitize_public_payload(tick_for_summary)
            last_tick = safe_tick
            tick_count += 1
            eligible_count = tick.get("eligible_verification_count") if isinstance(tick, dict) else None
            selected_count = tick.get("selected_verification_count") if isinstance(tick, dict) else None
            bytes_read = tick.get("payload_bytes_read_total") if isinstance(tick, dict) else None
            if isinstance(eligible_count, int) and not isinstance(eligible_count, bool):
                eligible_verification_count_total += eligible_count
            if isinstance(selected_count, int) and not isinstance(selected_count, bool):
                selected_verification_count_total += selected_count
            if isinstance(bytes_read, int) and not isinstance(bytes_read, bool):
                payload_bytes_read_total += bytes_read
            inserted_results = (
                result_ledger.get("inserted_result_count")
                if isinstance(result_ledger, dict)
                else None
            )
            if isinstance(inserted_results, int) and not isinstance(inserted_results, bool):
                result_ledger_write_count_total += inserted_results
            _merge_counter_dict(
                verification_status_counts,
                tick.get("verification_status_counts") if isinstance(tick, dict) else None,
            )
            tick_result = _payload_fixity_verifier_tick_result(tick)
            tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    stopped_at = datetime.now(UTC)
    return {
        "profile": "artifact-storage-payload-fixity-verifier-daemon-run-v1",
        "status": status,
        "worker_id": worker_id,
        "tick_interval_seconds": tick_interval_seconds,
        "daily_sample_rate": daily_sample_rate,
        "rolling_rescan_interval_days": rolling_rescan_interval_days,
        "sample_day": sample_day,
        "sample_seed_hash_prefix": hashlib.sha256(sample_seed.encode("utf-8")).hexdigest()[:16],
        "digest_prefix_length": digest_prefix_length,
        "limit": limit,
        "max_payload_bytes": max_payload_bytes,
        "tick_count": tick_count,
        "eligible_verification_count_total": eligible_verification_count_total,
        "selected_verification_count_total": selected_verification_count_total,
        "payload_bytes_read_total": payload_bytes_read_total,
        "result_ledger_write_count_total": result_ledger_write_count_total,
        "verification_status_counts": verification_status_counts,
        "tick_result_counts": tick_result_counts,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "execution_policy": {
            "verifier_profile": "artifact_storage_payload_fixity_verifier_profile",
            "metadata_only": False,
            "payload_bytes_read": True,
            "result_ledger_write": result_ledger_writer_fn is not None,
            "storage_inventory_read": False,
            "object_lock_verified": False,
            "repair_execution": False,
            "delete_execution": False,
        },
        "limitations": [
            "single_process_artifact_storage_payload_fixity_verifier_daemon",
            "bounded_payload_byte_verification",
            "payload_bytes_read",
            "not_payload_fixity_queue_consumer",
            "not_storage_inventory_reader",
            "not_repair_executor",
            "not_object_lock_verification",
            "not_delete_execution",
            "not_exactly_once_worker_runtime",
        ],
    }


def _validate_artifact_storage_payload_fixity_verifier_daemon_request(
    *,
    worker_id: str,
    tick_interval_seconds: float,
    daily_sample_rate: float,
    rolling_rescan_interval_days: int,
    sample_day: str | None,
    sample_seed: str,
    digest_prefix_length: int,
    limit: int,
    max_payload_bytes: int,
    max_ticks: int | None,
) -> str:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if isinstance(tick_interval_seconds, bool) or tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if isinstance(daily_sample_rate, bool) or not 0 <= daily_sample_rate <= 1:
        raise ValueError("daily_sample_rate must be between 0 and 1")
    if isinstance(rolling_rescan_interval_days, bool) or rolling_rescan_interval_days < 1:
        raise ValueError("rolling_rescan_interval_days must be >= 1")
    if sample_day is not None and (not isinstance(sample_day, str) or not sample_day.strip()):
        raise ValueError("sample_day must be a non-empty string when provided")
    if not isinstance(sample_seed, str) or not sample_seed.strip():
        raise ValueError("sample_seed must be non-empty")
    if isinstance(digest_prefix_length, bool) or digest_prefix_length < 8 or digest_prefix_length > 64:
        raise ValueError("digest_prefix_length must be between 8 and 64")
    if isinstance(limit, bool) or limit < 0:
        raise ValueError("limit must be non-negative")
    if isinstance(max_payload_bytes, bool) or max_payload_bytes < 1:
        raise ValueError("max_payload_bytes must be positive")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip()


def run_artifact_storage_payload_fixity_work_item_verifier_daemon(
    *,
    worker_id: str = "artifact-storage-payload-fixity-work-item-verifier-local-0",
    tick_interval_seconds: float = 60.0,
    visibility_timeout_seconds: int = 300,
    digest_prefix_length: int = 16,
    max_payload_bytes: int = 10 * 1024 * 1024,
    retry_delay_seconds: int = 300,
    max_ticks: int | None = None,
    work_item_verifier_fn: Callable[..., dict[str, object]] = verify_next_artifact_storage_payload_fixity_work_item,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id = _validate_artifact_storage_payload_fixity_work_item_verifier_daemon_request(
        worker_id=worker_id,
        tick_interval_seconds=tick_interval_seconds,
        visibility_timeout_seconds=visibility_timeout_seconds,
        digest_prefix_length=digest_prefix_length,
        max_payload_bytes=max_payload_bytes,
        retry_delay_seconds=retry_delay_seconds,
        max_ticks=max_ticks,
    )
    session_factory = session_factory or SessionLocal

    started_at = datetime.now(UTC)
    tick_count = 0
    claimed_work_item_count_total = 0
    completed_work_item_count_total = 0
    retried_work_item_count_total = 0
    failed_work_item_count_total = 0
    heartbeat_write_count_total = 0
    result_ledger_write_count_total = 0
    payload_bytes_read_total = 0
    verification_status_counts: dict[str, int] = {}
    tick_result_counts: dict[str, int] = {}
    last_tick: object | None = None
    status = "stopped"
    try:
        while max_ticks is None or tick_count < max_ticks:
            db = session_factory()
            try:
                tick = work_item_verifier_fn(
                    db,
                    worker_id=worker_id,
                    visibility_timeout_seconds=visibility_timeout_seconds,
                    digest_prefix_length=digest_prefix_length,
                    max_payload_bytes=max_payload_bytes,
                    retry_delay_seconds=retry_delay_seconds,
                )
                _commit_session(db)
            except Exception:
                _rollback_session(db)
                raise
            finally:
                _close_session(db)
            safe_tick = _sanitize_public_payload(tick)
            last_tick = safe_tick
            tick_count += 1
            queue_result = tick.get("queue_consumer_result") if isinstance(tick, dict) else None
            if queue_result == "verified_work_item":
                claimed_work_item_count_total += 1
            completion = tick.get("completion") if isinstance(tick, dict) else None
            completion_result = completion.get("completion_result") if isinstance(completion, dict) else None
            if completion_result == "completed":
                completed_work_item_count_total += 1
            elif completion_result == "pending":
                retried_work_item_count_total += 1
            elif completion_result == "failed":
                failed_work_item_count_total += 1
            heartbeat = tick.get("heartbeat") if isinstance(tick, dict) else None
            if isinstance(heartbeat, dict) and heartbeat.get("heartbeat_result") == "recorded":
                heartbeat_write_count_total += 1
            bytes_read = tick.get("payload_bytes_read_total") if isinstance(tick, dict) else None
            if isinstance(bytes_read, int) and not isinstance(bytes_read, bool):
                payload_bytes_read_total += bytes_read
            inserted_results = tick.get("result_ledger_write_count") if isinstance(tick, dict) else None
            if isinstance(inserted_results, int) and not isinstance(inserted_results, bool):
                result_ledger_write_count_total += inserted_results
            _merge_counter_dict(
                verification_status_counts,
                tick.get("verification_status_counts") if isinstance(tick, dict) else None,
            )
            tick_result = _payload_fixity_work_item_verifier_tick_result(tick)
            tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    stopped_at = datetime.now(UTC)
    return {
        "profile": "artifact-storage-payload-fixity-work-item-verifier-daemon-run-v1",
        "status": status,
        "worker_id": worker_id,
        "tick_interval_seconds": tick_interval_seconds,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "digest_prefix_length": digest_prefix_length,
        "max_payload_bytes": max_payload_bytes,
        "retry_delay_seconds": retry_delay_seconds,
        "tick_count": tick_count,
        "claimed_work_item_count_total": claimed_work_item_count_total,
        "completed_work_item_count_total": completed_work_item_count_total,
        "retried_work_item_count_total": retried_work_item_count_total,
        "failed_work_item_count_total": failed_work_item_count_total,
        "heartbeat_write_count_total": heartbeat_write_count_total,
        "payload_bytes_read_total": payload_bytes_read_total,
        "result_ledger_write_count_total": result_ledger_write_count_total,
        "verification_status_counts": verification_status_counts,
        "tick_result_counts": tick_result_counts,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "execution_policy": {
            "queue_consumer": True,
            "claim_next": True,
            "worker_heartbeat_write": True,
            "payload_bytes_read": True,
            "result_ledger_write": True,
            "storage_inventory_read": False,
            "object_lock_verified": False,
            "repair_execution": False,
            "delete_execution": False,
        },
        "limitations": [
            "single_process_artifact_storage_payload_fixity_work_item_verifier_daemon",
            "single_work_item_queue_consumer",
            "bounded_payload_byte_verification",
            "payload_bytes_read",
            "not_storage_inventory_reader",
            "not_repair_executor",
            "not_object_lock_verification",
            "not_delete_execution",
            "not_exactly_once_worker_runtime",
        ],
    }


def _validate_artifact_storage_payload_fixity_work_item_verifier_daemon_request(
    *,
    worker_id: str,
    tick_interval_seconds: float,
    visibility_timeout_seconds: int,
    digest_prefix_length: int,
    max_payload_bytes: int,
    retry_delay_seconds: int,
    max_ticks: int | None,
) -> str:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if isinstance(tick_interval_seconds, bool) or tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if isinstance(visibility_timeout_seconds, bool) or not 1 <= visibility_timeout_seconds <= 3600:
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    if isinstance(digest_prefix_length, bool) or digest_prefix_length < 8 or digest_prefix_length > 64:
        raise ValueError("digest_prefix_length must be between 8 and 64")
    if isinstance(max_payload_bytes, bool) or max_payload_bytes < 1:
        raise ValueError("max_payload_bytes must be positive")
    if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
        raise ValueError("retry_delay_seconds must be between 0 and 86400")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip()


def run_artifact_storage_payload_fixity_work_item_reclaim_daemon(
    *,
    worker_id: str = "artifact-storage-payload-fixity-work-item-reclaim-local-0",
    tick_interval_seconds: float = 60.0,
    limit: int = 100,
    retry_delay_seconds: int = 0,
    max_ticks: int | None = None,
    reclaim_fn: Callable[..., dict[str, object]] = reclaim_expired_artifact_storage_payload_fixity_work_items,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id = _validate_artifact_storage_payload_fixity_work_item_reclaim_daemon_request(
        worker_id=worker_id,
        tick_interval_seconds=tick_interval_seconds,
        limit=limit,
        retry_delay_seconds=retry_delay_seconds,
        max_ticks=max_ticks,
    )
    session_factory = session_factory or SessionLocal

    started_at = datetime.now(UTC)
    tick_count = 0
    reclaimed_work_item_count_total = 0
    dead_lettered_work_item_count_total = 0
    skipped_active_lease_count_total = 0
    tick_result_counts: dict[str, int] = {}
    last_tick: object | None = None
    status = "stopped"
    try:
        while max_ticks is None or tick_count < max_ticks:
            db = session_factory()
            try:
                tick = reclaim_fn(
                    db,
                    worker_id=worker_id,
                    limit=limit,
                    retry_delay_seconds=retry_delay_seconds,
                )
                _commit_session(db)
            except Exception:
                _rollback_session(db)
                raise
            finally:
                _close_session(db)
            safe_tick = _sanitize_public_payload(tick)
            last_tick = safe_tick
            tick_count += 1
            reclaimed_count = tick.get("reclaimed_work_item_count") if isinstance(tick, dict) else None
            dead_lettered_count = tick.get("dead_lettered_work_item_count") if isinstance(tick, dict) else None
            skipped_count = tick.get("skipped_active_lease_count") if isinstance(tick, dict) else None
            if isinstance(reclaimed_count, int) and not isinstance(reclaimed_count, bool):
                reclaimed_work_item_count_total += reclaimed_count
            if isinstance(dead_lettered_count, int) and not isinstance(dead_lettered_count, bool):
                dead_lettered_work_item_count_total += dead_lettered_count
            if isinstance(skipped_count, int) and not isinstance(skipped_count, bool):
                skipped_active_lease_count_total += skipped_count
            tick_result = _payload_fixity_work_item_reclaim_tick_result(tick)
            tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    stopped_at = datetime.now(UTC)
    return {
        "profile": "artifact-storage-payload-fixity-work-item-reclaim-daemon-run-v1",
        "status": status,
        "worker_id": worker_id,
        "tick_interval_seconds": tick_interval_seconds,
        "limit": limit,
        "retry_delay_seconds": retry_delay_seconds,
        "tick_count": tick_count,
        "reclaimed_work_item_count_total": reclaimed_work_item_count_total,
        "dead_lettered_work_item_count_total": dead_lettered_work_item_count_total,
        "skipped_active_lease_count_total": skipped_active_lease_count_total,
        "tick_result_counts": tick_result_counts,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "execution_policy": {
            "expired_claim_reclaim": True,
            "payload_bytes_read": False,
            "result_ledger_write": False,
            "storage_inventory_read": False,
            "object_lock_verified": False,
            "repair_execution": False,
            "delete_execution": False,
        },
        "limitations": [
            "single_process_artifact_storage_payload_fixity_work_item_reclaim_daemon",
            "bounded_expired_claim_reclaim",
            "payload_bytes_not_read",
            "not_claim_renewal",
            "not_worker_heartbeat",
            "not_repair_executor",
            "not_object_lock_verification",
            "not_delete_execution",
            "not_exactly_once_worker_runtime",
        ],
    }


def _validate_artifact_storage_payload_fixity_work_item_reclaim_daemon_request(
    *,
    worker_id: str,
    tick_interval_seconds: float,
    limit: int,
    retry_delay_seconds: int,
    max_ticks: int | None,
) -> str:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if isinstance(tick_interval_seconds, bool) or tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if isinstance(limit, bool) or limit < 1 or limit > 10_000:
        raise ValueError("limit must be between 1 and 10000")
    if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
        raise ValueError("retry_delay_seconds must be between 0 and 86400")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip()


def _merge_counter_dict(target: dict[str, int], source: object) -> None:
    if not isinstance(source, dict):
        return
    for key, value in source.items():
        if isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool):
            target[key] = target.get(key, 0) + value


def _payload_fixity_verifier_tick_result(tick: object) -> str:
    if not isinstance(tick, dict):
        return "unknown"
    selected_count = tick.get("selected_verification_count")
    if not isinstance(selected_count, int) or isinstance(selected_count, bool) or selected_count <= 0:
        return "idle"
    status_counts = tick.get("verification_status_counts")
    if not isinstance(status_counts, dict):
        return "unknown"
    verified_count = status_counts.get("verified", 0)
    skipped_count = status_counts.get("skipped_too_large", 0)
    problem_count = sum(
        value
        for key, value in status_counts.items()
        if key not in {"verified", "skipped_too_large"}
        and isinstance(value, int)
        and not isinstance(value, bool)
    )
    if isinstance(verified_count, int) and not isinstance(verified_count, bool) and verified_count == selected_count:
        return "verified"
    if isinstance(skipped_count, int) and not isinstance(skipped_count, bool) and skipped_count == selected_count:
        return "skipped"
    if problem_count > 0:
        return "attention_required"
    return "partial"


def _payload_fixity_work_item_verifier_tick_result(tick: object) -> str:
    if not isinstance(tick, dict):
        return "unknown"
    if tick.get("queue_consumer_result") == "idle":
        return "idle"
    completion = tick.get("completion")
    completion_result = completion.get("completion_result") if isinstance(completion, dict) else None
    if completion_result == "completed":
        status_counts = tick.get("verification_status_counts")
        if isinstance(status_counts, dict) and status_counts.get("verified") == 1:
            return "verified"
        return "attention_required"
    if completion_result == "pending":
        return "retried"
    if completion_result == "failed":
        return "failed"
    return "unknown"


def _payload_fixity_work_item_reclaim_tick_result(tick: object) -> str:
    if not isinstance(tick, dict):
        return "unknown"
    reclaimed_count = tick.get("reclaimed_work_item_count")
    dead_lettered_count = tick.get("dead_lettered_work_item_count")
    if isinstance(dead_lettered_count, int) and not isinstance(dead_lettered_count, bool) and dead_lettered_count > 0:
        return "dead_lettered"
    if isinstance(reclaimed_count, int) and not isinstance(reclaimed_count, bool) and reclaimed_count > 0:
        return "reclaimed"
    return "idle"


def run_artifact_storage_deletion_plan_page_daemon(
    *,
    worker_id: str = "artifact-storage-deletion-plan-page-local-0",
    prefix: str | None = None,
    limit: int = 1000,
    cursor: str | None = None,
    min_age_seconds: int = 0,
    tick_interval_seconds: float = 60.0,
    max_ticks: int | None = None,
    deletion_plan_page_fn: Callable[..., dict[str, object]] = artifact_storage_deletion_plan_page,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id = _validate_artifact_storage_deletion_plan_page_daemon_request(
        worker_id=worker_id,
        prefix=prefix,
        limit=limit,
        cursor=cursor,
        min_age_seconds=min_age_seconds,
        tick_interval_seconds=tick_interval_seconds,
        max_ticks=max_ticks,
    )
    prefix = prefix.strip() if isinstance(prefix, str) and prefix.strip() else None
    current_cursor = cursor.strip() if isinstance(cursor, str) and cursor.strip() else None
    session_factory = session_factory or SessionLocal

    started_at = datetime.now(UTC)
    tick_count = 0
    candidate_delete_count_total = 0
    orphan_count_total = 0
    stored_count_total = 0
    tick_result_counts: dict[str, int] = {}
    last_tick: object | None = None
    status = "stopped"
    try:
        while max_ticks is None or tick_count < max_ticks:
            db = session_factory()
            try:
                tick = deletion_plan_page_fn(
                    db,
                    prefix=prefix,
                    limit=limit,
                    cursor=current_cursor,
                    min_age_seconds=min_age_seconds,
                )
                _commit_session(db)
            except Exception:
                _rollback_session(db)
                raise
            finally:
                _close_session(db)
            safe_tick = _sanitize_public_payload(tick)
            last_tick = safe_tick
            tick_count += 1
            candidate_delete_count = tick.get("candidate_delete_count") if isinstance(tick, dict) else None
            orphan_count = tick.get("orphan_count") if isinstance(tick, dict) else None
            stored_count = tick.get("stored_count") if isinstance(tick, dict) else None
            if isinstance(candidate_delete_count, int) and not isinstance(candidate_delete_count, bool):
                candidate_delete_count_total += candidate_delete_count
            if isinstance(orphan_count, int) and not isinstance(orphan_count, bool):
                orphan_count_total += orphan_count
            if isinstance(stored_count, int) and not isinstance(stored_count, bool):
                stored_count_total += stored_count
            tick_result = "candidate_delete_page" if candidate_delete_count else "no_candidate_page"
            tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
            next_cursor = tick.get("next_cursor") if isinstance(tick, dict) else None
            current_cursor = str(next_cursor).strip() if isinstance(next_cursor, str) and next_cursor.strip() else None
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    stopped_at = datetime.now(UTC)
    return {
        "profile": "artifact-storage-deletion-plan-page-daemon-run-v1",
        "status": status,
        "worker_id": worker_id,
        "prefix": prefix,
        "limit": limit,
        "initial_cursor": cursor.strip() if isinstance(cursor, str) and cursor.strip() else None,
        "next_cursor": current_cursor,
        "minimum_age_seconds": min_age_seconds,
        "tick_interval_seconds": tick_interval_seconds,
        "tick_count": tick_count,
        "candidate_delete_count_total": candidate_delete_count_total,
        "orphan_count_total": orphan_count_total,
        "stored_count_total": stored_count_total,
        "tick_result_counts": tick_result_counts,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "execution_policy": {
            "plan_profile": "artifact_storage_deletion_plan_page",
            "dry_run_only": True,
            "delete_execution": False,
            "approval_write": False,
            "cursor_persisted": False,
            "cross_page_consistent_snapshot": False,
        },
        "limitations": [
            "single_process_artifact_storage_deletion_plan_page_daemon",
            "dry_run_page_plan_only",
            "page_scope_only",
            "cursor_not_persisted",
            "not_delete_execution",
            "not_deletion_approval_writer",
            "not_cross_page_consistent_snapshot",
            "not_storage_inventory_manifest_reader",
            "not_object_lock_verification",
            "not_exactly_once_worker_runtime",
        ],
    }


def _validate_artifact_storage_deletion_plan_page_daemon_request(
    *,
    worker_id: str,
    prefix: str | None,
    limit: int,
    cursor: str | None,
    min_age_seconds: int,
    tick_interval_seconds: float,
    max_ticks: int | None,
) -> str:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if prefix is not None and not isinstance(prefix, str):
        raise ValueError("prefix must be a string when provided")
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be >= 1")
    if cursor is not None and not isinstance(cursor, str):
        raise ValueError("cursor must be a string when provided")
    if isinstance(min_age_seconds, bool) or min_age_seconds < 0:
        raise ValueError("min_age_seconds must be non-negative")
    if isinstance(tick_interval_seconds, bool) or tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip()


def run_artifact_storage_missing_reference_daemon(
    *,
    worker_id: str = "artifact-storage-missing-reference-local-0",
    prefix: str | None = None,
    limit: int = 100,
    tick_interval_seconds: float = 3600.0,
    max_ticks: int | None = None,
    missing_reference_profile_fn: Callable[..., dict[str, object]] = artifact_storage_missing_reference_profile,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id = _validate_artifact_storage_missing_reference_daemon_request(
        worker_id=worker_id,
        prefix=prefix,
        limit=limit,
        tick_interval_seconds=tick_interval_seconds,
        max_ticks=max_ticks,
    )
    prefix = prefix.strip() if isinstance(prefix, str) and prefix.strip() else None
    session_factory = session_factory or SessionLocal

    started_at = datetime.now(UTC)
    tick_count = 0
    missing_reference_count_total = 0
    missing_storage_key_count_total = 0
    active_reference_count_total = 0
    stored_key_count_total = 0
    tick_result_counts: dict[str, int] = {}
    last_tick: object | None = None
    status = "stopped"
    try:
        while max_ticks is None or tick_count < max_ticks:
            db = session_factory()
            try:
                tick = missing_reference_profile_fn(db, prefix=prefix, limit=limit)
                _commit_session(db)
            except Exception:
                _rollback_session(db)
                raise
            finally:
                _close_session(db)
            safe_tick = _sanitize_public_payload(tick)
            last_tick = safe_tick
            tick_count += 1
            missing_reference_count = tick.get("missing_reference_count") if isinstance(tick, dict) else None
            missing_storage_key_count = tick.get("missing_storage_key_count") if isinstance(tick, dict) else None
            active_reference_count = tick.get("active_reference_count") if isinstance(tick, dict) else None
            stored_key_count = tick.get("stored_key_count") if isinstance(tick, dict) else None
            if isinstance(missing_reference_count, int) and not isinstance(missing_reference_count, bool):
                missing_reference_count_total += missing_reference_count
            if isinstance(missing_storage_key_count, int) and not isinstance(missing_storage_key_count, bool):
                missing_storage_key_count_total += missing_storage_key_count
            if isinstance(active_reference_count, int) and not isinstance(active_reference_count, bool):
                active_reference_count_total += active_reference_count
            if isinstance(stored_key_count, int) and not isinstance(stored_key_count, bool):
                stored_key_count_total += stored_key_count
            tick_result = "missing_references_found" if missing_reference_count else "no_missing_references"
            tick_result_counts[tick_result] = tick_result_counts.get(tick_result, 0) + 1
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    stopped_at = datetime.now(UTC)
    return {
        "profile": "artifact-storage-missing-reference-daemon-run-v1",
        "status": status,
        "worker_id": worker_id,
        "prefix": prefix,
        "limit": limit,
        "tick_interval_seconds": tick_interval_seconds,
        "tick_count": tick_count,
        "missing_reference_count_total": missing_reference_count_total,
        "missing_storage_key_count_total": missing_storage_key_count_total,
        "active_reference_count_total": active_reference_count_total,
        "stored_key_count_total": stored_key_count_total,
        "tick_result_counts": tick_result_counts,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "execution_policy": {
            "missing_reference_profile": "artifact_storage_missing_reference_profile",
            "metadata_only": True,
            "payload_bytes_read": False,
            "storage_listing_read": True,
            "inventory_manifest_read": False,
            "delete_execution": False,
            "repair_execution": False,
        },
        "limitations": [
            "single_process_artifact_storage_missing_reference_daemon",
            "metadata_only_missing_reference_profile",
            "live_listing_required",
            "not_inventory_manifest_reader",
            "not_cross_page_consistent_snapshot",
            "payload_bytes_not_read",
            "not_payload_fixity_verification",
            "not_repair_executor",
            "not_delete_execution",
            "raw_urls_not_returned",
            "not_exactly_once_worker_runtime",
        ],
    }


def _validate_artifact_storage_missing_reference_daemon_request(
    *,
    worker_id: str,
    prefix: str | None,
    limit: int,
    tick_interval_seconds: float,
    max_ticks: int | None,
) -> str:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if prefix is not None and not isinstance(prefix, str):
        raise ValueError("prefix must be a string when provided")
    if isinstance(limit, bool) or limit < 0:
        raise ValueError("limit must be non-negative")
    if isinstance(tick_interval_seconds, bool) or tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip()


def run_artifact_storage_object_lock_readiness_daemon(
    *,
    worker_id: str = "artifact-storage-object-lock-readiness-local-0",
    limit: int = 100,
    tick_interval_seconds: float = 3600.0,
    max_ticks: int | None = None,
    object_lock_readiness_profile_fn: Callable[..., dict[str, object]] = artifact_storage_object_lock_readiness_profile,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id = _validate_artifact_storage_object_lock_readiness_daemon_request(
        worker_id=worker_id,
        limit=limit,
        tick_interval_seconds=tick_interval_seconds,
        max_ticks=max_ticks,
    )
    session_factory = session_factory or SessionLocal

    started_at = datetime.now(UTC)
    tick_count = 0
    active_reference_count_total = 0
    distinct_storage_key_count_total = 0
    readiness_status_counts: dict[str, int] = {}
    backend_object_lock_status_counts: dict[str, int] = {}
    last_tick: object | None = None
    status = "stopped"
    try:
        while max_ticks is None or tick_count < max_ticks:
            db = session_factory()
            try:
                tick = object_lock_readiness_profile_fn(db, limit=limit)
                _commit_session(db)
            except Exception:
                _rollback_session(db)
                raise
            finally:
                _close_session(db)
            safe_tick = _sanitize_public_payload(tick)
            last_tick = safe_tick
            tick_count += 1
            reference_coverage = tick.get("reference_coverage") if isinstance(tick, dict) else None
            if isinstance(reference_coverage, dict):
                active_reference_count = reference_coverage.get("active_reference_count")
                distinct_storage_key_count = reference_coverage.get("distinct_storage_key_count")
                if isinstance(active_reference_count, int) and not isinstance(active_reference_count, bool):
                    active_reference_count_total += active_reference_count
                if isinstance(distinct_storage_key_count, int) and not isinstance(distinct_storage_key_count, bool):
                    distinct_storage_key_count_total += distinct_storage_key_count
            readiness = tick.get("readiness") if isinstance(tick, dict) else None
            readiness_status = "unknown"
            backend_object_lock_status = "unknown"
            if isinstance(readiness, dict):
                readiness_status = str(readiness.get("readiness_status") or "unknown")
                backend_object_lock_status = str(readiness.get("backend_object_lock_status") or "unknown")
            readiness_status_counts[readiness_status] = readiness_status_counts.get(readiness_status, 0) + 1
            backend_object_lock_status_counts[backend_object_lock_status] = (
                backend_object_lock_status_counts.get(backend_object_lock_status, 0) + 1
            )
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    stopped_at = datetime.now(UTC)
    return {
        "profile": "artifact-storage-object-lock-readiness-daemon-run-v1",
        "status": status,
        "worker_id": worker_id,
        "limit": limit,
        "tick_interval_seconds": tick_interval_seconds,
        "tick_count": tick_count,
        "active_reference_count_total": active_reference_count_total,
        "distinct_storage_key_count_total": distinct_storage_key_count_total,
        "readiness_status_counts": readiness_status_counts,
        "backend_object_lock_status_counts": backend_object_lock_status_counts,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "execution_policy": {
            "readiness_profile": "artifact_storage_object_lock_readiness_profile",
            "metadata_only": True,
            "payload_bytes_read": False,
            "storage_listing_read": False,
            "object_lock_configured": False,
            "object_lock_verified": False,
            "legal_hold_written": False,
            "retention_policy_enforced": False,
            "delete_execution": False,
        },
        "limitations": [
            "single_process_artifact_storage_object_lock_readiness_daemon",
            "metadata_only_retention_readiness_profile",
            "reference_coverage_counts_only",
            "not_object_lock_configuration",
            "not_object_lock_verification",
            "not_legal_hold_writer",
            "not_retention_policy_enforcement",
            "not_delete_execution",
            "not_storage_inventory_reader",
            "not_payload_fixity_verification",
            "payload_bytes_not_read",
            "raw_urls_not_returned",
            "artifact_paths_not_returned",
            "not_exactly_once_worker_runtime",
        ],
    }


def _validate_artifact_storage_object_lock_readiness_daemon_request(
    *,
    worker_id: str,
    limit: int,
    tick_interval_seconds: float,
    max_ticks: int | None,
) -> str:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if isinstance(limit, bool) or limit < 0:
        raise ValueError("limit must be non-negative")
    if isinstance(tick_interval_seconds, bool) or tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip()


def _validate_search_indexer_daemon_request(
    *,
    worker_id: str,
    batch_size: int,
    tick_interval_seconds: float,
    max_ticks: int | None,
) -> str:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if isinstance(batch_size, bool) or batch_size < 1:
        raise ValueError("batch_size must be >= 1")
    if tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip()


def _validate_search_index_work_item_daemon_request(
    *,
    worker_id: str,
    worker_group: str,
    worker_lease_duration_seconds: int,
    worker_heartbeat_interval_seconds: int,
    worker_lease_enabled: bool,
    tick_interval_seconds: float,
    visibility_timeout_seconds: int,
    retry_delay_seconds: int,
    max_work_items_per_tick: int,
    max_ticks: int | None,
) -> str:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if not isinstance(worker_group, str) or not worker_group.strip():
        raise ValueError("worker_group is required")
    if not isinstance(worker_lease_enabled, bool):
        raise ValueError("worker_lease_enabled must be a boolean")
    if isinstance(worker_lease_duration_seconds, bool) or not 1 <= worker_lease_duration_seconds <= 3600:
        raise ValueError("worker_lease_duration_seconds must be between 1 and 3600")
    if isinstance(worker_heartbeat_interval_seconds, bool) or not 1 <= worker_heartbeat_interval_seconds <= 3600:
        raise ValueError("worker_heartbeat_interval_seconds must be between 1 and 3600")
    if worker_heartbeat_interval_seconds > worker_lease_duration_seconds:
        raise ValueError("worker_heartbeat_interval_seconds must be <= worker_lease_duration_seconds")
    if isinstance(tick_interval_seconds, bool) or tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if isinstance(visibility_timeout_seconds, bool) or not 1 <= visibility_timeout_seconds <= 3600:
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
        raise ValueError("retry_delay_seconds must be between 0 and 86400")
    if isinstance(max_work_items_per_tick, bool) or not 1 <= max_work_items_per_tick <= 100:
        raise ValueError("max_work_items_per_tick must be between 1 and 100")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip(), worker_group.strip()


def _validate_search_index_worker_fleet_target_applier_daemon_request(
    *,
    orchestrator_id: str,
    worker_group: str | None,
    visibility_timeout_seconds: int,
    tick_interval_seconds: float,
    max_targets_per_tick: int,
    max_ticks: int | None,
    dry_run: bool,
    complete_dry_run: bool,
    observed_worker_count: int | None,
) -> tuple[str, str | None]:
    if not isinstance(orchestrator_id, str) or not orchestrator_id.strip():
        raise ValueError("orchestrator_id is required")
    normalized_worker_group = None
    if worker_group is not None:
        if not isinstance(worker_group, str) or not worker_group.strip():
            raise ValueError("worker_group must be non-empty when provided")
        normalized_worker_group = worker_group.strip()
    if isinstance(visibility_timeout_seconds, bool) or not 1 <= visibility_timeout_seconds <= 3600:
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    if isinstance(tick_interval_seconds, bool) or tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if isinstance(max_targets_per_tick, bool) or not 1 <= max_targets_per_tick <= 100:
        raise ValueError("max_targets_per_tick must be between 1 and 100")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    if not isinstance(dry_run, bool):
        raise ValueError("dry_run must be a boolean")
    if not isinstance(complete_dry_run, bool):
        raise ValueError("complete_dry_run must be a boolean")
    if observed_worker_count is not None and (
        isinstance(observed_worker_count, bool)
        or not isinstance(observed_worker_count, int)
        or observed_worker_count < 0
    ):
        raise ValueError("observed_worker_count must be >= 0")
    if complete_dry_run and not dry_run:
        raise ValueError("complete_dry_run is only valid when dry_run is enabled")
    return orchestrator_id.strip(), normalized_worker_group


def _validate_search_index_worker_fleet_target_kubernetes_scale_request(
    *,
    kubernetes_api_server_url: str | None,
    kubernetes_namespace: str | None,
    kubernetes_deployment_name: str | None,
    kubernetes_bearer_token_env: str | None,
    kubernetes_bearer_token_file: str | None,
    kubernetes_insecure_skip_tls_verify: bool,
    kubernetes_timeout_seconds: int,
) -> tuple[str, str, str, str | None, str, str | None, bool, int]:
    api_server_url = _required_trimmed_text(
        kubernetes_api_server_url,
        field_name="kubernetes_api_server_url",
        max_length=2048,
    ).rstrip("/")
    if not api_server_url.startswith(("https://", "http://")):
        raise ValueError("kubernetes_api_server_url must start with http:// or https://")
    namespace = _required_trimmed_text(
        kubernetes_namespace,
        field_name="kubernetes_namespace",
        max_length=253,
    )
    deployment_name = _required_trimmed_text(
        kubernetes_deployment_name,
        field_name="kubernetes_deployment_name",
        max_length=253,
    )
    if not isinstance(kubernetes_insecure_skip_tls_verify, bool):
        raise ValueError("kubernetes_insecure_skip_tls_verify must be a boolean")
    if (
        isinstance(kubernetes_timeout_seconds, bool)
        or not isinstance(kubernetes_timeout_seconds, int)
        or not 1 <= kubernetes_timeout_seconds <= 30
    ):
        raise ValueError("kubernetes_timeout_seconds must be between 1 and 30")
    bearer_token = None
    bearer_token_source = "none"
    bearer_token_file_hash_prefix = None
    if kubernetes_bearer_token_env is not None and kubernetes_bearer_token_file is not None:
        raise ValueError("kubernetes_bearer_token_source_ambiguous")
    if kubernetes_bearer_token_env is not None:
        bearer_token_env = _required_trimmed_text(
            kubernetes_bearer_token_env,
            field_name="kubernetes_bearer_token_env",
            max_length=255,
        )
        token_from_env = os.environ.get(bearer_token_env)
        if token_from_env is None or not token_from_env.strip():
            raise ValueError("environment variable configured by kubernetes_bearer_token_env is not set")
        bearer_token = token_from_env.strip()
        bearer_token_source = "env"
    elif kubernetes_bearer_token_file is not None:
        bearer_token_file = _required_trimmed_text(
            kubernetes_bearer_token_file,
            field_name="kubernetes_bearer_token_file",
            max_length=4096,
        )
        bearer_token = _read_kubernetes_bearer_token_file(bearer_token_file)
        bearer_token_source = "file"
        bearer_token_file_hash_prefix = _stable_hash_prefix(bearer_token_file)
    return (
        api_server_url,
        namespace,
        deployment_name,
        bearer_token,
        bearer_token_source,
        bearer_token_file_hash_prefix,
        not kubernetes_insecure_skip_tls_verify,
        kubernetes_timeout_seconds,
    )


def _read_kubernetes_bearer_token_file(token_file: str) -> str:
    try:
        token = Path(token_file).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as exc:
        raise ValueError("kubernetes_bearer_token_file_unreadable") from exc
    if not token:
        raise ValueError("kubernetes_bearer_token_file_empty")
    return token


def _validated_cli_webhook_url(webhook_url: str | None, *, allow_insecure_http: bool = False) -> tuple[str, ParseResult]:
    webhook_url_text = _required_trimmed_text(webhook_url, field_name="webhook_url", max_length=2048)
    parsed_url = urlparse(webhook_url_text)
    if parsed_url.scheme not in {"https", "http"} or not parsed_url.netloc:
        raise ValueError("webhook_url must be an absolute https URL")
    if parsed_url.scheme != "https" and not allow_insecure_http:
        raise ValueError("webhook_url must use https unless allow_insecure_http is true")
    return webhook_url_text, parsed_url


def _resolve_cli_webhook_url(
    *,
    webhook_url: str | None,
    webhook_url_env: str | None,
    webhook_url_file: str | None,
    require_value: bool,
    allow_insecure_http: bool = False,
) -> tuple[str | None, str | None]:
    sources = [
        source
        for source, value in (
            ("argument", webhook_url),
            ("environment", webhook_url_env),
            ("file", webhook_url_file),
        )
        if isinstance(value, str) and value.strip()
    ]
    if len(sources) > 1:
        raise ValueError("provide only one of webhook_url, webhook_url_env, or webhook_url_file")
    if not sources:
        if require_value:
            raise ValueError("webhook_url is required")
        return None, None
    source = sources[0]
    if source == "argument":
        value = webhook_url
    elif source == "environment":
        env_name = _required_trimmed_text(webhook_url_env, field_name="webhook_url_env", max_length=255)
        value = os.environ.get(env_name)
        if not isinstance(value, str) or not value.strip():
            raise ValueError("webhook_url_env is unset or empty")
    else:
        file_path = _required_trimmed_text(webhook_url_file, field_name="webhook_url_file", max_length=2048)
        try:
            value = Path(file_path).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError) as exc:
            raise ValueError("webhook_url_file_unreadable") from exc
        if not value:
            raise ValueError("webhook_url_file_empty")
    webhook_url_text, _parsed_url = _validated_cli_webhook_url(value, allow_insecure_http=allow_insecure_http)
    return webhook_url_text, source


def _required_trimmed_text(value: object, *, field_name: str, max_length: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} is required")
    normalized = value.strip()
    if len(normalized) > max_length:
        raise ValueError(f"{field_name} must be <= {max_length} characters")
    return normalized


def _optional_trimmed_text(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _stable_hash_prefix(value: object, *, length: int = 16) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:length]


def _httpx_response_json_object(response: object) -> dict[str, object]:
    json_fn = getattr(response, "json", None)
    if not callable(json_fn):
        return {}
    try:
        payload = json_fn()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _kubernetes_scale_self_subject_access_review_body(
    *,
    namespace: str,
    deployment_name: str,
    verb: str,
) -> dict[str, object]:
    return {
        "apiVersion": "authorization.k8s.io/v1",
        "kind": "SelfSubjectAccessReview",
        "spec": {
            "resourceAttributes": {
                "namespace": namespace,
                "verb": verb,
                "group": "apps",
                "resource": "deployments",
                "subresource": "scale",
                "name": deployment_name,
            }
        },
    }


def _kubernetes_scale_self_subject_access_review_result(
    *,
    verb: str,
    response: object,
) -> dict[str, object]:
    status_code = getattr(response, "status_code", None)
    result: dict[str, object] = {
        "verb": verb,
        "check_result": "failed",
        "allowed": False,
        "denied": False,
        "error_kind": None,
        "kubernetes_http_status_code": status_code if isinstance(status_code, int) else None,
        "reason_present": False,
        "reason_hash_prefix": None,
        "evaluation_error_present": False,
        "evaluation_error_hash_prefix": None,
    }
    if not isinstance(status_code, int) or isinstance(status_code, bool):
        result["error_kind"] = "kubernetes_http_status_invalid"
        return result
    if not 200 <= status_code <= 299:
        result["error_kind"] = f"kubernetes_http_{status_code}"
        return result

    payload = _httpx_response_json_object(response)
    status = payload.get("status") if isinstance(payload, dict) else None
    if not isinstance(status, dict):
        result["error_kind"] = "kubernetes_self_subject_access_review_status_missing"
        return result
    allowed = status.get("allowed") is True
    denied = status.get("denied") is True
    result["allowed"] = allowed
    result["denied"] = denied
    reason = status.get("reason")
    if isinstance(reason, str) and reason:
        result["reason_present"] = True
        result["reason_hash_prefix"] = _stable_hash_prefix(reason)
    evaluation_error = status.get("evaluationError")
    if isinstance(evaluation_error, str) and evaluation_error:
        result["evaluation_error_present"] = True
        result["evaluation_error_hash_prefix"] = _stable_hash_prefix(evaluation_error)
    if allowed:
        result["check_result"] = "allowed"
    else:
        result["check_result"] = "denied" if denied or not allowed else "failed"
    return result


def _validate_search_index_alert_notification_delivery_daemon_request(
    *,
    worker_id: str,
    dry_run: bool,
    webhook_url: str | None,
    webhook_url_env: str | None,
    webhook_url_file: str | None,
    allow_insecure_http: bool,
    tick_interval_seconds: float,
    retry_delay_seconds: int,
    timeout_seconds: int,
    max_notifications_per_tick: int,
    max_ticks: int | None,
) -> str:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if not isinstance(dry_run, bool):
        raise ValueError("dry_run must be a boolean")
    if not isinstance(allow_insecure_http, bool):
        raise ValueError("allow_insecure_http must be a boolean")
    webhook_source_count = sum(
        1
        for value in (webhook_url, webhook_url_env, webhook_url_file)
        if isinstance(value, str) and value.strip()
    )
    if webhook_source_count > 1:
        raise ValueError("provide only one of webhook_url, webhook_url_env, or webhook_url_file")
    if webhook_source_count != 1:
        raise ValueError("webhook_url, webhook_url_env, or webhook_url_file is required")
    if webhook_url:
        _validated_cli_webhook_url(webhook_url, allow_insecure_http=allow_insecure_http)
    elif webhook_url_env:
        _required_trimmed_text(webhook_url_env, field_name="webhook_url_env", max_length=255)
    elif webhook_url_file:
        _required_trimmed_text(webhook_url_file, field_name="webhook_url_file", max_length=4096)
    if isinstance(tick_interval_seconds, bool) or tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
        raise ValueError("retry_delay_seconds must be between 0 and 86400")
    if isinstance(timeout_seconds, bool) or not 1 <= timeout_seconds <= 30:
        raise ValueError("timeout_seconds must be between 1 and 30")
    if isinstance(max_notifications_per_tick, bool) or not 1 <= max_notifications_per_tick <= 100:
        raise ValueError("max_notifications_per_tick must be between 1 and 100")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip()


def _validate_generated_site_schedule_worker_daemon_request(
    *,
    worker_id: str,
    tick_interval_seconds: float,
    visibility_timeout_seconds: int,
    max_ticks: int | None,
) -> str:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if isinstance(visibility_timeout_seconds, bool) or not (1 <= visibility_timeout_seconds <= 3600):
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip()


def _validate_generated_site_selector_drift_repair_planner_daemon_request(
    *,
    worker_id: str,
    tick_interval_seconds: float,
    visibility_timeout_seconds: int,
    max_ticks: int | None,
) -> str:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if isinstance(tick_interval_seconds, bool) or tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if isinstance(visibility_timeout_seconds, bool) or not (1 <= visibility_timeout_seconds <= 3600):
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip()


def _validate_generated_site_payload_quality_notification_worker_daemon_request(
    *,
    worker_id: str,
    dry_run: bool,
    webhook_url: str | None,
    webhook_url_env: str | None,
    webhook_url_file: str | None,
    allow_insecure_http: bool,
    timeout_seconds: int,
    tick_interval_seconds: float,
    visibility_timeout_seconds: int,
    retry_delay_seconds: int,
    max_notifications_per_tick: int,
    max_ticks: int | None,
) -> str:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if not isinstance(dry_run, bool):
        raise ValueError("dry_run must be a boolean")
    if not isinstance(allow_insecure_http, bool):
        raise ValueError("allow_insecure_http must be a boolean")
    webhook_source_count = sum(
        1
        for value in (webhook_url, webhook_url_env, webhook_url_file)
        if isinstance(value, str) and value.strip()
    )
    if webhook_source_count > 1:
        raise ValueError("provide only one of webhook_url, webhook_url_env, or webhook_url_file")
    if not dry_run:
        if webhook_source_count != 1:
            raise ValueError("webhook_url, webhook_url_env, or webhook_url_file is required when send is enabled")
        if webhook_url:
            _validated_cli_webhook_url(webhook_url, allow_insecure_http=allow_insecure_http)
        elif webhook_url_env:
            _required_trimmed_text(webhook_url_env, field_name="webhook_url_env", max_length=255)
        elif webhook_url_file:
            _required_trimmed_text(webhook_url_file, field_name="webhook_url_file", max_length=4096)
    if isinstance(timeout_seconds, bool) or not 1 <= timeout_seconds <= 30:
        raise ValueError("timeout_seconds must be between 1 and 30")
    if isinstance(tick_interval_seconds, bool) or tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if isinstance(visibility_timeout_seconds, bool) or not (1 <= visibility_timeout_seconds <= 3600):
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
        raise ValueError("retry_delay_seconds must be between 0 and 86400")
    if isinstance(max_notifications_per_tick, bool) or not 1 <= max_notifications_per_tick <= 100:
        raise ValueError("max_notifications_per_tick must be between 1 and 100")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip()


def _validate_frontier_ready_queue_lag_notification_worker_daemon_request(
    *,
    worker_id: str,
    dry_run: bool,
    webhook_url: str | None,
    webhook_url_env: str | None,
    webhook_url_file: str | None,
    allow_insecure_http: bool,
    timeout_seconds: int,
    tick_interval_seconds: float,
    visibility_timeout_seconds: int,
    retry_delay_seconds: int,
    max_notifications_per_tick: int,
    max_ticks: int | None,
) -> str:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if not isinstance(dry_run, bool):
        raise ValueError("dry_run must be a boolean")
    if not isinstance(allow_insecure_http, bool):
        raise ValueError("allow_insecure_http must be a boolean")
    webhook_source_count = sum(
        1
        for value in (webhook_url, webhook_url_env, webhook_url_file)
        if isinstance(value, str) and value.strip()
    )
    if webhook_source_count > 1:
        raise ValueError("provide only one of webhook_url, webhook_url_env, or webhook_url_file")
    if not dry_run:
        if webhook_source_count != 1:
            raise ValueError("webhook_url, webhook_url_env, or webhook_url_file is required when send is enabled")
        if webhook_url:
            _validated_cli_webhook_url(webhook_url, allow_insecure_http=allow_insecure_http)
        elif webhook_url_env:
            _required_trimmed_text(webhook_url_env, field_name="webhook_url_env", max_length=255)
        elif webhook_url_file:
            _required_trimmed_text(webhook_url_file, field_name="webhook_url_file", max_length=4096)
    if isinstance(timeout_seconds, bool) or not 1 <= timeout_seconds <= 30:
        raise ValueError("timeout_seconds must be between 1 and 30")
    if isinstance(tick_interval_seconds, bool) or tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if isinstance(visibility_timeout_seconds, bool) or not (1 <= visibility_timeout_seconds <= 3600):
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
        raise ValueError("retry_delay_seconds must be between 0 and 86400")
    if isinstance(max_notifications_per_tick, bool) or not 1 <= max_notifications_per_tick <= 100:
        raise ValueError("max_notifications_per_tick must be between 1 and 100")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip()


def _validate_frontier_worker_lease_liveness_notification_worker_daemon_request(
    *,
    worker_id: str,
    dry_run: bool,
    webhook_url: str | None,
    webhook_url_env: str | None,
    webhook_url_file: str | None,
    allow_insecure_http: bool,
    timeout_seconds: int,
    tick_interval_seconds: float,
    visibility_timeout_seconds: int,
    retry_delay_seconds: int,
    max_notifications_per_tick: int,
    max_ticks: int | None,
) -> str:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if not isinstance(dry_run, bool):
        raise ValueError("dry_run must be a boolean")
    if not isinstance(allow_insecure_http, bool):
        raise ValueError("allow_insecure_http must be a boolean")
    webhook_source_count = sum(
        1
        for value in (webhook_url, webhook_url_env, webhook_url_file)
        if isinstance(value, str) and value.strip()
    )
    if webhook_source_count > 1:
        raise ValueError("provide only one of webhook_url, webhook_url_env, or webhook_url_file")
    if not dry_run:
        if webhook_source_count != 1:
            raise ValueError("webhook_url, webhook_url_env, or webhook_url_file is required when send is enabled")
        if webhook_url:
            _validated_cli_webhook_url(webhook_url, allow_insecure_http=allow_insecure_http)
        elif webhook_url_env:
            _required_trimmed_text(webhook_url_env, field_name="webhook_url_env", max_length=255)
        elif webhook_url_file:
            _required_trimmed_text(webhook_url_file, field_name="webhook_url_file", max_length=4096)
    if isinstance(timeout_seconds, bool) or not 1 <= timeout_seconds <= 30:
        raise ValueError("timeout_seconds must be between 1 and 30")
    if isinstance(tick_interval_seconds, bool) or tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if isinstance(visibility_timeout_seconds, bool) or not (1 <= visibility_timeout_seconds <= 3600):
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
        raise ValueError("retry_delay_seconds must be between 0 and 86400")
    if isinstance(max_notifications_per_tick, bool) or not 1 <= max_notifications_per_tick <= 100:
        raise ValueError("max_notifications_per_tick must be between 1 and 100")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip()


def _validate_generated_prompt_model_offline_replay_worker_daemon_request(
    *,
    worker_id: str,
    tick_interval_seconds: float,
    visibility_timeout_seconds: int,
    min_pass_rate: float,
    complete: bool,
    max_ticks: int | None,
) -> str:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if isinstance(tick_interval_seconds, bool) or tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if isinstance(visibility_timeout_seconds, bool) or not (1 <= visibility_timeout_seconds <= 3600):
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    if isinstance(min_pass_rate, bool) or not isinstance(min_pass_rate, (int, float)):
        raise ValueError("min_pass_rate must be a number between 0 and 1")
    if min_pass_rate < 0 or min_pass_rate > 1:
        raise ValueError("min_pass_rate must be a number between 0 and 1")
    if not isinstance(complete, bool):
        raise ValueError("complete must be a boolean")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip()


def _validate_generated_learning_snapshot_export_worker_daemon_request(
    *,
    worker_id: str,
    tick_interval_seconds: float,
    visibility_timeout_seconds: int,
    complete: bool,
    max_ticks: int | None,
) -> str:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if isinstance(tick_interval_seconds, bool) or tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if isinstance(visibility_timeout_seconds, bool) or not (1 <= visibility_timeout_seconds <= 3600):
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    if not isinstance(complete, bool):
        raise ValueError("complete must be a boolean")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip()


def _validate_generated_site_frontier_payload_writer_daemon_request(
    *,
    crawler_id: int,
    worker_id: str,
    tick_interval_seconds: float,
    limit: int,
    max_source_bytes: int,
    max_text_chars: int,
    apply: bool,
    use_work_items: bool,
    worker_group: str,
    worker_lease_duration_seconds: int,
    worker_heartbeat_interval_seconds: int,
    worker_lease_enabled: bool,
    visibility_timeout_seconds: int,
    retry_delay_seconds: int,
    max_ticks: int | None,
) -> tuple[str, str]:
    if isinstance(crawler_id, bool) or not isinstance(crawler_id, int) or crawler_id < 1:
        raise ValueError("crawler_id must be a positive integer")
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if isinstance(tick_interval_seconds, bool) or tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if isinstance(limit, bool) or not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    if isinstance(max_source_bytes, bool) or not 1 <= max_source_bytes <= 1_048_576:
        raise ValueError("max_source_bytes must be between 1 and 1048576")
    if isinstance(max_text_chars, bool) or not 1 <= max_text_chars <= 100_000:
        raise ValueError("max_text_chars must be between 1 and 100000")
    if not isinstance(apply, bool):
        raise ValueError("apply must be a boolean")
    if not isinstance(use_work_items, bool):
        raise ValueError("use_work_items must be a boolean")
    if not isinstance(worker_group, str) or not worker_group.strip():
        raise ValueError("worker_group is required")
    if len(worker_group.strip()) > 96:
        raise ValueError("worker_group must be <= 96 characters")
    if isinstance(worker_lease_duration_seconds, bool) or not 1 <= worker_lease_duration_seconds <= 3600:
        raise ValueError("worker_lease_duration_seconds must be between 1 and 3600")
    if isinstance(worker_heartbeat_interval_seconds, bool) or not 1 <= worker_heartbeat_interval_seconds <= 3600:
        raise ValueError("worker_heartbeat_interval_seconds must be between 1 and 3600")
    if worker_heartbeat_interval_seconds > worker_lease_duration_seconds:
        raise ValueError("worker_heartbeat_interval_seconds must be <= worker_lease_duration_seconds")
    if not isinstance(worker_lease_enabled, bool):
        raise ValueError("worker_lease_enabled must be a boolean")
    if isinstance(visibility_timeout_seconds, bool) or not 1 <= visibility_timeout_seconds <= 3600:
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
        raise ValueError("retry_delay_seconds must be between 0 and 86400")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip(), worker_group.strip()


def _validate_worker_daemon_request(
    *,
    worker_id: str,
    shard_id: int,
    crawl_job_id: int | None,
    tick_interval_seconds: float,
    lease_duration_seconds: int,
    heartbeat_interval_seconds: int,
    worker_lease_generation: int | None,
    host_partition_id: int | None,
    max_ticks: int | None,
) -> str:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if isinstance(shard_id, bool) or shard_id < 0:
        raise ValueError("shard_id must be >= 0")
    if crawl_job_id is not None and (isinstance(crawl_job_id, bool) or crawl_job_id < 1):
        raise ValueError("crawl_job_id must be >= 1")
    if tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if isinstance(lease_duration_seconds, bool) or lease_duration_seconds < 1:
        raise ValueError("lease_duration_seconds must be >= 1")
    if isinstance(heartbeat_interval_seconds, bool) or heartbeat_interval_seconds < 1:
        raise ValueError("heartbeat_interval_seconds must be >= 1")
    if heartbeat_interval_seconds > lease_duration_seconds:
        raise ValueError("heartbeat_interval_seconds must be <= lease_duration_seconds")
    if (
        worker_lease_generation is not None
        and (isinstance(worker_lease_generation, bool) or worker_lease_generation < 1)
    ):
        raise ValueError("worker_lease_generation must be >= 1")
    if host_partition_id is not None and (isinstance(host_partition_id, bool) or host_partition_id < 0):
        raise ValueError("host_partition_id must be >= 0")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip()


def _public_mapping(payload: dict[str, object]) -> dict[str, object]:
    return {
        key: value
        for key, value in payload.items()
        if not any(marker in key.lower() for marker in _SENSITIVE_KEY_MARKERS)
    }


def _nested_payload_writer_result(value: object) -> object | None:
    if not isinstance(value, dict):
        return None
    direct = value.get("payload_writer_result")
    if isinstance(direct, dict):
        return direct
    extraction = value.get("extraction_result")
    if isinstance(extraction, dict) and isinstance(extraction.get("payload_writer_result"), dict):
        return extraction.get("payload_writer_result")
    return None


def _nested_payload_written(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    if value.get("payload_written") is True:
        return True
    extraction = value.get("extraction_result")
    return isinstance(extraction, dict) and extraction.get("payload_written") is True


def _nested_payload_bytes_read(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    if value.get("payload_bytes_read") is True:
        return True
    extraction = value.get("extraction_result")
    return isinstance(extraction, dict) and extraction.get("payload_bytes_read") is True


def _payload_quality_public_claim(claim: dict[str, object]) -> dict[str, object]:
    public_claim = _sanitize_public_payload(claim)
    if isinstance(public_claim, dict):
        public_claim.pop("claim_token", None)
        public_claim["claim_token_returned_once"] = False
        policy = public_claim.get("execution_policy")
        if isinstance(policy, dict):
            policy = dict(policy)
        else:
            policy = {}
        policy["raw_claim_token_returned_once"] = False
        policy["raw_claim_token_returned"] = False
        public_claim["execution_policy"] = policy
    return public_claim if isinstance(public_claim, dict) else {}


def _payload_quality_notification_delivery_worker_policy(*, notification_delivery: bool) -> dict[str, object]:
    return {
        "queue": "generated_site_crawler_payload_quality_alert_notifications",
        "claim_next": True,
        "delivery_result_record": True,
        "notification_delivery": notification_delivery,
        "explicit_send_required": True,
        "dry_run_default": True,
        "https_required_by_default": True,
        "low_cardinality_payload_only": True,
        "payload_bytes_read": False,
        "webhook_url_required_at_delivery_time": True,
        "webhook_url_returned": False,
        "webhook_url_hash_only_returned": True,
        "raw_claim_token_returned": False,
        "raw_worker_identity_returned": False,
        "auto_remediation": False,
    }


def _payload_quality_notification_delivery_worker_limitations() -> list[str]:
    return [
        "payload_quality_alert_notification_delivery_worker_tick",
        "bounded_single_notification_delivery",
        "low_cardinality_notification_payload",
        "webhook_url_required_at_delivery_time",
        "webhook_url_hash_only_returned",
        "raw_webhook_urls_not_returned",
        "claim_token_not_returned",
        "not_secret_manager",
        "not_alertmanager_delivery",
        "not_on_call_rotation_system",
        "not_auto_repair_controller",
        "not_distributed_notification_worker_fleet",
        "not_exactly_once_worker_runtime",
    ]


def _frontier_ready_queue_lag_notification_public_claim(claim: dict[str, object]) -> dict[str, object]:
    public_claim = _sanitize_public_payload(claim)
    if isinstance(public_claim, dict):
        public_claim.pop("claim_token", None)
        public_claim["claim_token_returned_once"] = False
        policy = public_claim.get("execution_policy")
        if isinstance(policy, dict):
            policy = dict(policy)
        else:
            policy = {}
        policy["raw_claim_token_returned_once"] = False
        policy["raw_claim_token_returned"] = False
        public_claim["execution_policy"] = policy
    return public_claim if isinstance(public_claim, dict) else {}


def _frontier_ready_queue_lag_notification_delivery_worker_policy(
    *,
    notification_delivery: bool,
) -> dict[str, object]:
    return {
        "queue": "frontier_ready_queue_lag_notifications",
        "claim_next": True,
        "delivery_result_record": True,
        "notification_delivery": notification_delivery,
        "explicit_send_required": True,
        "dry_run_default": True,
        "https_required_by_default": True,
        "low_cardinality_payload_only": True,
        "payload_bytes_read": False,
        "webhook_url_required_at_delivery_time": True,
        "webhook_url_returned": False,
        "webhook_url_hash_only_returned": True,
        "raw_claim_token_returned": False,
        "raw_worker_identity_returned": False,
        "auto_remediation": False,
    }


def _frontier_ready_queue_lag_notification_delivery_worker_limitations() -> list[str]:
    return [
        "frontier_ready_queue_lag_notification_delivery_worker_tick",
        "bounded_single_notification_delivery",
        "low_cardinality_notification_payload",
        "webhook_url_required_at_delivery_time",
        "webhook_url_hash_only_returned",
        "raw_webhook_urls_not_returned",
        "claim_token_not_returned",
        "not_secret_manager",
        "not_alertmanager_delivery",
        "not_on_call_rotation_system",
        "not_auto_remediation",
        "not_distributed_notification_worker_fleet",
        "not_exactly_once_worker_runtime",
    ]


def _frontier_worker_lease_liveness_notification_public_claim(claim: dict[str, object]) -> dict[str, object]:
    public_claim = _sanitize_public_payload(claim)
    if isinstance(public_claim, dict):
        public_claim.pop("claim_token", None)
        public_claim["claim_token_returned_once"] = False
        policy = public_claim.get("execution_policy")
        if isinstance(policy, dict):
            policy = dict(policy)
        else:
            policy = {}
        policy["raw_claim_token_returned_once"] = False
        policy["raw_claim_token_returned"] = False
        public_claim["execution_policy"] = policy
    return public_claim if isinstance(public_claim, dict) else {}


def _frontier_worker_lease_liveness_notification_delivery_worker_policy(
    *,
    notification_delivery: bool,
) -> dict[str, object]:
    return {
        "queue": "frontier_worker_lease_liveness_notifications",
        "claim_next": True,
        "delivery_result_record": True,
        "notification_delivery": notification_delivery,
        "explicit_send_required": True,
        "dry_run_default": True,
        "https_required_by_default": True,
        "low_cardinality_payload_only": True,
        "payload_bytes_read": False,
        "webhook_url_required_at_delivery_time": True,
        "webhook_url_returned": False,
        "webhook_url_hash_only_returned": True,
        "raw_claim_token_returned": False,
        "raw_worker_identity_returned": False,
        "auto_remediation": False,
    }


def _frontier_worker_lease_liveness_notification_delivery_worker_limitations() -> list[str]:
    return [
        "frontier_worker_lease_liveness_notification_delivery_worker_tick",
        "bounded_single_notification_delivery",
        "low_cardinality_notification_payload",
        "webhook_url_required_at_delivery_time",
        "webhook_url_hash_only_returned",
        "raw_webhook_urls_not_returned",
        "raw_worker_identity_not_returned",
        "claim_token_not_returned",
        "not_secret_manager",
        "not_alertmanager_delivery",
        "not_on_call_rotation_system",
        "not_auto_remediation",
        "not_distributed_notification_worker_fleet",
        "not_exactly_once_worker_runtime",
    ]


def _sanitize_public_payload(value: object) -> object:
    if isinstance(value, dict):
        return {
            str(key): _sanitize_public_payload(item)
            for key, item in value.items()
            if not _is_sensitive_payload_key(str(key))
        }
    if isinstance(value, list):
        return [_sanitize_public_payload(item) for item in value]
    if isinstance(value, str):
        return _redact_secret_values(value)
    return value


def _is_sensitive_payload_key(key: str) -> bool:
    key_lower = key.lower()
    if key_lower in {"api_key_configured", "api_key_source"}:
        return False
    return key_lower in {
        "api_key",
        "secret",
        "token",
        "password",
        "worker_id",
        "worker_identity",
        "claimed_by",
    } or key_lower.endswith("_token")


def _redact_secret_values(text: str) -> str:
    return _SECRET_VALUE_PATTERN.sub("[REDACTED]", text)


def _provider_status_for_smoke(provider: object) -> dict[str, object]:
    config_resolver = getattr(provider, "_config_resolver", None)
    if not callable(config_resolver):
        return build_ai_provider_status()
    return build_ai_provider_status(config_resolver=config_resolver)


def _public_settings_payload(settings: object) -> dict[str, object]:
    payload = settings.model_dump()
    return {
        key: "[REDACTED]" if key in _SENSITIVE_CONFIG_FIELDS and value is not None else value
        for key, value in payload.items()
    }


def _serialize_frontier_lease(row: object) -> dict[str, object]:
    expires_at = getattr(row, "expires_at", None)
    finished_at = getattr(row, "finished_at", None)
    created_at = getattr(row, "created_at", None)
    return {
        "id": getattr(row, "id", None),
        "url_id": getattr(row, "url_id", None),
        "url": getattr(row, "url", None),
        "lease_token": getattr(row, "lease_token", None),
        "status": getattr(row, "status", None),
        "expires_at": expires_at.isoformat() if expires_at else None,
        "finished_at": finished_at.isoformat() if finished_at else None,
        "result": getattr(row, "result_json", None),
        "created_at": created_at.isoformat() if created_at else None,
    }


def _serialize_frontier_worker_lease(row: object) -> dict[str, object]:
    acquired_at = getattr(row, "acquired_at", None)
    renewed_at = getattr(row, "renewed_at", None)
    expires_at = getattr(row, "expires_at", None)
    created_at = getattr(row, "created_at", None)
    updated_at = getattr(row, "updated_at", None)
    return {
        "id": getattr(row, "id", None),
        "worker_id": getattr(row, "worker_id", None),
        "shard_id": getattr(row, "shard_id", None),
        "host_partition_id": getattr(row, "host_partition_id", None),
        "lease_generation": getattr(row, "lease_generation", None),
        "status": getattr(row, "status", None),
        "acquired_at": acquired_at.isoformat() if acquired_at else None,
        "renewed_at": renewed_at.isoformat() if renewed_at else None,
        "expires_at": expires_at.isoformat() if expires_at else None,
        "lease_duration_seconds": getattr(row, "lease_duration_seconds", None),
        "heartbeat_interval_seconds": getattr(row, "heartbeat_interval_seconds", None),
        "transition_count": getattr(row, "transition_count", None),
        "worker_set_hash": getattr(row, "worker_set_hash", None),
        "lease": getattr(row, "lease_json", None),
        "created_at": created_at.isoformat() if created_at else None,
        "updated_at": updated_at.isoformat() if updated_at else None,
    }


def _close_session(session: object | None) -> None:
    if session is None:
        return
    close = getattr(session, "close", None)
    if callable(close):
        close()


def _commit_session(session: object | None) -> None:
    if session is None:
        return
    commit = getattr(session, "commit", None)
    if callable(commit):
        commit()


def _rollback_session(session: object | None) -> None:
    if session is None:
        return
    rollback = getattr(session, "rollback", None)
    if callable(rollback):
        rollback()


if __name__ == "__main__":
    main()
