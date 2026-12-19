"""Manual operator work remains available when resident crawling is disabled."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import sleep
from aichiver.authoring.execution import SceneExecutor

from fastapi.testclient import TestClient
from migagent import default_profile
import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from aichiver.app import build_app_resources, create_serve_application
from aichiver.authoring.execution_policy import default_execution_policy
from aichiver.config import Settings, get_settings
from aichiver.db.bootstrap import bootstrap_database
from aichiver.db.models import (
    ApexDomain,
    CrawlPlan,
    FullDomain,
    GetUrl,
    GetUrlState,
    SiteAiAuthoringPolicy,
    SiteAiPackage,
)
from aichiver.packages.source.workspaces import CandidateWorkspaceStore
from aichiver.url_identity import path_digest


class _UnusedAuthoring:
    """Only LLM construction is replaced; all scheduling and Cells stay real."""

    llm_config = default_profile("codex", model="unused-test-model", effort="low")

    def __init__(self, audit_root: Path) -> None:
        self.audit_root = audit_root
        self.closed = False
        self.executor = SceneExecutor(
            lambda: default_execution_policy(self.llm_config),
            adapter_factory=lambda name: pytest.fail("unexpected LLM work"),
        )

    def close(self) -> None:
        self.executor.runner.close()
        self.closed = True


def test_disabled_background_crawl_preserves_manual_frontier_and_periodic_work(
    postgres_database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root = Path(__file__).resolve().parents[2]
    with postgres_database_engine.connect() as connection:
        owner_role = connection.scalar(text("SELECT current_user"))
    settings = Settings(
        _env_file=None,
        database_url=postgres_database_engine.url.render_as_string(hide_password=False),
        database_owner_role=owner_role,
        local_artifact_root=str(tmp_path / "artifacts"),
        learning_checkpoint_dir=str(tmp_path / "learning"),
        site_ai_package_store_root=str(tmp_path / "package-store"),
        site_ai_authoring_run_root=str(tmp_path / "authoring"),
        # Application startup may settle this root; never inspect live LLM jobs.
        site_ai_authoring_cgroup_root=str(tmp_path / "authoring-cgroups"),
        scripts_root=str(project_root / "scripts"),
        topic_profile_path=str(project_root / "config" / "topic-profile.json"),
        background_crawl_enabled=False,
        crawl_workers=1,
        periodic_workers=1,
        tldextract_offline=True,
    )
    authoring = _UnusedAuthoring(Path(settings.site_ai_authoring_run_root))
    monkeypatch.setattr(
        "aichiver.authoring.factory.build_authoring_service",
        lambda **_kwargs: (
            authoring, {"status": "ready", "checks": {}, "reasons": []},
        ),
    )
    monkeypatch.setenv("AICHIVER_TLDEXTRACT_OFFLINE", "true")
    monkeypatch.setenv("AICHIVER_APP_ORIGIN", settings.app_origin)
    monkeypatch.setenv("AICHIVER_TOPIC_PROFILE_PATH", settings.topic_profile_path)
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.delenv("UVICORN_WORKERS", raising=False)
    get_settings.cache_clear()

    resources = build_app_resources(settings)
    try:
        source = tmp_path / "source"
        source.mkdir()
        (source / "router.py").write_text(
            "from site_package_sdk import ProcessUrlResult, db\n"
            "def select(url, function_name, kwargs):\n"
            "    if function_name == 'can_admit_url':\n"
            "        return True\n"
            "    assert function_name == 'process_url'\n"
            "    db.execute(\"UPDATE manual_crawl_effects SET executions="
            "executions+1 WHERE kind='frontier'\")\n"
            "    return ProcessUrlResult.completed()\n",
            encoding="utf-8",
        )
        (source / "periodic.py").write_text(
            "from site_package_sdk import db\n"
            "def refresh(apex_id):\n"
            "    db.execute(\"UPDATE manual_crawl_effects SET executions="
            "executions+1 WHERE kind='periodic'\")\n",
            encoding="utf-8",
        )
        workspaces = CandidateWorkspaceStore(resources.console.layout)
        workspaces.prepare(job_id=1, source=source)
        commit = resources.console.exports.repository.commit_candidate(job_id=1, claim_epoch=1, base_commit=None)
        with resources.session_factory() as db:
            bootstrap_database(db, storage=resources.script_resources.storage)
            policy = db.get(SiteAiAuthoringPolicy, 1)
            assert policy is not None
            policy.thresholds = []
            policy.global_notes_auto = False
            db.add(SiteAiPackage(id=7, current_commit_oid=commit))
            db.flush()
            apex = ApexDomain(
                apex_hostname="example.com", site_ai_package_id=7,
            )
            db.add(apex)
            db.flush()
            domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
            db.add(domain)
            db.flush()
            db.add(GetUrl(
                id=7, full_domain_id=domain.id, is_https=True,
                path="/manual", path_digest=path_digest("/manual"),
            ))
            db.flush()
            db.add(GetUrlState(url_id=7))
            db.add(CrawlPlan(
                id=7, site_ai_package_id=7, apex_domain_id=apex.id,
                task_name="refresh", interval_seconds=3600,
                next_run_at=datetime.now(UTC) - timedelta(seconds=1),
            ))
            db.execute(text(
                "CREATE TABLE manual_crawl_effects "
                "(kind text PRIMARY KEY, executions integer NOT NULL)"
            ))
            db.execute(text(
                "INSERT INTO manual_crawl_effects VALUES ('frontier', 0), ('periodic', 0)"
            ))
            db.commit()

        application = create_serve_application(resources_factory=lambda: resources)
        with TestClient(application, base_url=settings.app_origin) as client:
            # Cross several resident ticks with both types of work already due.
            sleep(0.25)
            status = resources.coordinator.status_snapshot()
            assert status["background_crawl_enabled"] is False
            assert status["running"] is True
            assert status["workflow_running"] is True
            assert status["workflow_error"] is None
            assert status["accepting"] is True
            with resources.session_factory() as db:
                assert db.scalar(text("SELECT sum(executions) FROM manual_crawl_effects")) == 0
                assert db.get(GetUrlState, 7).last_processing_attempted_at is None
                assert db.get(CrawlPlan, 7).last_run_at is None
            assert resources.package_runtime.status_snapshot()["active_count"] == 0

            frontier_response = client.post(
                "/api/operator/topic/run",
                headers={"Origin": settings.app_origin},
                json={"seed": False, "max_iterations": 1, "max_seconds": 15.0},
            )
            assert frontier_response.status_code == 200, frontier_response.text
            crawl = frontier_response.json()["phases"]["crawl"]
            assert crawl["status_counts"] == {"completed": 1}
            assert crawl["periodic_outcomes"] == []
            with resources.session_factory() as db:
                assert db.get(GetUrlState, 7).processing_completed_count == 1
                assert db.get(CrawlPlan, 7).last_run_at is None
                assert dict(db.execute(text(
                    "SELECT kind, executions FROM manual_crawl_effects"
                )).all()) == {"frontier": 1, "periodic": 0}

            periodic_response = client.post(
                "/api/operator/periodic/run",
                headers={"Origin": settings.app_origin},
                json={"max_tasks": 1, "max_seconds": 15.0},
            )
            assert periodic_response.status_code == 200, periodic_response.text
            periodic = periodic_response.json()
            assert periodic["ran"] == 1
            assert periodic["outcomes"][0]["status"] == "committed"
            with resources.session_factory() as db:
                plan = db.get(CrawlPlan, 7)
                assert plan.last_run_at is not None
                assert plan.next_run_at > plan.last_run_at
                assert dict(db.execute(text(
                    "SELECT kind, executions FROM manual_crawl_effects"
                )).all()) == {"frontier": 1, "periodic": 1}
            assert resources.coordinator.status_snapshot()["running"] is True
            assert resources.coordinator.status_snapshot()["workflow_running"] is True
        assert application.state.resources is None
        assert resources.package_runtime.status_snapshot()["closed"] is True
        assert authoring.closed is True
    finally:
        resources.close()
        get_settings.cache_clear()
