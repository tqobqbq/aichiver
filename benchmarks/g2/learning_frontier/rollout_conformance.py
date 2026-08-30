"""Code-bound, evaluator-owned conformance facts for the sealed rollout."""

from __future__ import annotations

import ast
import hashlib
import inspect
import json
import os
import stat
import warnings
from dataclasses import dataclass, fields
from pathlib import Path

from .dataset import LearningFrontierInputError


CONFORMANCE_PROFILE = "aichiver-learning-frontier-conformance-v1"
MAX_CODE_FILES = 2_048
MAX_CODE_FILE_BYTES = 1 * 1024 * 1024
MAX_CODE_BYTES = 16 * 1024 * 1024

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_SOURCE_ROOTS = (
    Path("benchmarks/g2"),
    Path("src/aichiver"),
    Path("src/aichiver_site_package_sdk"),
    Path("src/site_package_sdk"),
    Path("migrations"),
)
_SOURCE_FILES = (
    Path("scripts/benchmark_g2_learning_frontier.py"),
)
_FORBIDDEN_SURFACE_TOKENS = (
    "propensity",
    "admission_audit",
    "url_admission_audit",
)
_EXPECTED_ROUTE_INVENTORY_SHA256 = (
    "9c1a979b7a7c29a91d6529abc0480b5c52522e3e212860eb00f64583b4865028"
)
_EXPECTED_OPENAPI_SHA256 = (
    "158de637c6dceb911160cd4d32789a279a786b9b31aeb1560461a727adeef8a0"
)


@dataclass(frozen=True, slots=True)
class ConformanceCase:
    name: str
    case_id: str
    surface_sha256: str
    passed: bool


@dataclass(frozen=True, slots=True)
class _CodeSnapshot:
    code_sha256: str
    public_api: dict[str, object]
    persistence_dossier: dict[str, object]


_EXPECTED_PUBLIC_API: dict[str, object] = {
    "admission_exports": (
        "AdmissionAssessment",
        "AdmissionSource",
        "assess_admission_values",
        "sample_admission_probability",
    ),
    "admission_assessment_fields": (
        "source",
        "predicted_total",
        "trust",
        "exploration_bonus",
        "optimistic_value",
        "probability",
    ),
    "sdk_dto_fields": {
        "DiscoverySubmissionResult": ("submissions", "selected_index"),
        "UrlCandidate": (
            "url",
            "score",
            "topic_score",
            "one_hop_score",
            "uncertainty",
        ),
        "UrlScoreState": (
            "url_id",
            "score",
            "topic_score",
            "one_hop_score",
            "uncertainty",
            "score_version",
        ),
        "UrlSubmissionResult": (
            "outcome",
            "canonical_url",
            "url_id",
            "duplicate_of",
        ),
    },
    "urls_protocol": (
        ("get_states", ("self", "url_ids"), ()),
        ("submit", ("self", "candidate"), ()),
        (
            "submit_discovered_html",
            ("self", "links", "source_page_score"),
            ("source_page_score",),
        ),
        ("submit_many", ("self", "candidates"), ()),
        ("suppress", ("self", "url_id", "reason"), ()),
        ("unsuppress", ("self", "url_id"), ()),
        (
            "update_scores",
            (
                "self",
                "url_id",
                "expected_score_version",
                "score",
                "topic_score",
                "one_hop_score",
                "uncertainty",
            ),
            (
                "expected_score_version",
                "score",
                "topic_score",
                "one_hop_score",
                "uncertainty",
            ),
        ),
    ),
    "mounted_route_inventory_sha256": _EXPECTED_ROUTE_INVENTORY_SHA256,
    "openapi_schema_sha256": _EXPECTED_OPENAPI_SHA256,
    "forbidden_route_surface_tokens": (),
}

