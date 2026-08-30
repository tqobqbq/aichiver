from __future__ import annotations

import builtins
from types import SimpleNamespace

from unittest.mock import patch

from sqlalchemy.orm import Session

from aichiver.application.platform.readiness import (
    _build_db_schema_status,
    _safe_artifact_bootstrap,
    build_deep_readiness_snapshot,
    build_readiness_snapshot,
)

from aichiver.artifact_locator import pack_artifact_id

from aichiver.settings import Settings


class _ScalarRows:
    def __init__(self, rows: list[str]) -> None:
        self.rows = rows

    def scalars(self) -> list[str]:
        return self.rows


class _RevisionConnection:
    def __init__(self, rows: list[str]) -> None:
        self.rows = rows
        self.statements: list[str] = []

    def execute(self, statement: object) -> _ScalarRows:
        self.statements.append(str(statement))
        return _ScalarRows(self.rows)


class _Query:
    def __init__(
        self,
        *,
        rows: list[object] | None = None,
        count_value: int = 0,
        one_row: tuple[object, ...] | None = None,
    ) -> None:
        self.rows = rows or []
        self.count_value = count_value
        self.one_row = one_row

    def filter(self, *_args: object) -> "_Query":
        return self

    def all(self) -> list[object]:
        return self.rows

    def select_from(self, *_args: object) -> "_Query":
        return self

    def outerjoin(self, *_args: object) -> "_Query":
        return self

    def group_by(self, *_args: object) -> "_Query":
        return self

    def one(self) -> tuple[object, ...]:
        assert self.one_row is not None
        return self.one_row

    def count(self) -> int:
        return self.count_value


class _Db:
    def __init__(self, *, frontier_state_count: int = 5) -> None:
        self.package_query_count = 0
        self.frontier_state_count = frontier_state_count

    def query(self, *models: object) -> _Query:
        rendered = " ".join(str(model) for model in models)
        if "count(get_urls.id)" in rendered:
            return _Query(one_row=(5, self.frontier_state_count))
        if "suppression_reason" in rendered:
            return _Query(rows=[("search-results", 1)])
        if "count(site_ai_packages.id)" in rendered:
            return _Query(one_row=(2, 1, 0))
        model = models[0]
        name = getattr(model, "__name__", "")
        if name == "GetCapture":
            return _Query(count_value=2)
        if name == "PostCapture":
            return _Query(count_value=1)
        if name == "ApexDomain":
            return _Query(count_value=1)
        if name == "LlmJob":
            return _Query(count_value=3)
        return _Query()

    def get(
        self,
        model: object,
        identifier: int,
        *,
        populate_existing: bool = False,
    ) -> object | None:
        assert getattr(model, "__name__", "") == "SiteAiPackage"
        assert identifier == 0
        assert populate_existing is True
        return SimpleNamespace(id=0, is_active=True)


def _snapshot(
    db: _Db | Session,
    *,
    artifact_bootstrap_status: str = "ready",
    deep: bool = False,
) -> dict[str, object]:
    settings = Settings(
        secret_key="x" * 40,
        local_readiness_mode=True,
        flaresolverr_endpoint="http://fs.local:8191",
    )

    with (
        patch(
            "aichiver.application.platform.readiness._build_db_schema_status",
            return_value=None,
        ),
        patch(
            "aichiver.application.platform.readiness.build_artifact_storage_health",
            return_value={
                "profile": "aichiver-artifact-storage-health-v1",
                "status": "healthy",
            },
        ) as storage_audit,
        patch(
            "aichiver.application.platform.readiness._safe_artifact_bootstrap",
            return_value={
                "profile": "aichiver-empty-artifact-bootstrap-v1",
                "status": artifact_bootstrap_status,
                "artifact_file_id": 0,
                "artifact_id": "0",
                "written_bytes": 1,
            },
        ),
    ):
        builder = build_deep_readiness_snapshot if deep else build_readiness_snapshot
        result = builder(db, settings=settings)
    if deep:
        storage_audit.assert_called_once_with(db)
    else:
        storage_audit.assert_not_called()
    return result


def test_empty_artifact_readiness_uses_lossless_artifact_wire_id() -> None:
    artifact_id = pack_artifact_id(8_192, 1)
    settings = SimpleNamespace(
        local_artifact_root="/unused",
        local_artifact_packfile_max_bytes=1,
    )
    with (
        patch(
            "aichiver.application.platform.readiness.LocalArtifactStorage",
            return_value=object(),
        ),
        patch(
            "aichiver.application.platform.readiness.require_empty_artifact",
            return_value=(
                SimpleNamespace(id=0, written_bytes=1),
                SimpleNamespace(id=artifact_id),
            ),
        ),
    ):
        payload = _safe_artifact_bootstrap(object(), settings)  # type: ignore[arg-type]

    assert payload["artifact_id"] == str(artifact_id)


