"""Explicit execution-source snapshots and evaluator-owned conformance checks."""

from __future__ import annotations

from dataclasses import dataclass, fields
import inspect
import json
import os
from pathlib import Path
import stat

from .dataset import LearningFrontierInputError

SOURCE_SNAPSHOT_PROFILE = "aichiver-learning-frontier-source-snapshot-v1"
MAX_CODE_FILES = 2_048
MAX_CODE_FILE_BYTES = 1024 * 1024
MAX_CODE_BYTES = 16 * 1024 * 1024
_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_SOURCE_ROOTS = (
    Path("benchmarks/g2"),
    Path("src/aichiver"),
    Path("src/site_package_sdk"),
    Path("migrations"),
)
_SOURCE_FILES = (Path("scripts/benchmark_g2_learning_frontier.py"),)
_FORBIDDEN_SURFACE_TOKENS = ("propensity", "admission_audit", "url_admission_audit")


@dataclass(frozen=True, slots=True)
class ConformanceCase:
    name: str
    case_id: str
    surface: dict[str, object]
    passed: bool


def rollout_source_snapshot() -> dict[str, object]:
    """Capture the actual working-tree bytes and observable public contracts.

    A Git HEAD alone cannot describe a dirty execution tree. This finite snapshot
    is stored once by the freeze authority and compared directly before runs.
    It contains source, never dataset records or sealed gold.
    """
    sources = _source_entries()
    return {
        "profile": SOURCE_SNAPSHOT_PROFILE,
        "files": list(sources),
        "public_api": _public_api_surface(),
        "persistence": {
            **_persistence_dossier_surface(),
            "migration_inventory": [
                item["path"]
                for item in sources
                if item["path"].startswith("migrations/versions/")
            ],
        },
    }


def verify_rollout_source(expected: dict[str, object]) -> None:
    if type(expected) is not dict or _json_bytes(expected) != _json_bytes(
        rollout_source_snapshot()
    ):
        _error(
            "rollout_source_mismatch",
            "current source/API/schema differs from the frozen execution snapshot",
        )


def no_online_propensity_cases(
    *, expected_source_snapshot: dict[str, object]
) -> tuple[ConformanceCase, ConformanceCase]:
    verify_rollout_source(expected_source_snapshot)
    cases = []
    for name, key in (
        ("public-admission-api", "public_api"),
        ("persistence-and-dossier-schema", "persistence"),
    ):
        surface = expected_source_snapshot[key]
        if type(surface) is not dict:
            _error("rollout_source_invalid", "conformance surface must be an object")
        text = json.dumps(surface, ensure_ascii=True, sort_keys=True).casefold()
        cases.append(
            ConformanceCase(
                name,
                name,
                surface,
                not any(token in text for token in _FORBIDDEN_SURFACE_TOKENS),
            )
        )
    return tuple(cases)


def _public_api_surface() -> dict[str, object]:
    import aichiver.admission as admission
    from aichiver.packages.context.urls import DirectUrls
    from aichiver.packages.rpc import ENDPOINTS
    from site_package_sdk import urls
    from site_package_sdk.state import (
        DiscoverySubmissionResult,
        UrlCandidate,
        UrlScoreState,
        UrlSubmissionResult,
    )

    # The public URL API is the SDK ``urls`` module; its signatures live on the
    # host implementations registered for those names.
    methods = []
    for name in sorted(urls.__all__):
        member = getattr(DirectUrls, name, None) or ENDPOINTS[f"urls.{name}"]
        parameters = inspect.signature(member).parameters.values()
        methods.append(
            [
                name,
                [[parameter.name, parameter.kind.name] for parameter in parameters],
            ]
        )
    return {
        "admission_exports": list(admission.__all__),
        "admission_assessment_fields": [
            field.name for field in fields(admission.AdmissionAssessment)
        ],
        "sdk_dto_fields": {
            item.__name__: [field.name for field in fields(item)]
            for item in (
                DiscoverySubmissionResult,
                UrlCandidate,
                UrlScoreState,
                UrlSubmissionResult,
            )
        },
        "urls_protocol": methods,
        **_mounted_api_surface(),
    }