_EXPECTED_TABLES = (
    "apex_blacklist",
    "apex_domains",
    "apex_rate_limit_windows",
    "artifact_files",
    "artifacts",
    "content_type_codes",
    "crawl_plans",
    "full_domains",
    "get_captures",
    "get_url_states",
    "get_urls",
    "llm_jobs",
    "post_captures",
    "post_urls",
    "site_ai_frontend_release_manifests",
    "site_ai_packages",
    "sweep_state",
    "topic_keyword_matcher_state",
    "topic_page_labels",
    "topic_term_candidates",
)

_EXPECTED_PERSISTENCE_DOSSIER: dict[str, object] = {
    "database_tables": _EXPECTED_TABLES,
    "get_url_state_columns": (
        "last_processing_attempted_at",
        "last_processing_success_at",
        "last_fetch_attempted_at",
        "last_fetch_success_at",
        "url_id",
        "score_version",
        "score",
        "topic_score",
        "one_hop_score",
        "uncertainty",
        "processing_completed_count",
        "processing_consecutive_failures",
        "last_http_status",
        "last_processing_error_kind",
        "last_fetch_error_kind",
        "suppression_reason",
    ),
    "rollout_bindings_fields": (
        "registry_sha256",
        "gold_index_sha256",
        "challenge_id",
        "challenge_sha256",
        "prepare_claim_sha256",
        "claim_sha256",
        "final_receipt_sha256",
        "dataset_manifest_sha256",
        "freeze_receipt_sha256",
        "frozen_test_sha256",
        "f0_report_sha256",
        "experiment_artifact_sha256",
        "experiment_bindings_sha256",
        "throughput_artifact_sha256",
        "throughput_environment_sha256",
        "experiment_code_sha256",
        "train_input_sha256",
        "validation_input_sha256",
        "input_sha256",
        "gold_sha256",
        "rollout_policy_sha256",
        "experiment_config_sha256",
        "code_sha256",
        "feature_schema_sha256",
        "model_sha256",
        "environment_sha256",
        "run_profile_sha256",
        "output_sha256",
        "payload_sha256",
        "runtime_trace_sha256",
    ),
    "metric_observation_fields": (
        "metric",
        "gate",
        "provenance",
        "slice_name",
        "sample_size",
        "status",
        "estimate",
        "confidence_lower",
        "confidence_upper",
        "pass_minimum",
        "pass_maximum",
    ),
    "assertion_observation_fields": (
        "assertion",
        "gate",
        "provenance",
        "sample_size",
        "status",
        "passed",
    ),
    "rollout_evaluation_fields": (
        "bindings",
        "gates",
        "metrics",
        "assertions",
        "_token",
    ),
    "rollout_dossier_keys": (
        "assertions",
        "bindings",
        "gates",
        "metrics",
        "profile",
        "sealed_rollout_passed",
        "status",
    ),
    "rollout_dossier_profile": "aichiver-learning-frontier-rollout-dossier-v2",
    "rollout_exports": (
        "ROLLOUT_DOSSIER_PROFILE",
        "RolloutEvaluation",
        "evaluate_sealed_rollout",
        "load_and_verify_rollout_dossier",
        "write_rollout_dossier_once",
    ),
    "migration_inventory": ("migrations/versions/0001_fresh_schema.py",),
    "migration_contract_sha256": (
        "cc534d9b84ab86fc0cc52ff6f9a5fd76d507507c155365b68f4ea395cb711d27"
    ),
    "orm_table_column_contract_sha256": (
        "99b01b286e27999d720971ef5bcbacab1fb0ff90ec48e35e45c3cb3840d1761b"
    ),
}


def rollout_code_sha256() -> str:
    """Digest the exact repository code and closed conformance surfaces."""

    return _snapshot().code_sha256


