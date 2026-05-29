from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import webarchiver.application.readiness as readiness
from webarchiver.api.routes_readiness import get_readiness
from webarchiver.ai.codex_config import CodexAIConfig, CodexAIConfigError
from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import (
    CaptureSearchDocument,
    CrawlerScript,
    DomainRoutePackage,
    FrontierReadyQueue,
    GetCapture,
    PostCapture,
    ScriptTrial,
)
from webarchiver.application.readiness import build_readiness_snapshot
from webarchiver.script_runtime.helpers import TRIAL_SUCCESS_THRESHOLD
from webarchiver.settings import Settings


class QueryStub:
    def __init__(self, rows: list[object]) -> None:
        self._rows = list(rows)

    def filter(self, *_args: object) -> QueryStub:
        return self

    def group_by(self, *_args: object) -> QueryStub:
        return self

    def order_by(self, *_args: object) -> QueryStub:
        return self

    def limit(self, value: int) -> QueryStub:
        self._rows = self._rows[:value]
        return self

    def count(self) -> int:
        return len(self._rows)

    def all(self) -> list[object]:
        return list(self._rows)


class RaisingCountQuery(QueryStub):
    def __init__(self, exc: Exception) -> None:
        super().__init__([])
        self._exc = exc

    def count(self) -> int:
        raise self._exc


def stub_governance_queries(
    db: MagicMock,
    *,
    script_rows: list[object] | None = None,
    route_package_rows: list[object] | None = None,
    trial_rows: list[object] | None = None,
    successful_validated_trial_count_rows: list[object] | None = None,
    stale_ready_queue_rows: list[object] | None = None,
    search_document_count: int = 0,
    get_capture_count: int = 0,
    post_capture_count: int = 0,
) -> None:
    def query_side_effect(*models: object) -> QueryStub:
        if len(models) == 1 and models[0] is CrawlerScript:
            return QueryStub(script_rows or [])
        if len(models) == 1 and models[0] is DomainRoutePackage:
            return QueryStub(route_package_rows or [])
        if len(models) == 1 and models[0] is ScriptTrial:
            return QueryStub(trial_rows or [])
        if len(models) == 1 and models[0] is FrontierReadyQueue:
            return QueryStub(stale_ready_queue_rows or [])
        if len(models) == 1 and models[0] is CaptureSearchDocument:
            return QueryStub([object()] * search_document_count)
        if len(models) == 1 and models[0] is GetCapture:
            return QueryStub([object()] * get_capture_count)
        if len(models) == 1 and models[0] is PostCapture:
            return QueryStub([object()] * post_capture_count)
        if len(models) == 2 and models[0] is ScriptTrial.script_id:
            return QueryStub(successful_validated_trial_count_rows or [])
        raise AssertionError(f"Unexpected models queried: {models}")

    db.query.side_effect = query_side_effect


