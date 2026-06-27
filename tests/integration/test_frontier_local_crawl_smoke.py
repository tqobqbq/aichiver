from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from webarchiver.application.archive_service import ArchiveService
from webarchiver.application.topic_frontier_learning import TopicFrontierLearningService
from webarchiver.candidate_discovery.config import cached_url_filter_policy
from webarchiver.candidate_discovery.pending import PendingProbeFeatureCache
from webarchiver.cli.workflow_commands import run_topic
from webarchiver.db.models import FrontierAttempt, GetCapture, TopicFrontierState
from webarchiver.db.session import Base
from webarchiver.settings import Settings, get_settings


pytestmark = pytest.mark.integration


def test_frontier_small_local_crawl_records_attempt_and_learning_evidence(tmp_path, monkeypatch) -> None:
    topic_profile = tmp_path / "topic-profile.json"
    topic_profile.write_text(
        json.dumps(
            {
                "canonical_name": "Maria-sama ga Miteru",
                "aliases": ["Marimite"],
                "transliterations": [],
                "negative_terms": ["shopping"],
                "seed_urls": [{"url": "http://example.test/seed"}],
                "approved_terms": ["Yamayurikai"],
            }
        ),
        encoding="utf-8",
    )
    settings = Settings(
        scripts_root=str(Path(__file__).resolve().parents[2] / "scripts"),
        local_artifact_root=str(tmp_path / "artifacts"),
        topic_profile_path=str(topic_profile),
        default_request_timeout_seconds=2,
        escalation_enabled=False,
    )
    monkeypatch.setattr("webarchiver.storage.factory.get_settings", lambda: settings)
    monkeypatch.setattr("webarchiver.script_runtime.loader.get_settings", lambda: settings)
    monkeypatch.setattr("webarchiver.capture.requests_capture.get_settings", lambda: settings)
    monkeypatch.setattr("webarchiver.capture.escalation.orchestrator.get_settings", lambda: settings)
    monkeypatch.setattr("scripts.system.baseline_script_base.get_settings", lambda: settings)
    get_settings.cache_clear()
    cached_url_filter_policy.cache_clear()

    db, engine = _db()
    try:
        pending_probes = PendingProbeFeatureCache()
        monkeypatch.setattr("webarchiver.candidate_discovery.pipeline.PENDING_PROBES", pending_probes)
        monkeypatch.setattr("webarchiver.application.frontier_run_state.PENDING_PROBES", pending_probes)
        _bind_baseline_script_session(monkeypatch, db)
        service = ArchiveService(
            settings_provider=lambda: settings,
            create_tables_fn=lambda: None,
            site_ai_generation=_NoSiteAiGeneration(),
            site_ai_generation_policy=lambda _payload, _url: False,
        )
        service.bootstrap(db)

        with _local_site() as site:
            seed_url = f"{site}/seed"
            candidate_url = f"{site}/topic/maria-sama-article"
            seed_capture = service.capture_url(db, seed_url)
            db.commit()

            candidate_state = (
                db.query(TopicFrontierState)
                .filter(TopicFrontierState.discovery_source_capture_id == seed_capture["capture_id"])
                .one()
            )
            assert candidate_state.crawl_status == "queued"
            assert candidate_state.topic_score >= 70
            assert candidate_state.metadata_json["topic_feature_log"]["dom_region"] == "main"

            run = service.run_next_frontier(db)
            assert run is not None
            assert run["status"] == "captured"
            assert run["capture_kind"] == "get"
            assert run["frontier_attempt_id"] == db.query(FrontierAttempt).one().id
            assert run["frontier_decision_audit"]["decision_kind"] == "runtime_queue_run_next"
            assert run["frontier_decision_audit"]["selected_url_id"] == candidate_state.url_id
            assert run["discovered_count"] == 0
            assert run["discovery_fanout_summary"]["fanout_bucket"] == "none"

            db.refresh(candidate_state)
            assert candidate_state.crawl_status == "revisit"
            assert candidate_state.success_count == 1
            assert db.query(GetCapture).filter(GetCapture.final_url == candidate_url).count() == 1

            learning = TopicFrontierLearningService().build_profile(db, limit=10)
            assert learning["attempt_count"] == 1
            assert learning["decision_count"] == 1
            assert learning["ranking_row_count"] == 1
            assert learning["reward_row_count"] == 1
            assert learning["candidate_action_row_count"] >= 1
            assert learning["reward_rows"][0]["capture_success_bucket"] == "capture_success"
            assert learning["candidate_action_rows"][0]["selected"] is True
    finally:
        db.close()
        engine.dispose()