def no_online_propensity_cases(
    *,
    expected_code_sha256: str,
) -> tuple[ConformanceCase, ConformanceCase]:
    """Recompute two independent, code-bound no-propensity contracts."""

    snapshot = _verified_snapshot(expected_code_sha256)
    return (
        _case(
            "public-admission-api",
            snapshot.public_api,
            _EXPECTED_PUBLIC_API,
            expected_code_sha256,
        ),
        _case(
            "persistence-and-dossier-schema",
            snapshot.persistence_dossier,
            _EXPECTED_PERSISTENCE_DOSSIER,
            expected_code_sha256,
        ),
    )


def verify_rollout_code(expected_code_sha256: str) -> None:
    """Fail before gold reveal unless current code matches the sealed identity."""

    _verified_snapshot(expected_code_sha256)


def _verified_snapshot(expected_code_sha256: str) -> _CodeSnapshot:
    _require_sha256(expected_code_sha256)
    snapshot = _snapshot()
    if snapshot.code_sha256 != expected_code_sha256:
        _error(
            "rollout_code_mismatch",
            "current source/API/schema differs from the sealed code identity",
        )
    return snapshot


def _snapshot() -> _CodeSnapshot:
    sources = _source_entries()
    public_api = _public_api_surface()
    persistence_dossier = _persistence_dossier_surface()
    payload = {
        "profile": CONFORMANCE_PROFILE,
        "sources": sources,
        "surfaces": {
            "public_api_sha256": _sha256(_canonical_json(public_api)),
            "persistence_dossier_sha256": _sha256(
                _canonical_json(persistence_dossier)
            ),
        },
    }
    return _CodeSnapshot(
        _sha256(_canonical_json(payload)),
        public_api,
        persistence_dossier,
    )


def _public_api_surface() -> dict[str, object]:
    import aichiver.admission as admission
    from aichiver.admission import AdmissionAssessment
    from aichiver_site_package_sdk.context_types import Urls
    from aichiver_site_package_sdk.state import (
        DiscoverySubmissionResult,
        UrlCandidate,
        UrlScoreState,
        UrlSubmissionResult,
    )

    methods = []
    for name, member in inspect.getmembers(Urls, predicate=inspect.isfunction):
        if name.startswith("_"):
            continue
        signature = inspect.signature(member)
        parameters = tuple(signature.parameters.values())
        methods.append(
            (
                name,
                tuple(parameter.name for parameter in parameters),
                tuple(
                    parameter.name
                    for parameter in parameters
                    if parameter.kind is inspect.Parameter.KEYWORD_ONLY
                ),
            )
        )
    return {
        "admission_exports": tuple(admission.__all__),
        "admission_assessment_fields": _field_names(AdmissionAssessment),
        "sdk_dto_fields": {
            item.__name__: _field_names(item)
            for item in (
                DiscoverySubmissionResult,
                UrlCandidate,
                UrlScoreState,
                UrlSubmissionResult,
            )
        },
        "urls_protocol": tuple(methods),
        **_mounted_api_surface(),
    }


def _mounted_api_surface() -> dict[str, object]:
    """Fingerprint the routes and declared wire schemas of the production app."""

    from aichiver.api.app import create_app
    from aichiver.api.inventory import build_route_inventory

    app = create_app(runtime_manager=object())
    route_inventory = build_route_inventory(app)
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message="Duplicate Operation ID .*",
            category=UserWarning,
        )
        openapi_schema = _without_operation_ids(app.openapi())
    wire_surface = _canonical_json(
        {
            "route_inventory": route_inventory,
            "openapi_schema": openapi_schema,
        }
    ).decode("ascii").casefold()
    return {
        "mounted_route_inventory_sha256": _sha256(
            _canonical_json(route_inventory)
        ),
        "openapi_schema_sha256": _sha256(_canonical_json(openapi_schema)),
        "forbidden_route_surface_tokens": tuple(
            token for token in _FORBIDDEN_SURFACE_TOKENS if token in wire_surface
        ),
    }


def _without_operation_ids(value: object) -> object:
    """Remove unstable documentation-only IDs, preserving every wire schema."""

    if isinstance(value, dict):
        return {
            key: _without_operation_ids(item)
            for key, item in value.items()
            if key != "operationId"
        }
    if isinstance(value, list):
        return [_without_operation_ids(item) for item in value]
    return value