def test_build_readiness_snapshot_returns_full_ready_payload_contract() -> None:
    db = MagicMock()
    active_cooldown = datetime.now(UTC) + timedelta(minutes=5)
    projected_items = [
        SimpleNamespace(
            status="queued",
            hints=SimpleNamespace(suppression_hint=None),
            apex_domain=SimpleNamespace(id=1, cooldown_until=None),
            eligible_by_domain=True,
            next_eligible_at=None,
        ),
        SimpleNamespace(
            status="blocked",
            hints=SimpleNamespace(suppression_hint=None),
            apex_domain=SimpleNamespace(id=2, cooldown_until=active_cooldown),
            eligible_by_domain=False,
            next_eligible_at=active_cooldown,
        ),
    ]

    stub_governance_queries(db)

    with patch(
        "webarchiver.application.readiness.FrontierRunner.project_frontier",
        return_value=projected_items,
    ) as mock_project_frontier, patch(
        "webarchiver.application.readiness.build_ai_provider_status",
        return_value={
            "status": "configured",
            "model": "gpt-5.5",
            "provider_id": "codex_local",
            "provider_name": "codex-local",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "config_path": "/tmp/config.toml",
            "api_key_configured": True,
        },
    ):
        snapshot = build_readiness_snapshot(
            db,
            settings=Settings(secret_key="production-test-secret"),
        )

    assert snapshot == {
        "ai_provider": {
            "status": "configured",
            "model": "gpt-5.5",
            "provider_id": "codex_local",
            "provider_name": "codex-local",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "config_path": "/tmp/config.toml",
            "api_key_configured": True,
        },
        "scheduler": {
            "frontier_item_count": 2,
            "status_counts": {
                "queued": 1,
                "blocked": 1,
                "retry": 0,
                "revisit": 0,
            },
            "suppression_counts": {
                "failure-backoff": 0,
                "search-results": 0,
                "auth-required": 0,
                "non-html-asset": 0,
                "terminal-http": 0,
            },
            "cooldown_domain_count": 1,
            "stale_claimed_claim_count": 0,
            "projection_available": True,
            "domain_budget_visible": True,
        },
        "governance": {
            "script_count": 0,
            "active_script_count": 0,
            "status_counts": {
                "trial": 0,
                "validated": 0,
                "active": 0,
            },
            "recent_trial_summary": {
                "total": 0,
                "successful": 0,
                "failed": 0,
                "validated": 0,
            },
            "ddl_ready_script_count": 0,
            "route_package_count": 0,
            "active_route_package_count": 0,
            "route_package_status_counts": {
                "draft": 0,
                "validated": 0,
                "trial": 0,
                "active": 0,
                "disabled": 0,
                "rejected": 0,
                "rolled_back": 0,
            },
            "trial_surface_available": True,
            "active_selection_visible": True,
            "route_package_selection_visible": True,
            "gray_zone_count": 0,
        },
        "search": {
            "capture_count": 0,
            "index_document_count": 0,
            "unindexed_capture_count": 0,
            "index_visible": True,
            "ranking_visible": True,
        },
        "readiness_summary": {
            "status": "ready",
            "reasons": [
                "frontier projection is available",
                "domain cooldown state is visible",
                "trial evidence is visible",
                "active scripts are visible through stable governance state",
                "route package selection is visible",
                "search index visibility is available",
                "AI provider configuration is available",
                "production secret key is configured",
                "phase 2 attachment points are documented",
            ],
            "checks": {
                "scheduler_projection_available": True,
                "scheduler_domain_budget_visible": True,
                "governance_trial_surface_available": True,
                "governance_active_selection_visible": True,
                "route_package_selection_visible": True,
                "search_index_visible": True,
                "ai_provider_configured": True,
                "production_secret_configured": True,
                "phase2_attachment_points_documented": True,
            },
        },
    }
    mock_project_frontier.assert_called_once_with(db, limit=500, include_suppressed=True)


