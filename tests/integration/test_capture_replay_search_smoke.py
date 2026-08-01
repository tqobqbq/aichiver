from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from webarchiver.api.background_maintenance import BackgroundMaintenanceConfig, BackgroundMaintenanceService
from webarchiver.api.app import create_app
from webarchiver.api.deps import db_session
from webarchiver.application.archive_service import ArchiveService
from webarchiver.candidate_discovery.config import cached_url_filter_policy
from webarchiver.capture.persistence import capture_is_persisted
from webarchiver.db.models import Artifact, GetCapture
from webarchiver.db.session import Base
from webarchiver.search.service import search_captures
from webarchiver.settings import Settings, get_settings
from webarchiver.storage.factory import build_artifact_storage


pytestmark = pytest.mark.integration


def test_capture_storage_replay_search_local_smoke(tmp_path, monkeypatch) -> None:
    topic_profile = tmp_path / "topic-profile.json"
    topic_profile.write_text(
        json.dumps(
            {
                "canonical_name": "No Matching Smoke Topic",
                "aliases": [],
                "transliterations": [],
                "negative_terms": [],
                "seed_urls": [{"url": "http://example.test/seed"}],
                "approved_terms": [],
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
    monkeypatch.setattr("webarchiver.settings.get_settings", lambda: settings)
    monkeypatch.setattr("webarchiver.storage.factory.get_settings", lambda: settings)
    monkeypatch.setattr("webarchiver.script_runtime.loader.get_settings", lambda: settings)
    monkeypatch.setattr("webarchiver.capture.requests_capture.get_settings", lambda: settings)
    monkeypatch.setattr("webarchiver.capture.escalation.orchestrator.get_settings", lambda: settings)
    monkeypatch.setattr("webarchiver.api.app.get_settings", lambda: settings)
    monkeypatch.setattr("webarchiver.api.routes_replay.get_settings", lambda: settings)
    monkeypatch.setattr("scripts.system.baseline_script_base.get_settings", lambda: settings)
    # The fixture owns this loopback server. Bypass the transport SSRF gate
    # only for the local smoke; production remains fail-closed.
    monkeypatch.setattr(
        "webarchiver.capture.network_policy.require_public_http_url",
        lambda _url: None,
    )
    get_settings.cache_clear()
    cached_url_filter_policy.cache_clear()

    db, engine = _db()
    try:
        _bind_baseline_script_session(monkeypatch, db)
        service = ArchiveService(
            settings_provider=lambda: settings,
            create_tables_fn=lambda: None,
            site_ai_generation=_NoSiteAiGeneration(),
            site_ai_generation_policy=lambda _payload, _url: False,
        )
        service.bootstrap(db)

        with _local_site() as site:
            url = f"{site}/article"
            captured = service.capture_url(db, url)
            db.commit()

            capture_kind = str(captured["capture_kind"])
            capture_id = int(captured["capture_id"])
            capture = db.query(GetCapture).filter(GetCapture.id == capture_id).one()
            artifact = db.query(Artifact).filter(Artifact.id == capture.artifact_id).one()

            assert capture_kind == "get"
            assert capture.http_status == 200
            assert build_artifact_storage().get_bytes(artifact.storage_path).decode("utf-8").startswith("<!doctype html>")
            assert capture_is_persisted(db, capture_kind="get", capture_id=capture_id)

            with _replay_client(db, service, settings) as client:
                timestamp = int(capture.finished_at.timestamp())
                replay = client.get(
                    f"/render/{timestamp}/{url}",
                    headers={"Sec-Fetch-Dest": "iframe", "Sec-Fetch-Site": "same-site"},
                )
                assert replay.status_code == 200
                assert "Memento-Datetime" in replay.headers
                assert "Local Smoke Archive Article" in replay.text
                assert "data-webarchiver-replay-runtime" in replay.text

            [match] = search_captures(db, "article", deduplicate=True)
            assert match["capture_kind"] == "get"
            assert match["capture_id"] == capture_id
            assert "final_url" in match["matched_fields"]
            assert match["search_source"] == "metadata"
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
        def __getattr__(self, name: str):
            return getattr(db, name)

        def close(self) -> None:
            pass

    monkeypatch.setattr("webarchiver.db.session.SessionLocal", lambda *args, **kwargs: SharedSession())
    monkeypatch.setattr("scripts.system.baseline_script_base.SessionLocal", lambda *args, **kwargs: SharedSession())


@contextmanager
def _replay_client(db: Session, service: ArchiveService, settings: Settings) -> Iterator[TestClient]:
    maintenance = BackgroundMaintenanceService(
        frontier_runner=service.frontier_runner,
        session_factory=lambda: db,
        config=BackgroundMaintenanceConfig(enabled=False),
    )
    app = create_app(background_maintenance_service=maintenance)

    def override_db() -> Iterator[Session]:
        yield db

    app.dependency_overrides[db_session] = override_db
    with TestClient(app, base_url=settings.replay_origin) as client:
        yield client


@contextmanager
def _local_site() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SmokeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class _SmokeHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/article":
            body = (
                "<!doctype html><html><head><title>Local Smoke Archive Article</title>"
                '<link rel="stylesheet" href="/asset.css"></head><body>'
                "<main><h1>Local Smoke Archive Article</h1>"
                '<article><p>Capture storage replay search smoke body.</p>'
                '<img src="/image.png" alt="fixture image"></article></main>'
                "</body></html>"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, _format: str, *_args: object) -> None:
        pass