def _persistence_dossier_surface() -> dict[str, object]:
    from aichiver.db.models import Base

    rollout_surface = _rollout_source_surface()
    table_columns = tuple(
        (name, tuple(table.columns.keys()))
        for name, table in sorted(Base.metadata.tables.items())
    )
    migrations = _migration_entries()
    return {
        "database_tables": tuple(sorted(Base.metadata.tables)),
        "get_url_state_columns": tuple(
            Base.metadata.tables["get_url_states"].columns.keys()
        ),
        **rollout_surface,
        "migration_inventory": tuple(item["path"] for item in migrations),
        "migration_contract_sha256": _sha256(_canonical_json(migrations)),
        "orm_table_column_contract_sha256": _sha256(
            _canonical_json(table_columns)
        ),
    }


def _rollout_source_surface() -> dict[str, object]:
    """Read DTO/export/dossier shapes without importing the evaluator back-edge."""

    relative = Path("benchmarks/g2/learning_frontier/rollout.py")
    try:
        module = ast.parse(_read_source(relative), filename=relative.as_posix())
    except (SyntaxError, ValueError) as exc:
        _error("rollout_code_invalid", f"cannot parse rollout surface: {exc}")
    wanted = {
        "RolloutBindings": "rollout_bindings_fields",
        "MetricObservation": "metric_observation_fields",
        "AssertionObservation": "assertion_observation_fields",
        "RolloutEvaluation": "rollout_evaluation_fields",
    }
    result: dict[str, object] = {}
    for node in module.body:
        if isinstance(node, ast.ClassDef) and node.name in wanted:
            result[wanted[node.name]] = tuple(
                statement.target.id
                for statement in node.body
                if isinstance(statement, ast.AnnAssign)
                and isinstance(statement.target, ast.Name)
            )
            if node.name == "RolloutEvaluation":
                method = next(
                    (
                        statement
                        for statement in node.body
                        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and statement.name == "as_dict"
                    ),
                    None,
                )
                returned = next(
                    (
                        statement.value
                        for statement in ast.walk(method)
                        if isinstance(statement, ast.Return)
                        and isinstance(statement.value, ast.Dict)
                    ),
                    None,
                ) if method is not None else None
                if returned is None or any(
                    not isinstance(key, ast.Constant) or not isinstance(key.value, str)
                    for key in returned.keys
                ):
                    _error("rollout_code_invalid", "rollout dossier keys are opaque")
                result["rollout_dossier_keys"] = tuple(
                    sorted(key.value for key in returned.keys)
                )
        elif isinstance(node, ast.Assign):
            targets = {
                target.id for target in node.targets if isinstance(target, ast.Name)
            }
            if "ROLLOUT_DOSSIER_PROFILE" in targets:
                try:
                    profile = ast.literal_eval(node.value)
                except (TypeError, ValueError) as exc:
                    _error(
                        "rollout_code_invalid",
                        f"rollout dossier profile is opaque: {exc}",
                    )
                if not isinstance(profile, str):
                    _error(
                        "rollout_code_invalid",
                        "rollout dossier profile is invalid",
                    )
                result["rollout_dossier_profile"] = profile
            if "__all__" in targets:
                try:
                    exports = ast.literal_eval(node.value)
                except (TypeError, ValueError) as exc:
                    _error(
                        "rollout_code_invalid",
                        f"rollout exports are opaque: {exc}",
                    )
                if not isinstance(exports, list) or any(
                    not isinstance(item, str) for item in exports
                ):
                    _error("rollout_code_invalid", "rollout exports are invalid")
                result["rollout_exports"] = tuple(exports)
    expected_keys = {
        "rollout_bindings_fields",
        "metric_observation_fields",
        "assertion_observation_fields",
        "rollout_evaluation_fields",
        "rollout_dossier_keys",
        "rollout_dossier_profile",
        "rollout_exports",
    }
    if set(result) != expected_keys:
        _error("rollout_code_invalid", "rollout surface census is incomplete")
    return result


