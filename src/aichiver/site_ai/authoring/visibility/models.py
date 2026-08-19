"""Fixed schema for value-free model-visibility audit results."""

from __future__ import annotations

MODEL_VISIBILITY_AUDIT_PROFILE = "aichiver-model-visibility-audit-v2"
MODEL_VISIBILITY_CATEGORIES = frozenset(
    {
        "credential_or_connection_string",
        "database_or_environment_connection",
        "host_path",
        "prior_workspace_or_evaluation",
        "proxy_endpoint",
        "scan_unavailable",
    }
)
MODEL_VISIBILITY_DETECTORS = frozenset(
    {
        "authorization_scheme",
        "credential_assignment",
        "database_dsn",
        "environment_connection",
        "exact_forbidden_literal",
        "host_path",
        "prior_workspace_or_evaluation",
        "proxy_endpoint",
        "scan_unavailable",
        "secret_signature",
        "unclassified",
        "url_userinfo",
    }
)
MODEL_VISIBILITY_SOURCE_CLASSES = frozenset(
    {
        "model_authored_source",
        "strict",
        "trusted_source",
        "unclassified",
    }
)

_MODEL_VISIBILITY_STRICT_SOURCE_CLASS = "strict"
_MODEL_VISIBILITY_TRUSTED_SOURCE_CLASS = "trusted_source"
_MODEL_VISIBILITY_MODEL_AUTHORED_SOURCE_CLASS = "model_authored_source"
_MAX_REPORTED_COUNT = 10_000