def test_build_readiness_snapshot_aggregates_scheduler_projection() -> None:
    db = MagicMock()
    active_cooldown_one = datetime.now(UTC) + timedelta(minutes=5)
    active_cooldown_two = datetime.now(UTC) + timedelta(minutes=10)
    expired_cooldown = datetime.now(UTC) - timedelta(minutes=5)
    projected_items = [
        SimpleNamespace(
            status="queued",
            hints=SimpleNamespace(suppression_hint=None),
            apex_domain=SimpleNamespace(id=1, cooldown_until=None),
            eligible_by_domain=True,
            next_eligible_at=None,
        ),
        SimpleNamespace(
            status="blocked",
            hints=SimpleNamespace(suppression_hint="failure-backoff"),
            apex_domain=SimpleNamespace(id=2, cooldown_until=active_cooldown_one),
            eligible_by_domain=False,
            next_eligible_at=active_cooldown_one,
        ),
        SimpleNamespace(
            status="retry",
            hints=SimpleNamespace(suppression_hint="failure-backoff"),
            apex_domain=SimpleNamespace(id=3, cooldown_until=None),
            eligible_by_domain=True,
            next_eligible_at=None,
        ),
        SimpleNamespace(
            status="revisit",
            hints=SimpleNamespace(suppression_hint="search-results"),
            apex_domain=SimpleNamespace(id=4, cooldown_until=expired_cooldown),
            eligible_by_domain=True,
            next_eligible_at=None,
        ),
        SimpleNamespace(
            status="blocked",
            hints=SimpleNamespace(suppression_hint=None),
            apex_domain=SimpleNamespace(id=5, cooldown_until=active_cooldown_two),
            eligible_by_domain=False,
            next_eligible_at=active_cooldown_two,
        ),
    ]

    stub_governance_queries(db)

    with patch(
        "webarchiver.application.readiness.FrontierRunner.project_frontier",
        return_value=projected_items,
    ) as mock_project_frontier, patch(
        "webarchiver.application.readiness.build_ai_provider_status",
        return_value={
            "status": "configured",
            "model": "gpt-5.5",
            "provider_id": "codex_local",
            "provider_name": "codex-local",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "config_path": "/tmp/config.toml",
            "api_key_configured": True,
        },
    ):
        snapshot = build_readiness_snapshot(
            db,
            settings=Settings(secret_key="production-test-secret"),
        )

    assert snapshot["scheduler"] == {
        "frontier_item_count": 5,
        "status_counts": {
            "queued": 1,
            "blocked": 2,
            "retry": 1,
            "revisit": 1,
        },
        "suppression_counts": {
            "failure-backoff": 2,
            "search-results": 1,
            "auth-required": 0,
            "non-html-asset": 0,
            "terminal-http": 0,
        },
        "cooldown_domain_count": 2,
        "stale_claimed_claim_count": 0,
        "projection_available": True,
        "domain_budget_visible": True,
    }
    assert snapshot["governance"] == {
        "script_count": 0,
        "active_script_count": 0,
        "status_counts": {
            "trial": 0,
            "validated": 0,
            "active": 0,
        },
        "recent_trial_summary": {
            "total": 0,
            "successful": 0,
            "failed": 0,
            "validated": 0,
        },
        "ddl_ready_script_count": 0,
        "route_package_count": 0,
        "active_route_package_count": 0,
        "route_package_status_counts": {
            "draft": 0,
            "validated": 0,
            "trial": 0,
            "active": 0,
            "disabled": 0,
            "rejected": 0,
            "rolled_back": 0,
        },
        "trial_surface_available": True,
        "active_selection_visible": True,
        "route_package_selection_visible": True,
        "gray_zone_count": 0,
    }
    assert snapshot["readiness_summary"] == {
        "status": "ready",
        "reasons": [
            "frontier projection is available",
            "domain cooldown state is visible",
            "trial evidence is visible",
            "active scripts are visible through stable governance state",
            "route package selection is visible",
            "search index visibility is available",
            "AI provider configuration is available",
            "production secret key is configured",
            "phase 2 attachment points are documented",
        ],
        "checks": {
            "scheduler_projection_available": True,
            "scheduler_domain_budget_visible": True,
            "governance_trial_surface_available": True,
            "governance_active_selection_visible": True,
            "route_package_selection_visible": True,
            "search_index_visible": True,
            "ai_provider_configured": True,
            "production_secret_configured": True,
            "phase2_attachment_points_documented": True,
        },
    }
    mock_project_frontier.assert_called_once_with(db, limit=500, include_suppressed=True)


def test_build_readiness_snapshot_counts_unique_active_cooldown_domains() -> None:
    db = MagicMock()
    active_cooldown = datetime.now(UTC) + timedelta(minutes=5)
    expired_cooldown = datetime.now(UTC) - timedelta(minutes=5)
    shared_apex = SimpleNamespace(id=42, cooldown_until=active_cooldown)
    projected_items = [
        SimpleNamespace(
            status="blocked",
            hints=SimpleNamespace(suppression_hint=None),
            apex_domain=shared_apex,
            eligible_by_domain=False,
            next_eligible_at=active_cooldown,
        ),
        SimpleNamespace(
            status="blocked",
            hints=SimpleNamespace(suppression_hint="failure-backoff"),
            apex_domain=shared_apex,
            eligible_by_domain=False,
            next_eligible_at=active_cooldown,
        ),
        SimpleNamespace(
            status="queued",
            hints=SimpleNamespace(suppression_hint=None),
            apex_domain=SimpleNamespace(id=84, cooldown_until=expired_cooldown),
            eligible_by_domain=True,
            next_eligible_at=None,
        ),
    ]

    stub_governance_queries(db)

    with patch(
        "webarchiver.application.readiness.FrontierRunner.project_frontier",
        return_value=projected_items,
    ):
        snapshot = build_readiness_snapshot(
            db,
            settings=Settings(secret_key="production-test-secret"),
        )

    assert snapshot["scheduler"]["cooldown_domain_count"] == 1