def test_light_schema_readiness_reads_only_the_alembic_revision() -> None:
    connection = _RevisionConnection(["0001_fresh_schema"])
    db = SimpleNamespace(connection=lambda: connection)

    with patch(
        "aichiver.application.platform.readiness.build_schema_status",
        side_effect=AssertionError("light readiness ran a deep schema audit"),
    ):
        result = _build_db_schema_status(db)  # type: ignore[arg-type]

    assert result is not None
    assert result["status"] == "ready"
    assert result["audit_level"] == "light"
    assert result["fingerprint"]
    assert connection.statements == [
        "SELECT version_num FROM alembic_version ORDER BY version_num"
    ]


def test_deep_schema_readiness_delegates_to_the_full_audit() -> None:
    connection = object()
    db = SimpleNamespace(connection=lambda: connection)
    expected = {"status": "ready", "audit_level": "deep"}

    with patch(
        "aichiver.application.platform.readiness.build_schema_status",
        return_value=expected,
    ) as audit:
        result = _build_db_schema_status(db, deep=True)  # type: ignore[arg-type]

    audit.assert_called_once_with(connection)
    assert result is expected


def test_readiness_snapshot_reports_fresh_routing_and_frontier_state() -> None:
    result = _snapshot(_Db())

    assert result["scheduler"] == {
        "frontier_item_count": 5,
        "frontier_state_count": 5,
        "missing_state_count": 0,
        "eligible_count": 4,
        "suppression_counts": {"search-results": 1},
        "available": True,
    }
    assert result["governance"] == {
        "active_package_count": 2,
        "updating_package_count": 1,
        "active_package_missing_commit_count": 0,
        "waiting_apex_count": 1,
        "unfinished_job_count": 3,
        "default_package_active": True,
    }
    assert result["artifact_bootstrap"]["status"] == "ready"
    assert result["audit_level"] == "light"
    assert "storage" not in result
    assert "proxy_pool" not in result
    assert result["runtime_configuration"] == {
        "artifact_storage_backend": "LocalArtifactStorage",
    }
    assert result["execution_readiness"]["profile"] == (
        "aichiver-execution-readiness-v2"
    )
    assert result["execution_readiness"]["plane"] == "execution"
    assert result["execution_readiness"]["status"] == "ready"
    assert "search" not in result
    assert "credential_encryption" not in result
    assert "solver_adapters" not in result
    assert "operator_surfaces" not in result


def test_explicit_deep_readiness_adds_schema_and_storage_audits() -> None:
    result = _snapshot(_Db(), deep=True)

    assert result["audit_level"] == "deep"
    assert result["storage"]["status"] == "healthy"
    assert (
        result["execution_readiness"]["checks"]["artifact_storage_integrity_ready"]
        is True
    )


def test_readiness_never_probes_or_reports_authoring_dependencies(
    monkeypatch,
) -> None:
    real_import = builtins.__import__

    def forbid_authoring_import(
        name: str,
        globals: object = None,
        locals: object = None,
        fromlist: object = (),
        level: int = 0,
    ) -> object:
        if name.startswith("aichiver.site_ai.authoring"):
            raise AssertionError("readiness imported an authoring dependency")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", forbid_authoring_import)
    result = _snapshot(_Db())

    assert result["execution_readiness"]["status"] == "ready"
    assert "ai_provider" not in result
    assert "sandbox_provider" not in result
    assert "ai_provider_configured" not in result["execution_readiness"]["checks"]
    assert "sandbox_provider_supported" not in result["execution_readiness"]["checks"]


def test_readiness_fails_closed_when_a_get_url_state_is_missing() -> None:
    result = _snapshot(_Db(frontier_state_count=4))

    assert result["scheduler"]["available"] is False
    assert result["scheduler"]["missing_state_count"] == 1
    assert result["execution_readiness"]["status"] == "not_ready"
    assert (
        result["execution_readiness"]["checks"]["scheduler_frontier_available"] is False
    )


def test_readiness_fails_closed_when_empty_artifact_bootstrap_is_missing() -> None:
    result = _snapshot(_Db(), artifact_bootstrap_status="error")

    assert result["execution_readiness"]["status"] == "not_ready"
    assert result["execution_readiness"]["checks"]["artifact_bootstrap_ready"] is False
    assert (
        "empty Artifact bootstrap is incomplete"
        in result["execution_readiness"]["reasons"]
    )