def test_run_topic_local_smoke_runs_seed_and_frontier_loop(tmp_path, monkeypatch, capsys) -> None:
    with _local_site() as site:
        topic_profile = tmp_path / "topic-profile.json"
        topic_profile.write_text(
            json.dumps(
                {
                    "canonical_name": "Maria-sama ga Miteru",
                    "aliases": ["Marimite"],
                    "transliterations": [],
                    "negative_terms": ["shopping"],
                    "seed_urls": [{"url": f"{site}/seed", "source": "run-topic-smoke"}],
                    "approved_terms": ["Yamayurikai"],
                }
            ),
            encoding="utf-8",
        )
        settings = Settings(
            scripts_root=str(Path(__file__).resolve().parents[2] / "scripts"),
            local_artifact_root=str(tmp_path / "artifacts"),
            topic_profile_path=str(topic_profile),
            default_request_timeout_seconds=2,
            escalation_enabled=False,
        )
        monkeypatch.setattr("webarchiver.storage.factory.get_settings", lambda: settings)
        monkeypatch.setattr("webarchiver.script_runtime.loader.get_settings", lambda: settings)
        monkeypatch.setattr("webarchiver.capture.requests_capture.get_settings", lambda: settings)
        monkeypatch.setattr("webarchiver.capture.escalation.orchestrator.get_settings", lambda: settings)
        monkeypatch.setattr("webarchiver.cli.workflow_commands.get_settings", lambda: settings)
        monkeypatch.setattr("scripts.system.baseline_script_base.get_settings", lambda: settings)
        get_settings.cache_clear()
        cached_url_filter_policy.cache_clear()

        db, engine = _db()
        try:
            pending_probes = PendingProbeFeatureCache()
            monkeypatch.setattr("webarchiver.candidate_discovery.pipeline.PENDING_PROBES", pending_probes)
            monkeypatch.setattr("webarchiver.application.frontier_run_state.PENDING_PROBES", pending_probes)
            _bind_baseline_script_session(monkeypatch, db)
            service = ArchiveService(
                settings_provider=lambda: settings,
                create_tables_fn=lambda: None,
                site_ai_generation=_NoSiteAiGeneration(),
                site_ai_generation_policy=lambda _payload, _url: False,
            )
            service.bootstrap(db)

            run_topic(
                SimpleNamespace(
                    reset=True,
                    no_seed=False,
                    no_extractor=True,
                    max_seconds=5.0,
                    max_iterations=1,
                    extractor_top_apex=1,
                ),
                archive_service=service,
            )

            payload = json.loads(capsys.readouterr().out)
            assert payload["phases"]["seed"]["count"] == 1
            assert payload["phases"]["frontier_loop"]["iterations"] == 1
            assert payload["phases"]["frontier_loop"]["status_counts"] == {"captured": 1}
            assert payload["phases"]["extractor_generation"] == {"skipped": True, "reason": "no_extractor_flag"}
            assert payload["totals"]["topic_frontier_states"] >= 1
            assert payload["totals"]["frontier_attempts"] == 1
            assert payload["totals"]["get_captures"] >= 2
        finally:
            db.close()
            engine.dispose()


def _db() -> tuple[Session, object]:
    engine = create_engine(
        "sqlite+pysqlite://",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, future=True, expire_on_commit=False)(), engine


class _NoSiteAiGeneration:
    def maybe_generate_after_capture_result(self, *_args: object, **_kwargs: object) -> dict[str, object]:
        raise AssertionError("site-ai generation is disabled in this smoke")


def _bind_baseline_script_session(monkeypatch, db: Session) -> None:
    class SharedSession:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def __getattr__(self, name: str):
            return getattr(db, name)

        def close(self) -> None:
            pass

    monkeypatch.setattr("webarchiver.db.session.SessionLocal", lambda *args, **kwargs: SharedSession())
    monkeypatch.setattr("webarchiver.cli.workflow_commands.SessionLocal", lambda *args, **kwargs: SharedSession())
    monkeypatch.setattr("scripts.system.baseline_script_base.SessionLocal", lambda *args, **kwargs: SharedSession())


@contextmanager
def _local_site() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FrontierSmokeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class _FrontierSmokeHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/seed":
            self._html(
                "<!doctype html><html><body><main>"
                "<h1>Maria-sama ga Miteru local seed</h1>"
                '<p>Yamayurikai notes link to a focused Marimite article.</p>'
                '<a href="/topic/maria-sama-article">Maria-sama ga Miteru Yamayurikai article</a>'
                "</main></body></html>"
            )
            return
        if self.path == "/topic/maria-sama-article":
            self._html(
                "<!doctype html><html><body><main><article>"
                "<h1>Maria-sama ga Miteru Yamayurikai article</h1>"
                "<p>Small frontier local crawl fixture body.</p>"
                "</article></main></body></html>"
            )
            return
        self.send_response(404)
        self.end_headers()

    def _html(self, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format: str, *_args: object) -> None:
        pass