def test_build_readiness_snapshot_exposes_stale_claimed_ready_queue_count() -> None:
    db = MagicMock()
    stale_claim_time = datetime(2000, 1, 1, 11, 30, tzinfo=UTC)
    future_claim_time = datetime(2999, 1, 1, 13, 0, tzinfo=UTC)
    stub_governance_queries(
        db,
        stale_ready_queue_rows=[
            SimpleNamespace(row_key_json={"claim": {"claim_expires_at": stale_claim_time.isoformat()}}),
            SimpleNamespace(row_key_json={"claim": {"claim_expires_at": stale_claim_time.replace(tzinfo=None).isoformat()}}),
            SimpleNamespace(row_key_json={"claim": {"claim_expires_at": stale_claim_time.isoformat()}}),
            SimpleNamespace(row_key_json={"claim": {"claim_expires_at": future_claim_time.isoformat()}}),
            SimpleNamespace(row_key_json={"claim": {}}),
        ],
    )

    with patch(
        "webarchiver.application.readiness.FrontierRunner.project_frontier",
        return_value=[],
    ):
        snapshot = build_readiness_snapshot(
            db,
            settings=Settings(secret_key="production-test-secret"),
        )

    assert snapshot["scheduler"]["stale_claimed_claim_count"] == 3


def test_build_readiness_snapshot_requires_non_default_production_secret_without_exposing_secret() -> None:
    db = MagicMock()
    default_secret = "change-me-in-production"
    stub_governance_queries(db)

    with patch(
        "webarchiver.application.readiness.FrontierRunner.project_frontier",
        return_value=[],
    ), patch(
        "webarchiver.application.readiness.build_ai_provider_status",
        return_value={
            "status": "configured",
            "model": "gpt-5.5",
            "provider_id": "codex_local",
            "provider_name": "codex-local",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "config_path": "/tmp/config.toml",
            "api_key_configured": True,
        },
    ):
        snapshot = build_readiness_snapshot(
            db,
            settings=Settings(secret_key=default_secret),
        )

    assert snapshot["readiness_summary"]["status"] == "not_ready"
    assert snapshot["readiness_summary"]["reasons"] == [
        "production secret key is not configured",
    ]
    assert snapshot["readiness_summary"]["checks"]["production_secret_configured"] is False
    assert default_secret not in str(snapshot)


def test_build_readiness_snapshot_rejects_documented_placeholder_secret() -> None:
    db = MagicMock()
    placeholder_secret = "replace-with-at-least-32-random-characters"
    stub_governance_queries(db)

    with patch(
        "webarchiver.application.readiness.FrontierRunner.project_frontier",
        return_value=[],
    ), patch(
        "webarchiver.application.readiness.build_ai_provider_status",
        return_value={
            "status": "configured",
            "model": "gpt-5.5",
            "provider_id": "codex_local",
            "provider_name": "codex-local",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "config_path": "/tmp/config.toml",
            "api_key_configured": True,
        },
    ):
        snapshot = build_readiness_snapshot(
            db,
            settings=Settings(secret_key=placeholder_secret),
        )

    assert snapshot["readiness_summary"]["status"] == "not_ready"
    assert snapshot["readiness_summary"]["checks"]["production_secret_configured"] is False
    assert placeholder_secret not in str(snapshot)


def test_build_readiness_snapshot_local_mode_does_not_block_on_secret_or_ai_provider() -> None:
    db = MagicMock()
    stub_governance_queries(db)

    with patch(
        "webarchiver.application.readiness.FrontierRunner.project_frontier",
        return_value=[],
    ), patch(
        "webarchiver.application.readiness.build_ai_provider_status",
        return_value={
            "status": "not_configured",
            "error": "missing provider",
            "api_key_configured": False,
        },
    ):
        snapshot = build_readiness_snapshot(
            db,
            settings=Settings(local_readiness_mode=True),
        )

    summary = snapshot["readiness_summary"]
    assert summary["status"] == "ready"
    assert summary["checks"]["local_readiness_mode"] is True
    assert summary["checks"]["ai_provider_configured"] is False
    assert summary["checks"]["production_secret_configured"] is False
    assert "local readiness mode is enabled" in summary["reasons"]