def _migration_entries() -> tuple[dict[str, str], ...]:
    root = _PROJECT_ROOT / "migrations/versions"
    if root.is_symlink() or not root.is_dir():
        _error("rollout_code_invalid", "migration versions root is invalid")
    paths = tuple(
        sorted(
            (path.relative_to(_PROJECT_ROOT) for path in root.rglob("*.py")),
            key=lambda path: path.as_posix(),
        )
    )
    if not paths or len(paths) > MAX_CODE_FILES:
        _error("rollout_code_invalid", "migration census exceeds its bound")
    return tuple(
        {"path": path.as_posix(), "sha256": _sha256(_read_source(path))}
        for path in paths
    )


def _case(
    name: str,
    actual: dict[str, object],
    expected: dict[str, object],
    code_sha256: str,
) -> ConformanceCase:
    surface = _canonical_json(actual)
    surface_sha256 = _sha256(surface)
    identity = _canonical_json(
        {
            "profile": CONFORMANCE_PROFILE,
            "name": name,
            "code_sha256": code_sha256,
            "surface_sha256": surface_sha256,
        }
    )
    normalized = surface.decode("ascii").casefold()
    return ConformanceCase(
        name=name,
        case_id=_sha256(identity),
        surface_sha256=surface_sha256,
        passed=actual == expected
        and not any(token in normalized for token in _FORBIDDEN_SURFACE_TOKENS),
    )


def _source_entries() -> tuple[dict[str, object], ...]:
    paths: set[Path] = set(_SOURCE_FILES)
    for relative_root in _SOURCE_ROOTS:
        root = _PROJECT_ROOT / relative_root
        if root.is_symlink() or not root.is_dir():
            _error("rollout_code_invalid", f"source root is invalid: {relative_root}")
        paths.update(path.relative_to(_PROJECT_ROOT) for path in root.rglob("*.py"))
    ordered = tuple(sorted(paths, key=lambda path: path.as_posix()))
    if not ordered or len(ordered) > MAX_CODE_FILES:
        _error("rollout_code_invalid", "code file census exceeds its bound")
    total = 0
    result: list[dict[str, object]] = []
    for relative in ordered:
        raw = _read_source(relative)
        total += len(raw)
        if total > MAX_CODE_BYTES:
            _error("rollout_code_invalid", "code bytes exceed their bound")
        result.append(
            {
                "path": relative.as_posix(),
                "bytes": len(raw),
                "sha256": _sha256(raw),
            }
        )
    return tuple(result)


def _read_source(relative: Path) -> bytes:
    target = _PROJECT_ROOT / relative
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(target, flags)
    except OSError as exc:
        raise LearningFrontierInputError(
            "rollout_code_invalid",
            f"cannot open source file {relative}: {exc}",
        ) from exc
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_CODE_FILE_BYTES:
            _error(
                "rollout_code_invalid",
                f"source file is not bounded and regular: {relative}",
            )
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            raw = stream.read(MAX_CODE_FILE_BYTES + 1)
            after = os.fstat(stream.fileno())
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if len(raw) != before.st_size or len(raw) > MAX_CODE_FILE_BYTES:
        _error("rollout_code_invalid", f"source file changed while read: {relative}")
    if (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    ) != (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ):
        _error("rollout_code_invalid", f"source file changed while read: {relative}")
    return raw


def _field_names(value: type[object]) -> tuple[str, ...]:
    return tuple(field.name for field in fields(value))


def _require_sha256(value: object) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        _error("rollout_code_mismatch", "sealed code identity is invalid")


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _error(code: str, message: str) -> None:
    raise LearningFrontierInputError(code, message)


__all__ = ["rollout_code_sha256"]
