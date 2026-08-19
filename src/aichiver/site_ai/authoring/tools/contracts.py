"""Lightweight declarative contract for host-side authoring tool access.

This module must remain safe to import before a benchmark or service binds its
environment.  In particular, it must not import the database session module or
construct process-wide settings.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from aichiver.site_ai.authoring.tools.catalog import (
    BUILD_DIRECT_TOOL_NAMES,
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    VALIDATION_REVISION_DIRECT_TOOL_NAMES,
)
from aichiver.site_ai.authoring.tools.live_fetch_contract import (
    LIVE_FETCH_REQUEST_HEADER_MAX_ITEMS,
    validate_live_fetch_request_headers,
)


FRESH_AUTHORING_CAPABILITY_PROFILE = "fresh_authoring"
VALIDATION_REVISION_CAPABILITY_PROFILE = "validation_revision"

# One broker capability may publish at most this many value-free audit events.
# Consumers use the same transport bound, so producers must stop before a
# 257th event rather than sealing a ledger that no projector can accept.
AUTHORING_TOOL_AUDIT_MAX_EVENTS = 256
DEFAULT_AUTHORING_TOOL_CALL_LIMIT = 160

# Real-generation experiments can make wall time the only model-generation
# budget.  Keep this switch in the lightweight contract module so the Codex
# transport, supervisor, broker, and prompt assembly all resolve the same
# host-owned policy without introducing database or runtime imports.
SITE_AI_GENERATION_BUDGET_PROFILE_ENV = (
    "AICHIVER_SITE_AI_GENERATION_BUDGET_PROFILE"
)
SITE_AI_GENERATION_BUDGET_PROFILE_BOUNDED = "bounded"
SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY = "time_only"
SITE_AI_GENERATION_BUDGET_PROFILES = frozenset(
    {
        SITE_AI_GENERATION_BUDGET_PROFILE_BOUNDED,
        SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY,
    }
)


def site_ai_generation_budget_profile(
    environment: Mapping[str, str] | None = None,
) -> str:
    source = os.environ if environment is None else environment
    value = str(source.get(SITE_AI_GENERATION_BUDGET_PROFILE_ENV, "")).strip()
    if not value:
        return SITE_AI_GENERATION_BUDGET_PROFILE_BOUNDED
    if value not in SITE_AI_GENERATION_BUDGET_PROFILES:
        raise ValueError("unsupported site-AI generation budget profile")
    return value


def site_ai_generation_time_only_enabled(
    environment: Mapping[str, str] | None = None,
) -> bool:
    return (
        site_ai_generation_budget_profile(environment)
        == SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY
    )

FRESH_AUTHORING_TOOL_NAMES = frozenset(
    {
        BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
        *BUILD_DIRECT_TOOL_NAMES,
        "list_tools",
        "describe_tool",
        "call_tool",
    }
)
VALIDATION_REVISION_TOOL_NAMES = frozenset(
    VALIDATION_REVISION_DIRECT_TOOL_NAMES
)

# These direct-tool groups are the shared source of truth for both broker stage
# admission and the sealed audit projector's reason/tool correlation checks.
AUTHORING_DRAFT_DIRECT_TOOL_NAMES = frozenset(
    {
        "list_draft_files",
        "read_draft_files",
        "patch_draft_files",
        "write_draft_files",
        "delete_draft_files",
        "validate_candidate",
        "induce_page_codec",
        "validate_page_codec",
    }
)
AUTHORING_POST_DISCOVERY_DIRECT_TOOL_NAMES = frozenset(
    {
        *AUTHORING_DRAFT_DIRECT_TOOL_NAMES,
        "read_generation_guide",
        "read_reference_file",
        "search_reference_files",
    }
)
AUTHORING_MUTATION_DIRECT_TOOL_NAMES = frozenset(
    {
        "patch_draft_files",
        "write_draft_files",
        "delete_draft_files",
        "induce_page_codec",
    }
)
AUTHORING_FINISH_DIRECT_TOOL_NAMES = frozenset(
    {
        "list_draft_files",
        "read_draft_files",
        "patch_draft_files",
        "write_draft_files",
        "delete_draft_files",
        "validate_candidate",
    }
)

AUTHORING_TOOL_AUDIT_PROFILE = "aichiver-authoring-tool-audit-v4"
AUTHORING_TOOL_USAGE_PROFILE = "aichiver-authoring-tool-usage-v1"
AUTHORING_TOOL_AUDIT_TIME_ONLY_PROFILE = (
    "aichiver-authoring-tool-audit-time-only-v2"
)
AUTHORING_TOOL_USAGE_TIME_ONLY_PROFILE = (
    "aichiver-authoring-tool-usage-time-only-v1"
)
AUTHORING_CLOSURE_AUDIT_PROFILE = "aichiver-authoring-closure-audit-v2"
AUTHORING_TOOL_AUDIT_OPERATION_CODES = frozenset(
    {
        "generic",
        "live_url_request",
        "live_response_handle",
        "live_invalid",
    }
)
AUTHORING_LIVE_FETCH_AUDIT_REASON_CODES = frozenset(
    {
        "live_fetch_body_arguments_invalid",
        "live_fetch_request_invalid",
        "live_fetch_response_handle_unknown",
        "live_fetch_url_invalid",
        "live_fetch_dns_failed",
        "live_fetch_target_blocked",
        "live_fetch_route_invalid",
        "live_fetch_route_unavailable",
        "live_fetch_rate_limited",
        "live_fetch_rate_limit_unavailable",
        "live_fetch_unavailable",
        "live_fetch_visibility_blocked",
        "live_fetch_visibility_unavailable",
        "live_fetch_http_non2xx",
        "live_fetch_transport_failed",
        "live_fetch_internal_error",
        "live_fetch_other_error",
    }
)
_LIVE_FETCH_URL_ONLY_AUDIT_REASONS = frozenset(
    {
        "live_fetch_url_invalid",
        "live_fetch_dns_failed",
        "live_fetch_target_blocked",
        "live_fetch_route_invalid",
        "live_fetch_route_unavailable",
        "live_fetch_rate_limited",
        "live_fetch_rate_limit_unavailable",
        "live_fetch_transport_failed",
    }
)
_AUTHORING_UNIVERSAL_FAILURE_REASONS = frozenset(
    {
        "authoring_tool_budget_exhausted",
        "authoring_stage_terminal_required",
        "jsonrpc_error",
        "broker_dispatch_error",
        "tool_error",
    }
)
AUTHORING_STAGE_AUDIT_TRANSITIONS = frozenset(
    {
        "repairable_static_validation_failed",
        "validation_failed_terminal",
        "repair_mutation_succeeded",
        "repair_mutation_failed",
        "repair_mutation_no_delta",
        "repair_revalidation_succeeded",
        "repair_revalidation_failed",
    }
)
AUTHORING_CLOSURE_AUDIT_TRANSITIONS = frozenset(
    {
        "first_validation_succeeded",
        *AUTHORING_STAGE_AUDIT_TRANSITIONS,
    }
)
AUTHORING_TOOL_AUDIT_REASON_CODES = frozenset(
    {
        "ok",
        "invalid_tool_arguments",
        "digest_mismatch",
        "replacement_cardinality_mismatch",
        "authoring_tool_budget_exhausted",
        "authoring_stage_draft_required",
        "authoring_stage_progress_required",
        "authoring_stage_broad_discovery_closed",
        "authoring_stage_finish_required",
        "authoring_stage_validation_required",
        "authoring_stage_repair_required",
        "authoring_stage_revalidation_required",
        "authoring_stage_terminal_required",
        "tool_not_allowed",
        "jsonrpc_error",
        "broker_dispatch_error",
        "tool_error",
        *AUTHORING_LIVE_FETCH_AUDIT_REASON_CODES,
    }
)
AUTHORING_TOOL_AUDIT_TOOL_NAMES = frozenset(
    {
        "unknown",
        *FRESH_AUTHORING_TOOL_NAMES,
        *VALIDATION_REVISION_TOOL_NAMES,
    }
)


def valid_authoring_tool_audit_operation(tool_name: object, operation: object) -> bool:
    if (
        type(tool_name) is not str
        or tool_name not in AUTHORING_TOOL_AUDIT_TOOL_NAMES
        or type(operation) is not str
        or operation not in AUTHORING_TOOL_AUDIT_OPERATION_CODES
    ):
        return False
    return (tool_name == "fetch_live_url") is (operation != "generic")


def valid_authoring_tool_audit_request_header_names(
    tool_name: object,
    operation: object,
    value: object,
) -> bool:
    """Accept only a canonical, value-free live URL request-header name list.

    The live-fetch input validator remains the source of truth for both the
    item bound and which HTTP field names are safe.  Supplying a fixed benign
    placeholder value lets this audit-only contract validate names without
    retaining, serializing, or inspecting any caller-provided header value.
    """

    if (
        tool_name != "fetch_live_url"
        or operation != "live_url_request"
        or type(value) is not list
        or not value
        or len(value) > LIVE_FETCH_REQUEST_HEADER_MAX_ITEMS
        or any(type(name) is not str or name != name.casefold() for name in value)
        or value != sorted(value)
        or len(set(value)) != len(value)
    ):
        return False
    validated, error = validate_live_fetch_request_headers(
        {name: "audit" for name in value}
    )
    return error is None and list(validated) == value


def valid_authoring_tool_audit_outcome(
    tool_name: object,
    operation: object,
    failed: object,
    reason_code: object,
) -> bool:
    if (
        not valid_authoring_tool_audit_operation(tool_name, operation)
        or type(failed) is not bool
        or type(reason_code) is not str
        or reason_code not in AUTHORING_TOOL_AUDIT_REASON_CODES
        or failed is (reason_code == "ok")
    ):
        return False
    is_live_tool = tool_name == "fetch_live_url"
    is_live_reason = reason_code in AUTHORING_LIVE_FETCH_AUDIT_REASON_CODES
    if is_live_reason and not is_live_tool:
        return False
    if reason_code == "ok":
        return tool_name != "unknown" and (
            not is_live_tool
            or operation in {"live_url_request", "live_response_handle"}
        )
    if reason_code == "invalid_tool_arguments":
        return tool_name != "unknown"
    if reason_code in {
        "digest_mismatch",
        "replacement_cardinality_mismatch",
    }:
        return tool_name == "patch_draft_files"
    if reason_code in {
        "authoring_stage_draft_required",
        "authoring_stage_progress_required",
    }:
        return tool_name not in AUTHORING_DRAFT_DIRECT_TOOL_NAMES
    if reason_code == "authoring_stage_broad_discovery_closed":
        return tool_name not in AUTHORING_POST_DISCOVERY_DIRECT_TOOL_NAMES
    if reason_code == "authoring_stage_finish_required":
        return tool_name not in AUTHORING_FINISH_DIRECT_TOOL_NAMES
    if reason_code in {
        "authoring_stage_validation_required",
        "authoring_stage_revalidation_required",
    }:
        return tool_name != "validate_candidate"
    if reason_code == "authoring_stage_repair_required":
        return tool_name not in AUTHORING_MUTATION_DIRECT_TOOL_NAMES
    if reason_code == "tool_not_allowed":
        return tool_name == "unknown" or tool_name in (
            FRESH_AUTHORING_TOOL_NAMES - VALIDATION_REVISION_TOOL_NAMES
        )
    if reason_code in _AUTHORING_UNIVERSAL_FAILURE_REASONS:
        return True
    if not is_live_tool:
        return False
    if reason_code in _LIVE_FETCH_URL_ONLY_AUDIT_REASONS:
        return operation == "live_url_request"
    if reason_code == "live_fetch_response_handle_unknown":
        return operation == "live_response_handle"
    if reason_code == "live_fetch_http_non2xx":
        # A failed response may be inspected through its cached text handle.
        return operation in {"live_url_request", "live_response_handle"}
    if reason_code == "live_fetch_request_invalid":
        return operation in {"live_url_request", "live_invalid"}
    return is_live_reason


__all__ = [
    "AUTHORING_CLOSURE_AUDIT_PROFILE",
    "AUTHORING_CLOSURE_AUDIT_TRANSITIONS",
    "AUTHORING_DRAFT_DIRECT_TOOL_NAMES",
    "AUTHORING_FINISH_DIRECT_TOOL_NAMES",
    "AUTHORING_LIVE_FETCH_AUDIT_REASON_CODES",
    "AUTHORING_MUTATION_DIRECT_TOOL_NAMES",
    "AUTHORING_POST_DISCOVERY_DIRECT_TOOL_NAMES",
    "AUTHORING_STAGE_AUDIT_TRANSITIONS",
    "AUTHORING_TOOL_AUDIT_MAX_EVENTS",
    "AUTHORING_TOOL_AUDIT_OPERATION_CODES",
    "AUTHORING_TOOL_AUDIT_PROFILE",
    "AUTHORING_TOOL_AUDIT_TIME_ONLY_PROFILE",
    "AUTHORING_TOOL_AUDIT_REASON_CODES",
    "AUTHORING_TOOL_AUDIT_TOOL_NAMES",
    "AUTHORING_TOOL_USAGE_PROFILE",
    "AUTHORING_TOOL_USAGE_TIME_ONLY_PROFILE",
    "DEFAULT_AUTHORING_TOOL_CALL_LIMIT",
    "FRESH_AUTHORING_CAPABILITY_PROFILE",
    "FRESH_AUTHORING_TOOL_NAMES",
    "SITE_AI_GENERATION_BUDGET_PROFILE_BOUNDED",
    "SITE_AI_GENERATION_BUDGET_PROFILE_ENV",
    "SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY",
    "SITE_AI_GENERATION_BUDGET_PROFILES",
    "VALIDATION_REVISION_CAPABILITY_PROFILE",
    "VALIDATION_REVISION_TOOL_NAMES",
    "site_ai_generation_budget_profile",
    "site_ai_generation_time_only_enabled",
    "valid_authoring_tool_audit_operation",
    "valid_authoring_tool_audit_outcome",
    "valid_authoring_tool_audit_request_header_names",
]