def test_build_readiness_snapshot_exposes_search_index_document_count() -> None:
    db = MagicMock()
    stub_governance_queries(db, search_document_count=4)

    with patch(
        "webarchiver.application.readiness.FrontierRunner.project_frontier",
        return_value=[],
    ):
        snapshot = build_readiness_snapshot(db)

    assert snapshot["search"] == {
        "capture_count": 0,
        "index_document_count": 4,
        "unindexed_capture_count": 0,
        "index_visible": True,
        "ranking_visible": True,
    }
    assert snapshot["readiness_summary"]["checks"]["search_index_visible"] is True


def test_build_readiness_snapshot_exposes_search_index_backlog_count() -> None:
    db = MagicMock()
    stub_governance_queries(db, search_document_count=4, get_capture_count=3, post_capture_count=3)

    with patch(
        "webarchiver.application.readiness.FrontierRunner.project_frontier",
        return_value=[],
    ):
        snapshot = build_readiness_snapshot(db)

    assert snapshot["search"]["capture_count"] == 6
    assert snapshot["search"]["index_document_count"] == 4
    assert snapshot["search"]["unindexed_capture_count"] == 2


def test_build_readiness_snapshot_reports_search_schema_drift_without_raising() -> None:
    db = MagicMock()

    def query_side_effect(*models: object) -> QueryStub:
        if len(models) == 1 and models[0] is CrawlerScript:
            return QueryStub([])
        if len(models) == 1 and models[0] is DomainRoutePackage:
            return QueryStub([])
        if len(models) == 1 and models[0] is ScriptTrial:
            return QueryStub([])
        if len(models) == 1 and models[0] is FrontierReadyQueue:
            return QueryStub([])
        if len(models) == 1 and models[0] is GetCapture:
            return QueryStub([object()])
        if len(models) == 1 and models[0] is PostCapture:
            return QueryStub([])
        if len(models) == 1 and models[0] is CaptureSearchDocument:
            return RaisingCountQuery(RuntimeError("column capture_search_documents.search_vector does not exist"))
        if len(models) == 2 and models[0] is ScriptTrial.script_id:
            return QueryStub([])
        raise AssertionError(f"Unexpected models queried: {models}")

    db.query.side_effect = query_side_effect

    with patch(
        "webarchiver.application.readiness.FrontierRunner.project_frontier",
        return_value=[],
    ):
        snapshot = build_readiness_snapshot(db)

    assert snapshot["search"]["index_visible"] is False
    assert snapshot["search"]["ranking_visible"] is False
    assert snapshot["search"]["schema"] == {
        "status": "drift",
        "expected_head": "0099_add_capture_search_document_search_vector",
        "action": "make local-migrate",
        "error_kind": "RuntimeError",
        "error": "column capture_search_documents.search_vector does not exist",
    }
    assert snapshot["readiness_summary"]["checks"]["search_index_visible"] is False
    assert "search index visibility is unavailable" in snapshot["readiness_summary"]["reasons"]
    db.rollback.assert_called_once()


