from __future__ import annotations

import dataclasses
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
from webarchiver.candidate_discovery.config import (
    FastFeedbackProbabilities,
    cached_url_filter_policy,
)
from webarchiver.candidate_discovery.fast_feedback import FAST_LANE
from webarchiver.candidate_discovery.fast_feedback_policy import (
    FastFeedbackProbabilityController,
)
from webarchiver.candidate_discovery.pending import PendingTrainingFeatureCache
from webarchiver.cli.workflow_commands import run_topic
from webarchiver.db.models import GetCapture, GetUrl
from webarchiver.db.session import Base
from webarchiver.settings import Settings, get_settings


pytestmark = pytest.mark.integration


def _configure(monkeypatch, tmp_path, *, seed_url: str) -> Settings:
    topic_profile = tmp_path / "topic-profile.json"
    topic_profile.write_text(
        json.dumps(
            {
                "canonical_name": "Maria-sama ga Miteru",
                "aliases": ["Marimite"],
                "transliterations": [],
                "negative_terms": ["shopping"],
                "seed_urls": [{"url": seed_url}],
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
        frontier_model_path=str(tmp_path / "frontier-model.waft"),
    )
    monkeypatch.setattr("webarchiver.storage.factory.get_settings", lambda: settings)
    monkeypatch.setattr("webarchiver.script_runtime.loader.get_settings", lambda: settings)
    monkeypatch.setattr("webarchiver.capture.requests_capture.get_settings", lambda: settings)
    monkeypatch.setattr("webarchiver.capture.escalation.orchestrator.get_settings", lambda: settings)
    monkeypatch.setattr("scripts.system.baseline_script_base.get_settings", lambda: settings)
    get_settings.cache_clear()
    cached_url_filter_policy.cache_clear()

    # deterministic fast feedback: every capture nominates its one admitted link
    policy = dataclasses.replace(
        cached_url_filter_policy(),
        fast_feedback_probabilities=FastFeedbackProbabilities(1.0, 1.0, 1.0),
    )
    monkeypatch.setattr("webarchiver.candidate_discovery.pipeline.cached_url_filter_policy", lambda: policy)
    monkeypatch.setattr(
        "webarchiver.candidate_discovery.pipeline.RUNTIME_FAST_FEEDBACK_PROBABILITIES",
        FastFeedbackProbabilityController(policy.fast_feedback_probabilities),
    )
    # the fixture site lives on 127.0.0.1, which the production local-address gate rejects
    monkeypatch.setattr("webarchiver.candidate_discovery.hard_filters._is_local_host", lambda _host: False)
    # This integration fixture deliberately owns the loopback server. Bypass
    # the transport SSRF gate only inside this test; production keeps the
    # fail-closed public-address policy.
    monkeypatch.setattr(
        "webarchiver.capture.network_policy.require_public_http_url",
        lambda _url: None,
    )

    # isolate the process-local training channel per test
    FAST_LANE.clear()
    pending = PendingTrainingFeatureCache(policy=policy)
    monkeypatch.setattr("webarchiver.candidate_discovery.pipeline.PENDING_TRAINING_FEATURES", pending)
    monkeypatch.setattr("webarchiver.application.frontier.PENDING_TRAINING_FEATURES", pending)
    return settings


def _service(settings: Settings) -> ArchiveService:
    return ArchiveService(
        settings_provider=lambda: settings,
        create_tables_fn=lambda: None,
        site_ai_generation=_NoSiteAiGeneration(),
        site_ai_generation_policy=lambda _payload, _url: False,
    )


def test_frontier_small_local_crawl_admits_trains_and_fetches(tmp_path, monkeypatch) -> None:
    with _local_site() as site:
        settings = _configure(monkeypatch, tmp_path, seed_url=f"{site}/seed")
        db, engine = _db()
        try:
            _bind_baseline_script_session(monkeypatch, db)
            service = _service(settings)
            service.bootstrap(db)

            seed_url = f"{site}/seed"
            candidate_url = f"{site}/topic/maria-sama-article"
            seed_capture = service.capture_url(db, seed_url)
            db.commit()

            # seed page is HTML: scored at page level and its one link admitted
            assert seed_capture["result"]["discovered_count"] == 1
            assert seed_capture["result"]["page_topic_score"] >= 40
            candidate = db.query(GetUrl).filter(GetUrl.original_url == candidate_url).one()
            assert candidate.last_attempted_at is None
            assert candidate.topic_score >= 70
            assert candidate.score >= 60
            # Rule priority is independent from the cold FTRL reliability
            # estimate: no online update has happened yet.
            assert candidate.uncertainty == 100

            run = service.run_next_frontier(db)
            assert run is not None
            assert run["status"] == "captured"
            assert run["capture_kind"] == "get"
            assert run["url"] == candidate_url
            assert run["discovered_count"] == 0
            # article body is on-topic HTML -> pending feature trained with full reward
            assert run["page_topic_score"] >= 70
            assert run["candidate_learning"]["trained"] is True
            assert run["candidate_learning"]["profile"] == "fast-feedback-training-v2"
            assert run["candidate_learning"]["reward"] == 1.0
            # readable article keeps the full quality factor
            assert run["candidate_learning"]["quality_factor"] == 1.0

            service.frontier_runner.flush(db)
            db.refresh(candidate)
            assert candidate.last_success_at is not None
            assert candidate.last_error_kind is None
            assert candidate.last_capture_id == run["capture_id"]
            assert candidate.consecutive_failures == 0
            assert db.query(GetCapture).filter(GetCapture.final_url == candidate_url).count() == 1
        finally:
            db.close()
            engine.dispose()


def test_run_topic_local_smoke_runs_seed_and_frontier_loop(tmp_path, monkeypatch, capsys) -> None:
    with _local_site() as site:
        settings = _configure(monkeypatch, tmp_path, seed_url=f"{site}/seed")
        monkeypatch.setattr("webarchiver.cli.workflow_commands.get_settings", lambda: settings)
        saved = []
        monkeypatch.setattr("webarchiver.ai.online_model.save_model", lambda: saved.append(True))

        db, engine = _db()
        try:
            _bind_baseline_script_session(monkeypatch, db)
            service = _service(settings)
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
            assert payload["phases"]["frontier_loop"]["status_counts"] == {
                "captured": 1
            }
            assert payload["phases"]["extractor_generation"] == {"skipped": True, "reason": "no_extractor_flag"}
            assert payload["totals"]["urls"] >= 2
            # both the seed (stamped by its direct capture) and the frontier
            # candidate carry last_success_at — facts, not queue state
            assert payload["totals"]["fetched_urls"] == 2
            assert payload["totals"]["get_captures"] >= 2
            assert saved == [True]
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
            # Return the real SQLAlchemy Session so production-only bulk proof
            # paths are exercised; the wrapper merely keeps this fixture's
            # shared Session open across workflow context-manager boundaries.
            return db

        def __exit__(self, *_args):
            return None

        def __getattr__(self, name: str):
            return getattr(db, name)

        def close(self) -> None:
            pass

    monkeypatch.setattr("webarchiver.db.session.SessionLocal", lambda *args, **kwargs: SharedSession())
    monkeypatch.setattr(
        "webarchiver.cli.workflow_commands.SessionLocal",
        lambda *args, **kwargs: db,
    )
    monkeypatch.setattr(
        "webarchiver.cli.workflow_commands._close_session",
        lambda _db: None,
    )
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
                "<p>Yamayurikai notes link to a focused Marimite article.</p>"
                '<a href="/topic/maria-sama-article">Maria-sama ga Miteru Yamayurikai article</a>'
                "</main></body></html>"
            )
            return
        if self.path == "/topic/maria-sama-article":
            self._html(
                "<!doctype html><html><body><main><article>"
                "<h1>Maria-sama ga Miteru Yamayurikai article</h1>"
                "<p>Maria-sama ga Miteru fans call Maria-sama ga Miteru simply Marimite; "
                "the Marimite fixture body keeps this local crawl on topic.</p>"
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