def _mounted_api_surface() -> dict[str, object]:
    from aichiver.api.app import create_app
    from aichiver.api.inventory import route_inventory
    from aichiver.config import Settings

    app = create_app(
        settings=Settings(
            app_name="Aichiver",
            _env_file=None,
        )
    )
    return {
        "route_inventory": route_inventory(app),
        "openapi_schema": _without_operation_ids(app.openapi()),
    }


def _without_operation_ids(value: object) -> object:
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
    from sqlalchemy.dialects.postgresql import dialect
    from sqlalchemy.schema import CreateIndex, CreateTable
    from .rollout import (
        AssertionObservation,
        MetricObservation,
        RolloutBindings,
        RolloutEvaluation,
    )

    database_dialect = dialect()
    return {
        "database_tables": {
            name: list(table.columns.keys())
            for name, table in sorted(Base.metadata.tables.items())
        },
        "database_schema": {
            name: {
                "table": str(CreateTable(table).compile(dialect=database_dialect)),
                "indexes": sorted(
                    str(CreateIndex(index).compile(dialect=database_dialect))
                    for index in table.indexes
                ),
            }
            for name, table in sorted(Base.metadata.tables.items())
        },
        "dossier_fields": {
            item.__name__: [field.name for field in fields(item)]
            for item in (
                RolloutBindings,
                MetricObservation,
                AssertionObservation,
                RolloutEvaluation,
            )
        },
    }


def _source_entries() -> tuple[dict[str, str], ...]:
    paths = set(_SOURCE_FILES)
    for relative in _SOURCE_ROOTS:
        root = _PROJECT_ROOT / relative
        if root.is_symlink() or not root.is_dir():
            _error("rollout_source_invalid", f"invalid source root: {relative}")
        paths.update(path.relative_to(_PROJECT_ROOT) for path in root.rglob("*.py"))
    if not paths or len(paths) > MAX_CODE_FILES:
        _error("rollout_source_invalid", "source file count exceeds its bound")
    entries = []
    total = 0
    for relative in sorted(paths):
        raw = _read_source(relative)
        total += len(raw)
        if total > MAX_CODE_BYTES:
            _error("rollout_source_invalid", "source snapshot exceeds its byte bound")
        try:
            content = raw.decode("utf-8")
        except UnicodeDecodeError:
            _error("rollout_source_invalid", "Python source must be UTF-8")
        entries.append({"path": relative.as_posix(), "content": content})
    return tuple(entries)


def _read_source(relative: Path) -> bytes:
    if relative.is_absolute() or ".." in relative.parts:
        _error("rollout_source_invalid", "source path must be repository-relative")
    target = _PROJECT_ROOT / relative
    try:
        if any(
            parent.is_symlink()
            for parent in (target, *target.parents)
            if parent != _PROJECT_ROOT.parent
        ):
            _error("rollout_source_invalid", "source path must not be a symlink")
        descriptor = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_CODE_FILE_BYTES:
                _error(
                    "rollout_source_invalid", "source must be a bounded regular file"
                )
            raw = stream.read(MAX_CODE_FILE_BYTES + 1)
            after = os.fstat(stream.fileno())
    except OSError as exc:
        _error(
            "rollout_source_invalid", f"cannot read execution source {relative}: {exc}"
        )
    if len(raw) != before.st_size or (
        before.st_size,
        before.st_mtime_ns,
        before.st_ctime_ns,
    ) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        _error("rollout_source_invalid", "source changed during snapshot capture")
    return raw


def _error(code: str, message: str) -> None:
    raise LearningFrontierInputError(code, message)


def _json_bytes(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("ascii")


__all__ = [
    "ConformanceCase",
    "rollout_source_snapshot",
    "verify_rollout_source",
    "no_online_propensity_cases",
]