def test_build_readiness_snapshot_aggregates_governance_state() -> None:
    db = MagicMock()
    script_rows = [
        SimpleNamespace(
            id=1,
            status=ScriptStatus.TRIAL,
            is_active=False,
            reviewed_at=None,
        ),
        SimpleNamespace(
            id=2,
            status=ScriptStatus.VALIDATED,
            is_active=False,
            reviewed_at=datetime.now(UTC),
        ),
        SimpleNamespace(
            id=3,
            status=ScriptStatus.ACTIVE,
            is_active=True,
            reviewed_at=datetime.now(UTC),
        ),
    ]
    trial_rows = [
        SimpleNamespace(id=5, success=True, self_validation_passed=True),
        SimpleNamespace(id=4, success=False, self_validation_passed=False),
        SimpleNamespace(id=3, success=True, self_validation_passed=False),
    ]

    stub_governance_queries(
        db,
        script_rows=script_rows,
        trial_rows=trial_rows,
        successful_validated_trial_count_rows=[
            (2, TRIAL_SUCCESS_THRESHOLD),
            (3, TRIAL_SUCCESS_THRESHOLD + 1),
        ],
    )

    with patch(
        "webarchiver.application.readiness.FrontierRunner.project_frontier",
        return_value=[],
    ), patch(
        "webarchiver.application.readiness.build_ai_provider_status",
        return_value={
            "status": "configured",
            "model": "gpt-5.5",
            "provider_id": "codex_local",
            "provider_name": "codex-local",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "config_path": "/tmp/config.toml",
            "api_key_configured": True,
        },
    ):
        snapshot = build_readiness_snapshot(
            db,
            settings=Settings(secret_key="production-test-secret"),
        )

    assert snapshot["governance"] == {
        "script_count": 3,
        "active_script_count": 1,
        "status_counts": {
            "trial": 1,
            "validated": 1,
            "active": 1,
        },
        "recent_trial_summary": {
            "total": 3,
            "successful": 2,
            "failed": 1,
            "validated": 1,
        },
        "ddl_ready_script_count": 2,
        "route_package_count": 0,
        "active_route_package_count": 0,
        "route_package_status_counts": {
            "draft": 0,
            "validated": 0,
            "trial": 0,
            "active": 0,
            "disabled": 0,
            "rejected": 0,
            "rolled_back": 0,
        },
        "trial_surface_available": True,
        "active_selection_visible": True,
        "route_package_selection_visible": True,
        "gray_zone_count": 0,
    }
    assert snapshot["readiness_summary"]["checks"] == {
        "scheduler_projection_available": True,
        "scheduler_domain_budget_visible": True,
        "governance_trial_surface_available": True,
        "governance_active_selection_visible": True,
        "route_package_selection_visible": True,
        "search_index_visible": True,
        "ai_provider_configured": True,
        "production_secret_configured": True,
        "phase2_attachment_points_documented": True,
    }


def test_build_readiness_snapshot_aggregates_route_package_governance_state() -> None:
    db = MagicMock()
    route_package_rows = [
        SimpleNamespace(id=1, status="draft"),
        SimpleNamespace(id=2, status="active"),
        SimpleNamespace(id=3, status="active"),
        SimpleNamespace(id=4, status="rolled_back"),
    ]
    stub_governance_queries(db, route_package_rows=route_package_rows)

    with patch(
        "webarchiver.application.readiness.FrontierRunner.project_frontier",
        return_value=[],
    ):
        snapshot = build_readiness_snapshot(db)

    assert snapshot["governance"]["route_package_count"] == 4
    assert snapshot["governance"]["active_route_package_count"] == 2
    assert snapshot["governance"]["route_package_status_counts"] == {
        "draft": 1,
        "validated": 0,
        "trial": 0,
        "active": 2,
        "disabled": 0,
        "rejected": 0,
        "rolled_back": 1,
    }
    assert snapshot["readiness_summary"]["checks"]["route_package_selection_visible"] is True



def test_build_readiness_snapshot_counts_operationally_active_unreviewed_scripts_as_gray_zone() -> None:
    db = MagicMock()
    script_rows = [
        SimpleNamespace(
            id=1,
            status=ScriptStatus.TRIAL,
            is_active=True,
            reviewed_at=None,
        ),
    ]

    stub_governance_queries(db, script_rows=script_rows)

    with patch(
        "webarchiver.application.readiness.FrontierRunner.project_frontier",
        return_value=[],
    ):
        snapshot = build_readiness_snapshot(db)

    assert snapshot["governance"]["active_script_count"] == 1
    assert snapshot["governance"]["gray_zone_count"] == 1
    assert snapshot["governance"]["ddl_ready_script_count"] == 0


def test_build_ai_provider_status_returns_sanitized_config() -> None:
    config = CodexAIConfig(
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        api_key="secret-value",
        api_key_source="codex_auth_json",
        config_path=Path("/tmp/config.toml"),
    )

    status = readiness.build_ai_provider_status(config_resolver=lambda: config)

    assert status == {
        "status": "configured",
        "model": "gpt-5.5",
        "provider_id": "codex_local",
        "provider_name": "codex-local",
        "base_url": "https://codex-compatible.example/v1",
        "wire_api": "responses",
        "config_path": "/tmp/config.toml",
        "api_key_configured": True,
        "api_key_source": "codex_auth_json",
    }
    assert "secret-value" not in str(status)


