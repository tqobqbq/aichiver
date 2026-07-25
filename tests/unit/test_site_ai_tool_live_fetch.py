"""Unit tests for live-fetch exploration routes and knowledge updates."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import threading
from datetime import UTC, datetime
from ipaddress import ip_address
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import event
from sqlalchemy.orm import sessionmaker

from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.capture.base import CaptureResult
from webarchiver.db.enums import CaptureStatus, ScriptStatus, TriggerType
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    CrawlerScript,
    GetCapture,
    GetUrl,
    ReplayUrlkeyCaptureIndex,
)
from webarchiver.db.session import Base, build_session_factory
from webarchiver.site_ai import tool_live_fetch
from webarchiver.site_ai.mcp_meta import SiteAiMetaTools, dispatch_meta_tool
from webarchiver.site_ai.tool_live_fetch import (
    DIRECT_FETCH_ROUTE_ID,
    DEFAULT_LIVE_MAX_FETCHES,
    fetch_live_url,
    list_fetch_routes,
    live_explore_enabled,
    live_fetch_budget,
)
from webarchiver.site_ai.tool_queries_apex import (
    _SUMMARY_META_LIMIT,
    _SUMMARY_SCRIPT_BODY_LIMIT,
    _CaptureEvidenceParser,
    _capture_structure_summary,
)
from webarchiver.site_ai.tools import SiteAiToolContext, build_site_ai_tool_executor


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "webarchiver.capture.network_policy._resolve_host_addresses",
        lambda _host, _port: (ip_address("93.184.216.34"),),
    )
    engine, factory = build_session_factory(f"sqlite+pysqlite:///{tmp_path}/live.sqlite3")
    Base.metadata.create_all(engine)
    session = factory()
    session.add(CrawlerScript(id=0, script_path="baseline.py", status=ScriptStatus.ACTIVE, is_active=True))
    session.add(ApexDomain(id=1, apex_hostname="example.test"))
    session.commit()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _context(db, **kwargs):
    return SiteAiToolContext(
        db=db,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        **kwargs,
    )


def _enable_live(monkeypatch, *, budget: int | None = None, interval: str = "0"):
    monkeypatch.setenv(tool_live_fetch.LIVE_EXPLORE_ENV, "1")
    monkeypatch.setenv(tool_live_fetch.LIVE_MIN_INTERVAL_ENV, interval)
    monkeypatch.setenv("WEBARCHIVER_PROXY_POOL_ENABLED", "0")
    from webarchiver.settings import get_settings

    get_settings.cache_clear()
    if budget is not None:
        monkeypatch.setenv(tool_live_fetch.LIVE_MAX_FETCHES_ENV, str(budget))


def _fake_capture(url: str, **overrides) -> CaptureResult:
    values = {
        "request_url": url,
        "final_url": url,
        "status_code": 200,
        "content_type": "text/html; charset=utf-8",
        "html": "<html><head><title>Example Page</title></head><body>content body</body></html>",
        "raw_bytes": None,
    }
    values.update(overrides)
    return CaptureResult(**values)


def _store_passive_seed(db, url: str, *, html: str) -> GetCapture:
    from webarchiver.db.codebooks import content_type_codes
    from webarchiver.storage.shared import get_or_create_url, store_artifact

    url_row = get_or_create_url(db, url)
    artifact = store_artifact(db, html.encode("utf-8"), "text/html; charset=utf-8")
    captured_at = datetime.now(UTC)
    capture = GetCapture(
        url_id=url_row.id,
        script_id=0,
        artifact_id=artifact.id,
        trigger_type=TriggerType.SEED,
        status=CaptureStatus.COMPLETED,
        http_status=200,
        content_type_code=content_type_codes.get_or_create(
            db,
            "text/html; charset=utf-8",
        ),
        final_url=url,
        started_at=captured_at,
        finished_at=captured_at,
    )
    db.add(capture)
    db.flush()
    url_row.last_capture_id = capture.id
    url_row.last_http_status = 200
    url_row.last_success_at = captured_at
    db.commit()
    return capture


def _fetch(context, url: str, **arguments):
    payload = {"url": url, "route_id": DIRECT_FETCH_ROUTE_ID}
    payload.update(arguments)
    return fetch_live_url(context, payload)


def test_disabled_by_default(db, monkeypatch):
    monkeypatch.delenv(tool_live_fetch.LIVE_EXPLORE_ENV, raising=False)
    assert live_explore_enabled() is False
    result = fetch_live_url(_context(db), {"url": "https://example.test/a"})
    assert result == {"status": "error", "error": "live_exploration_disabled"}


def test_env_budget_parsing(monkeypatch):
    monkeypatch.delenv(tool_live_fetch.LIVE_MAX_FETCHES_ENV, raising=False)
    assert live_fetch_budget() == DEFAULT_LIVE_MAX_FETCHES
    monkeypatch.setenv(tool_live_fetch.LIVE_MAX_FETCHES_ENV, "7")
    assert live_fetch_budget() == 7
    monkeypatch.setenv(tool_live_fetch.LIVE_MAX_FETCHES_ENV, "junk")
    assert live_fetch_budget() == DEFAULT_LIVE_MAX_FETCHES
    monkeypatch.setenv(tool_live_fetch.LIVE_MAX_FETCHES_ENV, "-3")
    assert live_fetch_budget() == DEFAULT_LIVE_MAX_FETCHES


def test_cross_origin_urls_are_allowed_and_url_validation_remains(db, monkeypatch):
    _enable_live(monkeypatch)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _fake_capture(url),
    )
    result = _fetch(_context(db), "https://other.example/a")
    assert result["status"] == "ok"
    result = _fetch(_context(db), "ftp://example.test/a")
    assert result["error"] == "invalid_url"
    result = _fetch(_context(db), "https://example.test/a", transport="warp")
    assert result["error"] == "invalid_transport"


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/admin",
        "http://127.0.0.1/admin",
        "http://10.1.2.3/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/admin",
    ],
)
def test_live_fetch_blocks_non_public_targets_without_transport_or_echo(
    db,
    monkeypatch,
    url,
):
    _enable_live(monkeypatch)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda *_args, **_kwargs: pytest.fail("blocked target reached transport"),
    )

    result = _fetch(_context(db), url)

    assert result == {
        "status": "error",
        "error": "network_target_blocked",
        "reason": "non_public_target",
    }
    assert "secret" not in repr(result)
    assert db.query(GetCapture).count() == 0


def test_live_fetch_rejects_public_url_userinfo_without_echo(db, monkeypatch):
    _enable_live(monkeypatch)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda *_args, **_kwargs: pytest.fail("credential-bearing URL reached transport"),
    )

    result = _fetch(_context(db), "https://user:secret@8.8.8.8/path")

    assert result == {"status": "error", "error": "invalid_url"}
    assert "user" not in repr(result)
    assert "secret" not in repr(result)
    assert db.query(GetCapture).count() == 0


def test_live_fetch_blocks_hostname_resolving_to_private_address(db, monkeypatch):
    _enable_live(monkeypatch)
    monkeypatch.setattr(
        "webarchiver.capture.network_policy._resolve_host_addresses",
        lambda _host, _port: (ip_address("192.168.50.2"),),
    )
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda *_args, **_kwargs: pytest.fail("private DNS target reached transport"),
    )

    result = _fetch(_context(db), "https://public-looking.example/admin")

    assert result["error"] == "network_target_blocked"
    assert result["reason"] == "non_public_target"
    assert db.query(GetCapture).count() == 0


def test_live_fetch_rejects_private_final_url_before_persisting_body(db, monkeypatch):
    _enable_live(monkeypatch)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _fake_capture(
            url,
            final_url="http://169.254.169.254/latest/meta-data/",
            raw_bytes=b"must-not-be-stored",
        ),
    )

    result = _fetch(_context(db), "https://example.test/redirect")

    assert result == {
        "status": "error",
        "error": "network_target_blocked",
        "reason": "non_public_target",
    }
    assert db.query(GetCapture).count() == 0


def test_list_fetch_routes_exposes_direct_and_opaque_pool_choices(db, monkeypatch):
    _enable_live(monkeypatch)
    result = list_fetch_routes(_context(db))
    assert result["status"] == "ok"
    assert result["default_route_id"] == DIRECT_FETCH_ROUTE_ID
    assert result["recommended_route_id"] == DIRECT_FETCH_ROUTE_ID
    assert result["routes"][0] == {
        "route_id": DIRECT_FETCH_ROUTE_ID,
        "kind": "direct",
        "available": True,
        "availability": "unprobed",
        "observed_apex_success_count": 0,
    }
    assert "10808" not in repr(result)


def test_capture_structure_summary_exposes_compact_discovery_hints_without_secrets():
    html = """
    <html lang="ja"><head><title>Example</title>
      <link rel="canonical" href="/items/42">
      <meta name="description" content="reader summary">
      <meta name="accessToken" content="do-not-return">
    </head><body>
      <a href="/items/43">next</a>
      <img src="https://cdn.example.test/media/42.jpg">
      <script id="__NEXT_DATA__" type="application/json">
        {"page":"item","accessToken":"secret","itemId":"12345678"}
      </script>
      <script>window.endpoint="https://example.test/api/items.json?token=secret&amp;p=2";</script>
    </body></html>
    """

    result = _capture_structure_summary(html, base_url="https://example.test/list")

    assert result["title"] == "Example"
    assert result["canonical_url"] == "https://example.test/items/42"
    assert "https://example.test/items/43" in result["links"]
    assert result["media_urls"] == ["https://cdn.example.test/media/42.jpg"]
    assert "12345678" in result["numeric_identifier_samples"]
    serialized = repr(result)
    assert "do-not-return" not in serialized
    assert "token=secret" not in serialized
    assert "accessToken" not in repr(result["scripts"][0].get("json"))
    assert result["scripts"][0]["carrier_key"] == "__NEXT_DATA__"
    assert "itemId:string" in result["scripts"][0]["json"]["schema_paths"]


def test_capture_structure_summary_merges_embedded_api_urls_and_bounds_metadata():
    metadata = "".join(
        f'<meta name="property-{index}" content="value-{index}">'
        for index in range(_SUMMARY_META_LIMIT + 5)
    )
    html = (
        f"<html><head>{metadata}</head><body>"
        '<script>window.state = {"next":"https://example.test/api/items?page=2"};</script>'
        "</body></html>"
    )

    result = _capture_structure_summary(html, base_url="https://example.test/")

    assert len(result["meta"]) == _SUMMARY_META_LIMIT
    assert result["truncated"]["meta"] is True
    assert result["api_candidates"] == ["https://example.test/api/items?page=2"]


def test_capture_structure_summary_prioritizes_late_state_carrier_and_real_media():
    ordinary = "".join(
        f'<script src="/static/chunk-{index}.js"></script>'
        for index in range(20)
    )
    html = (
        "<html><head><title>Same title</title>"
        '<meta property="og:title" content="Same title">'
        '<meta name="twitter:title" content="Same title">'
        '<meta name="description" content="Same description">'
        '<meta property="og:description" content="Same description">'
        "</head><body>"
        f"{ordinary}"
        '<img src="/media/cover.jpg">'
        '<script id="__NEXT_DATA__" type="application/json">'
        '{"props":{"pageProps":{"items":[{"id":"42",'
        '"endpoint":"/ajax/items?page=2","image":"/media/42.jpg"}]}}}'
        "</script></body></html>"
    )

    result = _capture_structure_summary(html, base_url="https://example.test/list")

    carrier = result["scripts"][0]
    assert carrier["carrier_key"] == "__NEXT_DATA__"
    assert carrier["json"]["parse_status"] == "ok"
    assert "props.pageProps.items:array" in carrier["json"]["schema_paths"]
    assert "props.pageProps.items[].endpoint:string" in carrier["json"]["schema_paths"]
    assert "https://example.test/ajax/items?page=2" in result["api_candidates"]
    assert result["media_urls"] == ["https://example.test/media/cover.jpg"]
    assert all("chunk-" not in value for value in result["media_urls"])
    assert result["script_summary"] == {
        "total": 21,
        "returned": 7,
        "state_carrier_total": 1,
        "state_carrier_returned": 1,
        "ordinary_returned": 6,
    }
    assert result["truncated"]["scripts"] is True
    assert result["meta"] == {"description": "Same description"}
    assert result["meta_aliases"] == {
        "title": ["og:title", "twitter:title"],
        "description": ["og:description"],
    }


def test_capture_evidence_parser_tracks_script_chars_incrementally_and_caps_body():
    parser = _CaptureEvidenceParser()
    parser.feed("<script>")
    for _ in range(500):
        parser.feed("x" * 1_000)
    parser.feed("</script>")
    parser.close()

    assert parser.scripts[0]["chars"] == _SUMMARY_SCRIPT_BODY_LIMIT


def test_successful_http_fetch_stores_real_capture(db, monkeypatch):
    _enable_live(monkeypatch)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _fake_capture(url),
    )
    result = _fetch(_context(db), "https://example.test/page/1")
    assert result["status"] == "ok"
    assert result["stored_artifact"] is True
    assert result["title"] == "Example Page"
    assert result["budget"] == {
        "used": 1,
        "limit": DEFAULT_LIVE_MAX_FETCHES,
        "remaining": None,
    }
    assert "fetched_at" in result

    capture = db.query(GetCapture).one()
    assert capture.status == CaptureStatus.COMPLETED
    assert capture.http_status == 200
    assert capture.artifact_id == result["artifact_id"]
    assert capture.started_at is not None and capture.finished_at is not None
    url_row = db.query(GetUrl).one()
    assert url_row.last_capture_id == capture.id
    assert url_row.last_http_status == 200
    assert url_row.last_success_at is not None
    replay = db.query(ReplayUrlkeyCaptureIndex).one()
    assert replay.capture_kind == "get"
    assert replay.capture_id == capture.id
    assert replay.url_id == url_row.id
    assert tool_live_fetch.replay_urlkey_capture_index_is_persisted(
        db,
        capture_kind="get",
        capture_id=int(capture.id),
        expected_url_id=int(url_row.id),
        expected_url="https://example.test/page/1",
    )


def test_live_fetch_replay_upsert_failure_rolls_back_without_commit(db, monkeypatch):
    _enable_live(monkeypatch)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _fake_capture(url),
    )

    def fail_upsert(*_args, **_kwargs):
        raise tool_live_fetch.ReplayUrlkeyIndexPersistenceError("forced upsert failure")

    monkeypatch.setattr(tool_live_fetch, "upsert_replay_urlkey_capture_index", fail_upsert)
    commit = MagicMock(wraps=db.commit)
    rollback = MagicMock(wraps=db.rollback)
    monkeypatch.setattr(db, "commit", commit)
    monkeypatch.setattr(db, "rollback", rollback)

    with pytest.raises(
        tool_live_fetch.ReplayUrlkeyIndexPersistenceError,
        match="forced upsert failure",
    ):
        _fetch(_context(db), "https://example.test/upsert-fails")

    commit.assert_not_called()
    rollback.assert_called_once_with()
    assert db.query(GetCapture).count() == 0
    assert db.query(ReplayUrlkeyCaptureIndex).count() == 0
    assert db.query(GetUrl).count() == 0
    assert db.query(Artifact).count() == 0


def test_live_fetch_replay_verify_failure_rolls_back_without_commit(db, monkeypatch):
    _enable_live(monkeypatch)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _fake_capture(url),
    )
    monkeypatch.setattr(
        tool_live_fetch,
        "replay_urlkey_capture_index_is_persisted",
        lambda *_args, **_kwargs: False,
    )
    commit = MagicMock(wraps=db.commit)
    rollback = MagicMock(wraps=db.rollback)
    monkeypatch.setattr(db, "commit", commit)
    monkeypatch.setattr(db, "rollback", rollback)

    with pytest.raises(
        tool_live_fetch.ReplayUrlkeyIndexPersistenceError,
        match="missing its Replay identity",
    ):
        _fetch(_context(db), "https://example.test/verify-fails")

    commit.assert_not_called()
    rollback.assert_called_once_with()
    assert db.query(GetCapture).count() == 0
    assert db.query(ReplayUrlkeyCaptureIndex).count() == 0
    assert db.query(GetUrl).count() == 0
    assert db.query(Artifact).count() == 0


def test_live_fetch_does_not_trust_forged_replay_upsert_return(db, monkeypatch):
    _enable_live(monkeypatch)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _fake_capture(url),
    )
    forged = ReplayUrlkeyCaptureIndex(
        capture_kind="get",
        capture_id=999,
        urlkey_hash_prefix="0" * 16,
        urlkey="com,example)/forged",
        timestamp="19700101000000",
    )
    monkeypatch.setattr(
        tool_live_fetch,
        "upsert_replay_urlkey_capture_index",
        lambda *_args, **_kwargs: forged,
    )
    commit = MagicMock(wraps=db.commit)
    rollback = MagicMock(wraps=db.rollback)
    monkeypatch.setattr(db, "commit", commit)
    monkeypatch.setattr(db, "rollback", rollback)

    with pytest.raises(
        tool_live_fetch.ReplayUrlkeyIndexPersistenceError,
        match="missing its Replay identity",
    ):
        _fetch(_context(db), "https://example.test/forged-replay")

    commit.assert_not_called()
    rollback.assert_called_once_with()
    assert db.query(GetCapture).count() == 0
    assert db.query(ReplayUrlkeyCaptureIndex).count() == 0


def test_failed_fetch_stores_failed_capture_row(db, monkeypatch):
    _enable_live(monkeypatch)

    def boom(url, **_kwargs):
        raise TimeoutError("connect timeout")

    monkeypatch.setattr("webarchiver.capture.requests_capture.fetch_url", boom)
    result = _fetch(_context(db), "https://example.test/broken")
    assert result["status"] == "fetch_failed"
    assert "TimeoutError" in result["error"]
    capture = db.query(GetCapture).one()
    assert capture.status == CaptureStatus.FAILED
    assert capture.artifact_id is None
    url_row = db.query(GetUrl).one()
    assert url_row.consecutive_failures == 1
    assert url_row.last_error_kind is not None


def test_empty_success_response_stores_zero_byte_artifact_and_replay(db, monkeypatch):
    _enable_live(monkeypatch)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _fake_capture(
            url,
            status_code=204,
            content_type="application/octet-stream",
            html=None,
            raw_bytes=b"",
        ),
    )

    result = _fetch(_context(db), "https://example.test/empty")

    assert result["status"] == "ok"
    assert result["stored_artifact"] is True
    assert result["body_bytes"] == 0
    capture = db.get(GetCapture, result["capture_id"])
    artifact = db.get(Artifact, result["artifact_id"])
    url_row = db.get(GetUrl, result["url_id"])
    assert capture.status == CaptureStatus.COMPLETED
    assert capture.artifact_id == artifact.id
    assert artifact.size_bytes == 0
    assert url_row.last_capture_id == capture.id
    assert db.query(ReplayUrlkeyCaptureIndex).count() == 1


def test_budget_uses_the_durable_live_capture_ledger(db, monkeypatch):
    _enable_live(monkeypatch, budget=2)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _fake_capture(url),
    )
    context = _context(db)
    assert _fetch(context, "https://example.test/1")["status"] == "ok"
    assert _fetch(context, "https://example.test/2")["status"] == "ok"
    third = _fetch(context, "https://example.test/3")
    assert third["error"] == "live_fetch_budget_exhausted"
    assert third["budget"] == {"used": 2, "limit": 2, "remaining": 0}


def test_untracked_manual_capture_does_not_backfill_the_live_budget(db, monkeypatch):
    _enable_live(monkeypatch, budget=1)
    untracked = _store_passive_seed(
        db,
        "https://example.test/untracked",
        html="<html><body>untracked manual capture</body></html>",
    )
    untracked.trigger_type = TriggerType.MANUAL
    db.commit()
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _fake_capture(url),
    )

    first = _fetch(_context(db), "https://example.test/tracked")
    assert first["status"] == "ok"
    assert first["budget"] == {"used": 1, "limit": 1, "remaining": 0}
    assert _fetch(_context(db), "https://example.test/exhausted")["error"] == (
        "live_fetch_budget_exhausted"
    )


def test_optional_budget_counts_live_calls_not_passive_seed_rows(db, monkeypatch):
    _enable_live(monkeypatch, budget=1)
    _store_passive_seed(
        db,
        "https://example.test/seed",
        html="<html><body>passive</body></html>",
    )
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _fake_capture(url),
    )
    context = _context(db)
    first = _fetch(context, "https://example.test/live")
    assert first["status"] == "ok"
    assert first["budget"] == {"used": 1, "limit": 1, "remaining": 0}
    second = _fetch(context, "https://example.test/live-2")
    assert second["error"] == "live_fetch_budget_exhausted"


def test_refetch_supersedes_previous_capture_but_spends_budget(db, monkeypatch):
    """Re-fetching one URL keeps exactly one live capture visible (the newest
    rendered view wins for induction) while still consuming fetch budget."""
    _enable_live(monkeypatch, budget=3)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _fake_capture(url, html="<html><title>Raw</title><body>raw</body></html>"),
    )
    monkeypatch.setattr(
        "webarchiver.capture.playwright_capture.capture_with_playwright",
        lambda url, **kwargs: _fake_capture(url, html="<html><title>Rendered</title><body>dom</body></html>"),
    )
    context = _context(db)
    first = _fetch(context, "https://example.test/page")
    second = _fetch(context, "https://example.test/page", transport="browser")
    assert first["status"] == "ok" and second["status"] == "ok"
    assert second["superseded_previous_captures"] == 1

    live_rows = db.query(GetCapture).filter(GetCapture.is_deleted.is_(False)).all()
    assert [int(row.id) for row in live_rows] == [second["capture_id"]]
    replay_rows = db.query(ReplayUrlkeyCaptureIndex).all()
    assert [int(row.capture_id) for row in replay_rows] == [second["capture_id"]]
    assert second["budget"] == {"used": 2, "limit": 3, "remaining": 1}
    third = _fetch(context, "https://example.test/page")
    assert third["status"] == "ok"
    assert third["budget"] == {"used": 3, "limit": 3, "remaining": 0}
    exhausted = _fetch(context, "https://example.test/other")
    assert exhausted["error"] == "live_fetch_budget_exhausted"


def test_reuse_proof_blocks_pair_supersession_until_root_settlement(
    db,
    monkeypatch,
) -> None:
    from scripts.system.script_base import ScriptBase

    _enable_live(monkeypatch)
    url = "https://example.test/concurrent-reuse"
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda requested_url, **_kwargs: _fake_capture(requested_url),
    )
    first = _fetch(_context(db), url)
    old_capture_id = int(first["capture_id"])
    db.rollback()  # close the post-response budget read transaction

    engine = db.get_bind()
    Session = sessionmaker(bind=engine, future=True)
    refresh_write_attempted = threading.Event()
    refresh_finished = threading.Event()
    refresh_thread_id: list[int] = []

    def observe_refresh_write(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        if (
            refresh_thread_id
            and threading.get_ident() == refresh_thread_id[0]
            and statement.lstrip().upper().startswith(
                ("BEGIN IMMEDIATE", "INSERT", "UPDATE", "DELETE")
            )
        ):
            refresh_write_attempted.set()

    def refresh() -> dict[str, object]:
        refresh_thread_id.append(threading.get_ident())
        try:
            with Session() as refresh_db:
                return _fetch(_context(refresh_db), url)
        finally:
            refresh_finished.set()

    decision = SimpleNamespace(
        capture_id=old_capture_id,
        action="reuse",
        reason="fresh",
    )
    module = SimpleNamespace(
        __file__="/tmp/concurrent-reuse.py",
        capture_url=lambda *, script_id, **_kwargs: (
            ScriptBase()._record_reused_capture(script_id, decision)
        ),
    )
    service = ScriptExecutionService(load_script_module_fn=lambda _path: module)
    future_holder = []
    blocked_before_settlement: list[bool] = []

    from webarchiver.application import script_execution as script_execution_module

    commit_runtime_unit_of_work = (
        script_execution_module.commit_runtime_unit_of_work
    )

    def settle_after_observing_blocked_refresh(settlement_db, runtime, **kwargs):
        future_holder.append(executor.submit(refresh))
        assert refresh_write_attempted.wait(2)
        blocked_before_settlement.append(not refresh_finished.wait(0.2))
        return commit_runtime_unit_of_work(settlement_db, runtime, **kwargs)

    monkeypatch.setattr(
        script_execution_module,
        "commit_runtime_unit_of_work",
        settle_after_observing_blocked_refresh,
    )

    event.listen(engine, "before_cursor_execute", observe_refresh_write)
    try:
        with Session() as proof_db, ThreadPoolExecutor(max_workers=1) as executor:
            result = service.execute_with_script(
                proof_db,
                url=url,
                script_id=0,
                script_path=module.__file__,
            )
            refreshed = future_holder[0].result(timeout=5)
    finally:
        event.remove(engine, "before_cursor_execute", observe_refresh_write)

    assert blocked_before_settlement == [True]
    assert result.capture_id == old_capture_id
    assert result.result["reused"] is True
    assert refreshed["status"] == "ok"
    assert refreshed["superseded_previous_captures"] == 1
    new_capture_id = int(refreshed["capture_id"])

    with Session() as verify:
        captures = verify.query(GetCapture).order_by(GetCapture.id.asc()).all()
        assert [(int(row.id), bool(row.is_deleted)) for row in captures] == [
            (old_capture_id, True),
            (new_capture_id, False),
        ]
        assert [
            int(row.capture_id)
            for row in verify.query(ReplayUrlkeyCaptureIndex).all()
        ] == [new_capture_id]
        assert verify.get(GetUrl, int(refreshed["url_id"])).last_capture_id == (
            new_capture_id
        )


def test_failed_refetch_preserves_last_successful_live_evidence(db, monkeypatch):
    _enable_live(monkeypatch)
    attempts = iter(("success", "failure"))

    def fake_fetch(url, **_kwargs):
        if next(attempts) == "failure":
            raise TimeoutError("refresh failed")
        return _fake_capture(url, html="<html><body>last good</body></html>")

    monkeypatch.setattr("webarchiver.capture.requests_capture.fetch_url", fake_fetch)
    context = _context(db)
    first = _fetch(context, "https://example.test/page")
    failed = _fetch(context, "https://example.test/page")
    assert first["status"] == "ok"
    assert failed["status"] == "fetch_failed"
    assert "superseded_previous_captures" not in failed

    rows = db.query(GetCapture).order_by(GetCapture.id.asc()).all()
    assert len(rows) == 2
    assert rows[0].is_deleted is False
    assert rows[0].status == CaptureStatus.COMPLETED
    assert rows[1].status == CaptureStatus.FAILED
    url_row = db.query(GetUrl).filter(GetUrl.original_url == "https://example.test/page").one()
    assert url_row.last_capture_id == first["capture_id"]


def test_refetch_refuses_to_supersede_capture_missing_replay(db, monkeypatch):
    _enable_live(monkeypatch)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _fake_capture(url),
    )
    context = _context(db)
    first = _fetch(context, "https://example.test/page")
    db.query(ReplayUrlkeyCaptureIndex).filter(
        ReplayUrlkeyCaptureIndex.capture_id == first["capture_id"]
    ).delete(synchronize_session=False)
    db.commit()

    with pytest.raises(
        tool_live_fetch.ReplayUrlkeyIndexPersistenceError,
        match="incomplete Replay identity set",
    ):
        _fetch(context, "https://example.test/page")

    captures = db.query(GetCapture).all()
    assert [int(row.id) for row in captures] == [first["capture_id"]]
    assert captures[0].is_deleted is False
    url_row = db.query(GetUrl).filter(GetUrl.original_url == "https://example.test/page").one()
    assert url_row.last_capture_id == first["capture_id"]

    from webarchiver.storage.factory import build_artifact_storage
    from webarchiver.site_ai.tools import write_capture_candidates

    write_context = SiteAiToolContext(
        db=db,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        storage=build_artifact_storage(),
    )
    assert write_capture_candidates(write_context, limit=10) == [
        {
            "capture_id": first["capture_id"],
            "url": "https://example.test/page",
        }
    ]


def test_passive_seed_and_latest_live_capture_share_one_evidence_chain(
    db,
    monkeypatch,
):
    _enable_live(monkeypatch)
    untouched = _store_passive_seed(
        db,
        "https://example.test/untouched",
        html="<html><body>passive untouched</body></html>",
    )
    replaced = _store_passive_seed(
        db,
        "https://example.test/refreshed",
        html="<html><body>passive old</body></html>",
    )

    def fake_fetch(url, **_kwargs):
        if "api.other.test" in url:
            return _fake_capture(
                url,
                content_type="application/json; charset=utf-8",
                html='{"items": [1]}',
            )
        return _fake_capture(url, html="<html><body>live newest</body></html>")

    monkeypatch.setattr("webarchiver.capture.requests_capture.fetch_url", fake_fetch)
    context = _context(db)
    refreshed = _fetch(context, "https://example.test/refreshed")
    external = _fetch(context, "https://api.other.test/items?page=1")
    assert refreshed["status"] == external["status"] == "ok"
    db.refresh(replaced)
    assert replaced.is_deleted is False

    from webarchiver.storage.factory import build_artifact_storage
    from webarchiver.site_ai.tools import write_capture_candidates

    write_context = SiteAiToolContext(
        db=db,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        storage=build_artifact_storage(),
    )
    candidates = write_capture_candidates(write_context, limit=10)
    assert [item["capture_id"] for item in candidates] == [
        refreshed["capture_id"],
        int(untouched.id),
    ]

def test_browser_transport_uses_playwright(db, monkeypatch):
    _enable_live(monkeypatch)
    seen = {}

    def fake_browser(url, *, storage_state=None, proxy=None, user_agent=None, fallback_to_requests=True, **kwargs):
        seen["url"] = url
        seen["fallback"] = fallback_to_requests
        seen["ignore_capture_proxy"] = kwargs.get("ignore_capture_proxy")
        seen["url_validator"] = kwargs.get("url_validator")
        return _fake_capture(url, html="<html><title>Rendered</title><body>dom</body></html>")

    monkeypatch.setattr("webarchiver.capture.playwright_capture.capture_with_playwright", fake_browser)
    result = _fetch(_context(db), "https://example.test/app", transport="browser")
    assert result["status"] == "ok"
    assert seen == {
        "url": "https://example.test/app",
        "fallback": False,
        "ignore_capture_proxy": True,
        "url_validator": tool_live_fetch.require_public_http_url,
    }


def test_playwright_transport_name_is_rejected(db, monkeypatch):
    _enable_live(monkeypatch)
    result = _fetch(
        _context(db),
        "https://example.test/app",
        transport="playwright",
    )

    assert result == {
        "status": "error",
        "error": "invalid_transport",
        "transport": "playwright",
    }


def test_direct_route_ignores_environment_proxy(db, monkeypatch):
    _enable_live(monkeypatch)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:10808")
    seen = {}

    def fake_fetch(url, **kwargs):
        seen.update(kwargs)
        return _fake_capture(url)

    monkeypatch.setattr("webarchiver.capture.requests_capture.fetch_url", fake_fetch)
    assert _fetch(_context(db), "https://example.test/p")["status"] == "ok"
    assert seen.pop("url_validator") is tool_live_fetch.require_public_http_url
    assert seen == {
        "proxy": None,
        "trust_env": False,
        "ignore_capture_proxy": True,
    }


def test_update_notes_round_trip(db, tmp_path, monkeypatch):
    monkeypatch.setenv("WEBARCHIVER_SCRIPTS_ROOT", str(tmp_path / "scripts"))
    from webarchiver.settings import get_settings

    get_settings.cache_clear()
    executor = build_site_ai_tool_executor(_context(db))
    content = "# Site generation lessons\n- SPA content often lives in embedded JSON."
    path = "candidate/principles/embedded-state.md"
    written = executor("update_notes", {"path": path, "content": content})
    assert written["status"] == "ok"
    assert written["bytes"] == len(content.encode("utf-8"))
    assert written["sha256"] == hashlib.sha256(content.encode("utf-8")).hexdigest()
    assert written["path"] == path

    read_back = executor("read_notes", {})
    assert "knowledge_index" in read_back
    assert executor("read_knowledge", {"path": path})["content"] == content

    apex = db.get(ApexDomain, 1)
    assert apex is not None
    apex.notes_json = {"site_ai_subject_term": "private-theme-term"}
    db.commit()
    rejected = executor(
        "update_notes",
        {
            "path": "candidate/site-types/search/content.md",
            "content": "Search private-theme-term through a literal current-site topic.",
        },
    )
    assert rejected["error"] == "candidate_knowledge_noise"
    assert rejected["issues"] == ["current_site_term"]

    too_large = executor(
        "update_notes",
        {"path": "candidate/principles/large.md", "content": "x" * 4001},
    )
    assert too_large["status"] == "ok"
    empty = executor("update_notes", {"content": "  "})
    assert empty["error"] == "content_required"
    missing_path = executor("update_notes", {"content": content})
    assert missing_path["error"] == "path_required"
    get_settings.cache_clear()


def test_build_mcp_live_fetch_dispatch_is_gated_by_env(db, monkeypatch):
    monkeypatch.delenv(tool_live_fetch.LIVE_EXPLORE_ENV, raising=False)
    meta = SiteAiMetaTools(_context(db))
    names = [item["name"] for item in meta.mcp_tool_definitions()]
    assert names[0] == "inspect_apex_evidence"
    assert "fetch_live_url" in names
    fetch_definition = next(
        item for item in meta.mcp_tool_definitions() if item["name"] == "fetch_live_url"
    )
    assert fetch_definition["inputSchema"]["properties"]["transport"]["enum"] == [
        "http",
        "browser",
    ]
    assert dispatch_meta_tool(meta, "fetch_live_url", {"url": "https://example.test/x"}) == {
        "status": "error",
        "error": "live_exploration_disabled",
        "tool": "fetch_live_url",
    }

    monkeypatch.setenv(tool_live_fetch.LIVE_EXPLORE_ENV, "1")
    names = [item["name"] for item in meta.mcp_tool_definitions()]
    assert names[0] == "inspect_apex_evidence"
    for tool in (
        "list_fetch_routes",
        "fetch_live_url",
        "update_notes",
        "read_notes",
        "list_knowledge",
        "read_knowledge",
        "fetch_capture_summary",
        "fetch_artifact_content",
    ):
        assert tool in names


def test_live_capture_feeds_build_candidates(db, monkeypatch):
    """A live-stored HTML capture must satisfy the build induction loader."""
    _enable_live(monkeypatch)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _fake_capture(url),
    )
    from webarchiver.storage.factory import build_artifact_storage
    from webarchiver.site_ai.tools import write_capture_candidates

    context = _context(db)
    first = _fetch(context, "https://example.test/a")
    second = _fetch(context, "https://example.test/b")
    assert first["status"] == "ok" and second["status"] == "ok"

    write_context = SiteAiToolContext(
        db=db,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        storage=build_artifact_storage(),
    )
    candidates = write_capture_candidates(write_context, limit=10)
    assert [item["capture_id"] for item in candidates] == [
        second["capture_id"],
        first["capture_id"],
    ]


def test_build_candidates_prioritize_latest_live_html_beyond_first_thirty(
    db,
    monkeypatch,
):
    _enable_live(monkeypatch)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _fake_capture(url),
    )
    context = _context(db)
    capture_ids = [
        _fetch(context, f"https://example.test/live/{index}")["capture_id"]
        for index in range(35)
    ]

    from webarchiver.storage.factory import build_artifact_storage
    from webarchiver.site_ai.tools import write_capture_candidates

    write_context = SiteAiToolContext(
        db=db,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        storage=build_artifact_storage(),
    )
    candidates = write_capture_candidates(write_context, limit=10)
    assert [item["capture_id"] for item in candidates] == list(
        reversed(capture_ids[-10:])
    )
