"""Unit tests for the bounded live-fetch exploration tool and notes update."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from webarchiver.capture.base import CaptureResult
from webarchiver.db.enums import CaptureStatus, ScriptStatus
from webarchiver.db.models import ApexDomain, CrawlerScript, GetCapture, GetUrl
from webarchiver.db.session import Base, build_session_factory
from webarchiver.site_ai import tool_live_fetch
from webarchiver.site_ai.mcp_meta import SiteAiMetaTools, dispatch_meta_tool
from webarchiver.site_ai.tool_live_fetch import (
    DEFAULT_LIVE_MAX_FETCHES,
    fetch_live_url,
    live_explore_enabled,
    live_fetch_budget,
)
from webarchiver.site_ai.tools import SiteAiToolContext, build_site_ai_tool_executor


@pytest.fixture()
def db(tmp_path):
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
        phase="select",
        **kwargs,
    )


def _enable_live(monkeypatch, *, budget: int | None = None, interval: str = "0"):
    monkeypatch.setenv(tool_live_fetch.LIVE_EXPLORE_ENV, "1")
    monkeypatch.setenv(tool_live_fetch.LIVE_MIN_INTERVAL_ENV, interval)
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


def test_rejects_url_outside_apex(db, monkeypatch):
    _enable_live(monkeypatch)
    result = fetch_live_url(_context(db), {"url": "https://other.example/a"})
    assert result["error"] == "url_outside_apex"
    result = fetch_live_url(_context(db), {"url": "ftp://example.test/a"})
    assert result["error"] == "invalid_url"
    result = fetch_live_url(_context(db), {"url": "https://example.test/a", "transport": "warp"})
    assert result["error"] == "invalid_transport"


def test_successful_http_fetch_stores_real_capture(db, monkeypatch):
    _enable_live(monkeypatch)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, proxy=None: _fake_capture(url),
    )
    result = fetch_live_url(_context(db), {"url": "https://example.test/page/1"})
    assert result["status"] == "ok"
    assert result["stored_artifact"] is True
    assert result["title"] == "Example Page"
    assert result["budget"] == {"used": 1, "limit": DEFAULT_LIVE_MAX_FETCHES}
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


def test_failed_fetch_stores_failed_capture_row(db, monkeypatch):
    _enable_live(monkeypatch)

    def boom(url, proxy=None):
        raise TimeoutError("connect timeout")

    monkeypatch.setattr("webarchiver.capture.requests_capture.fetch_url", boom)
    result = fetch_live_url(_context(db), {"url": "https://example.test/broken"})
    assert result["status"] == "fetch_failed"
    assert "TimeoutError" in result["error"]
    capture = db.query(GetCapture).one()
    assert capture.status == CaptureStatus.FAILED
    assert capture.artifact_id is None
    url_row = db.query(GetUrl).one()
    assert url_row.consecutive_failures == 1
    assert url_row.last_error_kind is not None


def test_budget_counts_database_rows_not_process_state(db, monkeypatch):
    _enable_live(monkeypatch, budget=2)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, proxy=None: _fake_capture(url),
    )
    context = _context(db)
    assert fetch_live_url(context, {"url": "https://example.test/1"})["status"] == "ok"
    assert fetch_live_url(context, {"url": "https://example.test/2"})["status"] == "ok"
    third = fetch_live_url(context, {"url": "https://example.test/3"})
    assert third["error"] == "live_fetch_budget_exhausted"
    assert third["budget"] == {"used": 2, "limit": 2}


def test_refetch_supersedes_previous_capture_but_spends_budget(db, monkeypatch):
    """Re-fetching one URL keeps exactly one live capture visible (the newest
    rendered view wins for induction) while still consuming fetch budget."""
    _enable_live(monkeypatch, budget=3)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, proxy=None: _fake_capture(url, html="<html><title>Raw</title><body>raw</body></html>"),
    )
    monkeypatch.setattr(
        "webarchiver.capture.playwright_capture.capture_with_playwright",
        lambda url, **kwargs: _fake_capture(url, html="<html><title>Rendered</title><body>dom</body></html>"),
    )
    context = _context(db)
    first = fetch_live_url(context, {"url": "https://example.test/page"})
    second = fetch_live_url(context, {"url": "https://example.test/page", "transport": "browser"})
    assert first["status"] == "ok" and second["status"] == "ok"
    assert second["superseded_previous_captures"] == 1

    live_rows = db.query(GetCapture).filter(GetCapture.is_deleted.is_(False)).all()
    assert [int(row.id) for row in live_rows] == [second["capture_id"]]
    assert second["budget"] == {"used": 2, "limit": 3}
    third = fetch_live_url(context, {"url": "https://example.test/page"})
    assert third["status"] == "ok"
    assert third["budget"] == {"used": 3, "limit": 3}
    exhausted = fetch_live_url(context, {"url": "https://example.test/other"})
    assert exhausted["error"] == "live_fetch_budget_exhausted"


def test_browser_transport_uses_playwright(db, monkeypatch):
    _enable_live(monkeypatch)
    seen = {}

    def fake_browser(url, *, storage_state=None, proxy=None, user_agent=None, fallback_to_requests=True):
        seen["url"] = url
        seen["fallback"] = fallback_to_requests
        return _fake_capture(url, html="<html><title>Rendered</title><body>dom</body></html>")

    monkeypatch.setattr("webarchiver.capture.playwright_capture.capture_with_playwright", fake_browser)
    result = fetch_live_url(_context(db), {"url": "https://example.test/app", "transport": "browser"})
    assert result["status"] == "ok"
    assert seen == {"url": "https://example.test/app", "fallback": False}


def test_proxy_read_from_environment(db, monkeypatch):
    _enable_live(monkeypatch)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:20171")
    seen = {}

    def fake_fetch(url, proxy=None):
        seen["proxy"] = proxy
        return _fake_capture(url)

    monkeypatch.setattr("webarchiver.capture.requests_capture.fetch_url", fake_fetch)
    assert fetch_live_url(_context(db), {"url": "https://example.test/p"})["status"] == "ok"
    assert seen["proxy"] == "http://127.0.0.1:20171"


def test_update_notes_round_trip(db, tmp_path, monkeypatch):
    monkeypatch.setenv("WEBARCHIVER_SCRIPTS_ROOT", str(tmp_path / "scripts"))
    from webarchiver.settings import get_settings

    get_settings.cache_clear()
    executor = build_site_ai_tool_executor(_context(db))
    content = "# Site generation lessons\n- SPA content often lives in embedded JSON."
    written = executor("update_notes", {"content": content})
    assert written["status"] == "ok"
    assert written["bytes"] == len(content.encode("utf-8"))
    assert written["sha256"] == hashlib.sha256(content.encode("utf-8")).hexdigest()
    assert Path(written["path"]).read_text(encoding="utf-8") == content

    read_back = executor("read_notes", {})
    assert read_back["global_assets"]["global_notes"] == content

    too_large = executor("update_notes", {"content": "x" * 4001})
    assert too_large["error"] == "content_too_large"
    empty = executor("update_notes", {"content": "  "})
    assert empty["error"] == "content_required"
    get_settings.cache_clear()


def test_select_phase_mcp_definitions_gated_by_env(db, monkeypatch):
    monkeypatch.delenv(tool_live_fetch.LIVE_EXPLORE_ENV, raising=False)
    meta = SiteAiMetaTools(_context(db))
    names = [item["name"] for item in meta.mcp_tool_definitions()]
    assert "fetch_live_url" not in names
    assert dispatch_meta_tool(meta, "fetch_live_url", {"url": "https://example.test/x"}) == {
        "status": "error",
        "error": "live_exploration_disabled",
        "tool": "fetch_live_url",
    }

    monkeypatch.setenv(tool_live_fetch.LIVE_EXPLORE_ENV, "1")
    names = [item["name"] for item in meta.mcp_tool_definitions()]
    assert names[0] == "inspect_select_evidence"
    for tool in ("fetch_live_url", "update_notes", "read_notes", "fetch_capture_summary", "fetch_artifact_content"):
        assert tool in names


def test_live_capture_feeds_write_candidates(db, monkeypatch):
    """A live-stored HTML capture must satisfy the write-phase induction loader."""
    _enable_live(monkeypatch)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, proxy=None: _fake_capture(url),
    )
    from webarchiver.storage.factory import build_artifact_storage
    from webarchiver.site_ai.tools import write_capture_candidates

    context = _context(db)
    first = fetch_live_url(context, {"url": "https://example.test/a"})
    second = fetch_live_url(context, {"url": "https://example.test/b"})
    assert first["status"] == "ok" and second["status"] == "ok"

    write_context = SiteAiToolContext(
        db=db,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="write",
        storage=build_artifact_storage(),
    )
    candidates = write_capture_candidates(write_context, limit=10)
    assert [item["capture_id"] for item in candidates] == [
        first["capture_id"],
        second["capture_id"],
    ]


def test_exploration_bootstrap_compacts_json_endpoints(db, monkeypatch, tmp_path):
    """The author-brief exploration section carries decoded, path-deduplicated
    JSON API endpoints (not capture rows) and clamps to a hard byte budget."""
    _enable_live(monkeypatch)
    monkeypatch.setenv("WEBARCHIVER_SCRIPTS_ROOT", str(tmp_path / "scripts"))
    from webarchiver.settings import get_settings

    get_settings.cache_clear()

    def fake_fetch(url, proxy=None):
        content_type = (
            "application/json; charset=utf-8" if "/ajax/" in url else "text/html; charset=utf-8"
        )
        return _fake_capture(url, content_type=content_type)

    monkeypatch.setattr("webarchiver.capture.requests_capture.fetch_url", fake_fetch)
    context = _context(db)
    for url in (
        "https://example.test/tags/%E3%83%9E%E3%83%AA%E3%82%A2/novels",
        "https://example.test/ajax/search/novels/%E3%83%9E%E3%83%AA%E3%82%A2?p=1",
        "https://example.test/ajax/search/novels/%E3%83%9E%E3%83%AA%E3%82%A2?p=2",
        "https://example.test/ajax/search/manga/%E3%83%9E%E3%83%AA%E3%82%A2?p=1",
    ):
        assert fetch_live_url(context, {"url": url})["status"] == "ok"
    executor = build_site_ai_tool_executor(context)
    assert executor("update_notes", {"content": "- lesson: " + "x" * 1600})["status"] == "ok"

    from webarchiver.db.models import ApexDomain
    from webarchiver.site_ai.agent_generation import (
        _author_brief_exploration,
        _bootstrap_json,
        _exploration_write_bootstrap,
    )

    apex = db.query(ApexDomain).filter(ApexDomain.id == 1).one()
    exploration = _exploration_write_bootstrap(db, apex=apex)
    assert exploration is not None
    endpoints = exploration["api_endpoints"]
    # Same path with different query dedupes; HTML pages never appear; URLs decode.
    assert endpoints == [
        "https://example.test/ajax/search/novels/マリア?p=1",
        "https://example.test/ajax/search/manga/マリア?p=1",
    ]
    assert exploration["notes"].startswith("- lesson:")

    brief = _author_brief_exploration(exploration)
    assert brief is not None
    assert brief["api_endpoints"] == endpoints
    assert len(_bootstrap_json(brief)) <= 1200
    assert len(brief["notes"]) < len(exploration["notes"])
    assert _author_brief_exploration(None) is None
    assert _author_brief_exploration({}) is None
    get_settings.cache_clear()