def test_build_ai_provider_status_returns_not_configured_for_config_error() -> None:
    def fail_config() -> CodexAIConfig:
        raise CodexAIConfigError("Codex config file not found: /tmp/missing.toml")

    status = readiness.build_ai_provider_status(config_resolver=fail_config)

    assert status == {
        "status": "not_configured",
        "error": "Codex config file not found: /tmp/missing.toml",
        "api_key_configured": False,
    }


def test_compute_readiness_summary_returns_not_ready_when_ai_provider_is_not_configured() -> None:
    checks = {
        "scheduler_projection_available": True,
        "scheduler_domain_budget_visible": True,
        "governance_trial_surface_available": True,
        "governance_active_selection_visible": True,
        "route_package_selection_visible": True,
        "search_index_visible": True,
        "ai_provider_configured": False,
        "production_secret_configured": True,
        "phase2_attachment_points_documented": True,
    }

    assert readiness._compute_readiness_summary(checks=checks, gray_zone_count=0) == {
        "status": "not_ready",
        "reasons": ["AI provider configuration is unavailable"],
        "checks": checks,
    }


def test_compute_readiness_summary_returns_not_ready_when_production_secret_is_not_configured() -> None:
    checks = {
        "scheduler_projection_available": True,
        "scheduler_domain_budget_visible": True,
        "governance_trial_surface_available": True,
        "governance_active_selection_visible": True,
        "route_package_selection_visible": True,
        "search_index_visible": True,
        "ai_provider_configured": True,
        "production_secret_configured": False,
        "phase2_attachment_points_documented": True,
    }

    assert readiness._compute_readiness_summary(checks=checks, gray_zone_count=0) == {
        "status": "not_ready",
        "reasons": ["production secret key is not configured"],
        "checks": checks,
    }



def test_compute_readiness_summary_returns_not_ready_for_missing_critical_checks() -> None:
    checks = {
        "scheduler_projection_available": False,
        "scheduler_domain_budget_visible": True,
        "governance_trial_surface_available": False,
        "governance_active_selection_visible": True,
        "route_package_selection_visible": True,
        "search_index_visible": True,
        "ai_provider_configured": True,
        "production_secret_configured": True,
        "phase2_attachment_points_documented": True,
    }

    assert readiness._compute_readiness_summary(checks=checks, gray_zone_count=0) == {
        "status": "not_ready",
        "reasons": [
            "frontier projection is unavailable",
            "trial evidence is not visible",
        ],
        "checks": checks,
    }


def test_compute_readiness_summary_prioritizes_not_ready_over_gray_zone_for_missing_critical_checks() -> None:
    checks = {
        "scheduler_projection_available": False,
        "scheduler_domain_budget_visible": True,
        "governance_trial_surface_available": True,
        "governance_active_selection_visible": True,
        "route_package_selection_visible": True,
        "search_index_visible": True,
        "ai_provider_configured": True,
        "production_secret_configured": True,
        "phase2_attachment_points_documented": True,
    }

    assert readiness._compute_readiness_summary(checks=checks, gray_zone_count=2) == {
        "status": "not_ready",
        "reasons": ["frontier projection is unavailable"],
        "checks": checks,
    }


def test_compute_readiness_summary_returns_not_ready_when_search_index_is_not_visible() -> None:
    checks = {
        "scheduler_projection_available": True,
        "scheduler_domain_budget_visible": True,
        "governance_trial_surface_available": True,
        "governance_active_selection_visible": True,
        "route_package_selection_visible": True,
        "search_index_visible": False,
        "ai_provider_configured": True,
        "production_secret_configured": True,
        "phase2_attachment_points_documented": True,
    }

    assert readiness._compute_readiness_summary(checks=checks, gray_zone_count=0) == {
        "status": "not_ready",
        "reasons": ["search index visibility is unavailable"],
        "checks": checks,
    }


def test_compute_readiness_summary_returns_not_ready_when_route_package_selection_is_not_visible() -> None:
    checks = {
        "scheduler_projection_available": True,
        "scheduler_domain_budget_visible": True,
        "governance_trial_surface_available": True,
        "governance_active_selection_visible": True,
        "route_package_selection_visible": False,
        "search_index_visible": True,
        "ai_provider_configured": True,
        "production_secret_configured": True,
        "phase2_attachment_points_documented": True,
    }

    assert readiness._compute_readiness_summary(checks=checks, gray_zone_count=0) == {
        "status": "not_ready",
        "reasons": ["route package selection is not visible"],
        "checks": checks,
    }


