from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from scripts.system.script_base import ScriptBase
from webarchiver.db.codebooks import clear_codebook_caches, content_type_codes
from webarchiver.db.models import Artifact, ArtifactFile, CrawlerScript, GetCapture, GetUrl
from webarchiver.db.session import Base
from webarchiver.script_api import (
    capture_routed_url,
    flush_database_writes,
    lookup_url,
    render_routed_url,
    submit_url,
)
from webarchiver.script_runtime.binding import ScriptRuntime, bind_runtime, current_runtime
from webarchiver.script_runtime.contracts import UrlDecision, UrlState
from webarchiver.script_runtime.routing import RoutedScript
from webarchiver.storage.shared import get_or_create_url


class _Resolver:
    def __init__(self, receive_url, *, module=None) -> None:
        self.module = module or SimpleNamespace(receive_url=receive_url)
        self.calls: list[str] = []

    def resolve(self, db, url: str, *, route_script_id=None) -> RoutedScript:
        _ = db, route_script_id
        self.calls.append(url)
        return RoutedScript(
            route_script_id=7,
            script_id=11,
            script_path=Path("/tmp/site_packages/7/0.py"),
            module=self.module,
        )


def _db() -> tuple[object, Session]:
    clear_codebook_caches()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return engine, Session(engine)


def test_script_function_api_routes_then_batches_duplicate_urls() -> None:
    engine, db = _db()
    resolver = _Resolver(lambda url, **_: UrlDecision.accept(url, resource_kind="html"))
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=resolver,
    )
    try:
        with bind_runtime(runtime):
            first = submit_url("https://target.example/a", score=10)
            second = submit_url("https://target.example/a", score=80)
            pending = lookup_url("https://target.example/a")
            ids = flush_database_writes()

        assert first.accepted and second.accepted
        assert first.route_script_id == 7
        assert pending is not None and pending.pending
        assert len(ids) == 1
        row = db.query(GetUrl).one()
        assert row.score == 80
        assert resolver.calls == ["https://target.example/a", "https://target.example/a"]
    finally:
        db.close()
        engine.dispose()


def test_rejected_target_decision_never_enters_url_pool() -> None:
    engine, db = _db()
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(lambda url, **_: UrlDecision.reject(url, reason="out_of_scope")),
    )
    try:
        with bind_runtime(runtime):
            result = submit_url("https://target.example/private")
            assert flush_database_writes() == {}
        assert not result.accepted
        assert result.decision.reason == "out_of_scope"
        assert db.query(GetUrl).count() == 0
    finally:
        db.close()
        engine.dispose()


def test_nested_route_binds_target_script_identity() -> None:
    engine, db = _db()
    observed: list[tuple[int, str]] = []

    def receive(url: str, **_) -> UrlDecision:
        runtime = current_runtime()
        observed.append((runtime.script_id, runtime.script_path))
        return UrlDecision.accept(url)

    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(receive),
    )
    try:
        with bind_runtime(runtime):
            assert submit_url("https://target.example/a").accepted
        assert observed == [(11, "/tmp/site_packages/7/0.py")]
    finally:
        db.close()
        engine.dispose()


def test_script_function_api_dispatches_capture_and_render_to_target_script() -> None:
    engine, db = _db()
    observed: list[tuple[str, int]] = []

    def capture_url(*, script_id: int, url: str, **_) -> dict[str, object]:
        observed.append(("capture", current_runtime().script_id))
        assert script_id == 11 and url == "https://target.example/a"
        return {"capture_kind": "get", "capture_id": 17}

    def render_url(url: str, **_) -> dict[str, object]:
        observed.append(("render", current_runtime().script_id))
        return {"html": f"<p>{url}</p>"}

    module = SimpleNamespace(
        receive_url=lambda url, **_: UrlDecision.accept(url),
        capture_url=capture_url,
        render_url=render_url,
    )
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(module.receive_url, module=module),
    )
    try:
        with bind_runtime(runtime):
            capture = capture_routed_url("https://target.example/a")
            rendered = render_routed_url("https://target.example/a")
        assert capture["capture_id"] == 17
        assert rendered["html"] == "<p>https://target.example/a</p>"
        assert observed == [("capture", 11), ("render", 11)]
    finally:
        db.close()
        engine.dispose()


def test_failed_nested_capture_restores_parent_url_buffer() -> None:
    engine, db = _db()

    class FailingScript(ScriptBase):
        save_useful_information_only = False

        def capture_providers(self):
            return ()

        def request_transport(self, request_spec):
            raise RuntimeError(f"fetch failed: {request_spec.url}")

    script = FailingScript()
    module = SimpleNamespace(
        receive_url=script.receive_url,
        capture_url=script.capture_url,
    )
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(module.receive_url, module=module),
    )
    try:
        with bind_runtime(runtime):
            assert submit_url("https://target.example/queued").accepted
            try:
                capture_routed_url("https://target.example/fails")
            except RuntimeError as exc:
                assert "fetch failed" in str(exc)
            else:
                raise AssertionError("nested capture must fail")
            assert runtime.url_pool.status()["pending_rows"] == 1
            flush_database_writes()
        assert [row.original_url for row in db.query(GetUrl).all()] == [
            "https://target.example/queued"
        ]
    finally:
        db.close()
        engine.dispose()


def test_default_capture_policy_reuses_fresh_success_and_recent_failure() -> None:
    script = ScriptBase()
    now = datetime.now(UTC)
    fresh = UrlState(
        url="https://example.com/page",
        url_id=1,
        last_success_at=now - timedelta(seconds=10),
        last_capture_id=8,
    )
    failed = UrlState(
        url="https://example.com/page",
        url_id=1,
        last_attempted_at=now - timedelta(seconds=10),
        last_capture_id=9,
        last_error_kind="timeout",
        consecutive_failures=2,
    )

    assert script.decide_capture(fresh.url, fresh, now=now).capture_id == 8
    failure_decision = script.decide_capture(failed.url, failed, now=now)
    assert failure_decision.capture_id == 9
    assert failure_decision.reason == "recent_failure_backoff"
    assert script.decide_capture(fresh.url, fresh, now=now, force=True).action == "fetch"


def test_default_resource_render_preserves_raw_binary_bytes(monkeypatch) -> None:
    engine, db = _db()
    body = b"\x89PNG\r\nexact-bytes"
    try:
        db.add(CrawlerScript(id=5, script_path="/tmp/script.py"))
        db.add(ArtifactFile(id=1, written_bytes=len(body)))
        db.flush()
        artifact = Artifact(
            file_id=1,
            offset=0,
            size_bytes=len(body),
            content_hash="a" * 32,
        )
        db.add(artifact)
        url = get_or_create_url(db, "https://example.com/image.png")
        db.flush()
        db.add(
            GetCapture(
                url_id=url.id,
                script_id=5,
                artifact_id=artifact.id,
                content_type_code=content_type_codes.get_or_create(db, "image/png"),
            )
        )
        db.commit()
        monkeypatch.setattr(
            "webarchiver.storage.factory.build_artifact_storage",
            lambda: SimpleNamespace(get_bytes=lambda _path: body),
        )

        result = ScriptBase().render_resource("https://example.com/image.png", db=db)

        assert result.body == body
        assert result.content_type == "image/png"
        assert result.mode == "raw"
    finally:
        db.close()
        engine.dispose()