def test_compute_readiness_summary_returns_not_ready_when_attachment_points_are_undocumented() -> None:
    checks = {
        "scheduler_projection_available": True,
        "scheduler_domain_budget_visible": True,
        "governance_trial_surface_available": True,
        "governance_active_selection_visible": True,
        "route_package_selection_visible": True,
        "search_index_visible": True,
        "ai_provider_configured": True,
        "production_secret_configured": True,
        "phase2_attachment_points_documented": False,
    }

    assert readiness._compute_readiness_summary(checks=checks, gray_zone_count=0) == {
        "status": "not_ready",
        "reasons": ["phase 2 attachment points are not documented"],
        "checks": checks,
    }


def test_compute_readiness_summary_prioritizes_not_ready_over_gray_zone_for_attachment_docs() -> None:
    checks = {
        "scheduler_projection_available": True,
        "scheduler_domain_budget_visible": True,
        "governance_trial_surface_available": True,
        "governance_active_selection_visible": True,
        "route_package_selection_visible": True,
        "search_index_visible": True,
        "ai_provider_configured": True,
        "production_secret_configured": True,
        "phase2_attachment_points_documented": False,
    }

    assert readiness._compute_readiness_summary(checks=checks, gray_zone_count=2) == {
        "status": "not_ready",
        "reasons": ["phase 2 attachment points are not documented"],
        "checks": checks,
    }


def test_compute_readiness_summary_raises_for_missing_required_check_key() -> None:
    checks = {
        "scheduler_projection_available": True,
        "scheduler_domain_budget_visible": True,
        "governance_trial_surface_available": True,
        "governance_active_selection_visible": True,
        "route_package_selection_visible": True,
        "search_index_visible": True,
        "ai_provider_configured": True,
        "production_secret_configured": True,
    }

    with pytest.raises(KeyError, match="phase2_attachment_points_documented"):
        readiness._compute_readiness_summary(checks=checks, gray_zone_count=0)


def test_compute_readiness_summary_returns_needs_review_for_gray_zone() -> None:
    checks = {
        "scheduler_projection_available": True,
        "scheduler_domain_budget_visible": True,
        "governance_trial_surface_available": True,
        "governance_active_selection_visible": True,
        "route_package_selection_visible": True,
        "search_index_visible": True,
        "ai_provider_configured": True,
        "production_secret_configured": True,
        "phase2_attachment_points_documented": True,
    }

    assert readiness._compute_readiness_summary(checks=checks, gray_zone_count=2) == {
        "status": "needs_review",
        "reasons": ["active scripts need stronger trial evidence review"],
        "checks": checks,
    }


def test_compute_readiness_summary_returns_ready_when_all_checks_pass() -> None:
    checks = {
        "scheduler_projection_available": True,
        "scheduler_domain_budget_visible": True,
        "governance_trial_surface_available": True,
        "governance_active_selection_visible": True,
        "route_package_selection_visible": True,
        "search_index_visible": True,
        "ai_provider_configured": True,
        "production_secret_configured": True,
        "phase2_attachment_points_documented": True,
    }

    assert readiness._compute_readiness_summary(checks=checks, gray_zone_count=0) == {
        "status": "ready",
        "reasons": [
            "frontier projection is available",
            "domain cooldown state is visible",
            "trial evidence is visible",
            "active scripts are visible through stable governance state",
            "route package selection is visible",
            "search index visibility is available",
            "AI provider configuration is available",
            "production secret key is configured",
            "phase 2 attachment points are documented",
        ],
        "checks": checks,
    }


def test_readiness_route_returns_aggregated_payload() -> None:
    db = MagicMock()
    payload = {
        "scheduler": {},
        "governance": {},
        "ai_provider": {},
        "readiness_summary": {
            "status": "not_ready",
            "reasons": [],
            "checks": {},
        },
    }

    with patch("webarchiver.api.routes_readiness.build_readiness_snapshot", return_value=payload) as mock_build:
        result = get_readiness(db=db)

    assert result == payload
    mock_build.assert_called_once_with(db)
