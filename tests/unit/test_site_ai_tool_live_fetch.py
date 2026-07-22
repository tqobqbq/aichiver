"""Unit tests for live-fetch exploration routes and knowledge updates."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from webarchiver.capture.base import CaptureResult
from webarchiver.db.enums import CaptureStatus, ScriptStatus, TriggerType
from webarchiver.db.models import ApexDomain, CrawlerScript, GetCapture, GetUrl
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
    assert "20171" not in repr(result)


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


def test_budget_counts_database_rows_not_process_state(db, monkeypatch):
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
    assert third["budget"] == {"used": 2, "limit": 2}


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
    assert first["budget"] == {"used": 1, "limit": 1}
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
    assert second["budget"] == {"used": 2, "limit": 3}
    third = _fetch(context, "https://example.test/page")
    assert third["status"] == "ok"
    assert third["budget"] == {"used": 3, "limit": 3}
    exhausted = _fetch(context, "https://example.test/other")
    assert exhausted["error"] == "live_fetch_budget_exhausted"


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

    from webarchiver.storage.factory import build_artifact_storage
    from webarchiver.site_ai.tools import write_capture_candidates

    write_context = SiteAiToolContext(
        db=db,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="write",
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
    from webarchiver.site_ai.agent_generation import _exploration_write_bootstrap
    from webarchiver.site_ai.tools import write_capture_candidates

    write_context = SiteAiToolContext(
        db=db,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="write",
        storage=build_artifact_storage(),
    )
    candidates = write_capture_candidates(write_context, limit=10)
    assert [item["capture_id"] for item in candidates] == [
        refreshed["capture_id"],
        int(untouched.id),
    ]

    apex = db.query(ApexDomain).filter(ApexDomain.id == 1).one()
    dossier = _exploration_write_bootstrap(db, apex=apex)
    assert dossier is not None
    # One latest successful row per URL: untouched passive seed, refreshed
    # live row (not its older seed), and the tracked cross-origin API row.
    assert dossier["capture_summary"]["capture_count"] == 3
    assert dossier["capture_summary"]["sampled_capture_count"] == 3
    assert dossier["capture_summary"]["sampled_content_types"] == {
        "text/html": 2,
        "application/json": 1,
    }
    assert dossier["api_endpoints"] == [
        "https://api.other.test/items?page=1"
    ]


def test_browser_transport_uses_playwright(db, monkeypatch):
    _enable_live(monkeypatch)
    seen = {}

    def fake_browser(url, *, storage_state=None, proxy=None, user_agent=None, fallback_to_requests=True, **kwargs):
        seen["url"] = url
        seen["fallback"] = fallback_to_requests
        seen["ignore_capture_proxy"] = kwargs.get("ignore_capture_proxy")
        return _fake_capture(url, html="<html><title>Rendered</title><body>dom</body></html>")

    monkeypatch.setattr("webarchiver.capture.playwright_capture.capture_with_playwright", fake_browser)
    result = _fetch(_context(db), "https://example.test/app", transport="browser")
    assert result["status"] == "ok"
    assert seen == {
        "url": "https://example.test/app",
        "fallback": False,
        "ignore_capture_proxy": True,
    }


def test_playwright_transport_alias_uses_browser_and_returns_canonical_name(
    db,
    monkeypatch,
):
    _enable_live(monkeypatch)
    seen = {}

    def fake_browser(url, **kwargs):
        seen.update(url=url, fallback=kwargs.get("fallback_to_requests"))
        return _fake_capture(url)

    monkeypatch.setattr(
        "webarchiver.capture.playwright_capture.capture_with_playwright",
        fake_browser,
    )
    result = _fetch(
        _context(db),
        "https://example.test/app",
        transport="playwright",
    )

    assert result["status"] == "ok"
    assert result["transport"] == "browser"
    assert seen == {
        "url": "https://example.test/app",
        "fallback": False,
    }


def test_direct_route_ignores_environment_proxy(db, monkeypatch):
    _enable_live(monkeypatch)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:20171")
    seen = {}

    def fake_fetch(url, **kwargs):
        seen.update(kwargs)
        return _fake_capture(url)

    monkeypatch.setattr("webarchiver.capture.requests_capture.fetch_url", fake_fetch)
    assert _fetch(_context(db), "https://example.test/p")["status"] == "ok"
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
    written = executor("update_notes", {"content": content})
    assert written["status"] == "ok"
    assert written["bytes"] == len(content.encode("utf-8"))
    assert written["sha256"] == hashlib.sha256(content.encode("utf-8")).hexdigest()
    assert written["path"] == "candidate/general.md"

    read_back = executor("read_notes", {})
    assert "knowledge_index" in read_back
    assert executor("read_knowledge", {"path": "candidate/general.md"})["content"] == content

    too_large = executor("update_notes", {"path": "candidate/large.md", "content": "x" * 4001})
    assert too_large["status"] == "ok"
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


def test_live_capture_feeds_write_candidates(db, monkeypatch):
    """A live-stored HTML capture must satisfy the write-phase induction loader."""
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
        phase="write",
        storage=build_artifact_storage(),
    )
    candidates = write_capture_candidates(write_context, limit=10)
    assert [item["capture_id"] for item in candidates] == [
        second["capture_id"],
        first["capture_id"],
    ]


def test_write_candidates_prioritize_latest_live_html_beyond_first_thirty(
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
        phase="write",
        storage=build_artifact_storage(),
    )
    candidates = write_capture_candidates(write_context, limit=10)
    assert [item["capture_id"] for item in candidates] == list(
        reversed(capture_ids[-10:])
    )


def test_exploration_bootstrap_preserves_structured_dossier_within_budget(
    db,
    monkeypatch,
    tmp_path,
):
    """AUTHOR keeps API, capture, timestamp, media, and note signals without
    allowing long multi-byte evidence to overrun its prompt sub-budget."""
    _enable_live(monkeypatch)
    monkeypatch.setenv("WEBARCHIVER_SCRIPTS_ROOT", str(tmp_path / "scripts"))
    from webarchiver.settings import get_settings

    get_settings.cache_clear()

    def fake_fetch(url, **_kwargs):
        if url.endswith(".jpg"):
            return _fake_capture(
                url,
                content_type="image/jpeg",
                html=None,
                raw_bytes=b"jpeg-binary",
            )
        content_type = "application/json; charset=utf-8" if "/ajax/" in url else "text/html; charset=utf-8"
        return _fake_capture(url, content_type=content_type)

    monkeypatch.setattr("webarchiver.capture.requests_capture.fetch_url", fake_fetch)
    context = _context(db)
    for url in (
        "https://example.test/tags/%E3%83%9E%E3%83%AA%E3%82%A2/novels",
        "https://example.test/ajax/search/novels/%E3%83%9E%E3%83%AA%E3%82%A2?p=1",
        "https://example.test/ajax/search/novels/%E3%83%9E%E3%83%AA%E3%82%A2?p=2",
        "https://example.test/ajax/search/manga/%E3%83%9E%E3%83%AA%E3%82%A2?p=1",
        # Same path on another API origin is a distinct endpoint shape.
        "https://api.other.test/ajax/search/novels/%E3%83%9E%E3%83%AA%E3%82%A2?p=1",
        "https://cdn.example.test/media/work-1.jpg",
    ):
        assert _fetch(context, url)["status"] == "ok"
    executor = build_site_ai_tool_executor(context)
    assert executor("read_notes", {})["status"] == "ok"
    assert executor("update_notes", {"content": "- lesson: " + "x" * 1600})["status"] == "ok"

    from webarchiver.db.models import ApexDomain
    from webarchiver.site_ai.agent_generation import (
        _author_brief_exploration,
        _bootstrap_json,
        _exploration_write_bootstrap,
    )

    apex = db.query(ApexDomain).filter(ApexDomain.id == 1).one()
    apex.notes_json = {
        **dict(apex.notes_json or {}),
        "site_ai_subject_term": "マリア",
    }
    db.flush()
    exploration = _exploration_write_bootstrap(db, apex=apex)
    assert exploration is not None
    endpoints = exploration["api_endpoints"]
    # Same path with different query dedupes to the newest capture; HTML pages
    # never appear; URLs decode; another origin remains distinct.
    assert endpoints == [
        "https://api.other.test/ajax/search/novels/マリア?p=1",
        "https://example.test/ajax/search/manga/マリア?p=1",
        "https://example.test/ajax/search/novels/マリア?p=2",
    ]
    summary = exploration["capture_summary"]
    assert summary["capture_count"] == 6
    assert summary["sampled_capture_count"] == 6
    assert summary["captures_truncated"] is False
    assert summary["sampled_content_types"] == {
        "application/json": 4,
        "text/html": 1,
        "image/jpeg": 1,
    }
    assert summary["sampled_api_count"] == 4
    assert summary["sampled_media_count"] == 1
    assert summary["sampled_stored_bytes"] > 0
    assert summary["first_fetched_at"]
    assert summary["last_fetched_at"]
    assert exploration["media_examples"] == [
        {
            "url": "https://cdn.example.test/media/work-1.jpg",
            "content_type": "image/jpeg",
            "size_bytes": len(b"jpeg-binary"),
        }
    ]
    assert exploration["notes"].startswith("[candidate/general.md]")
    assert "lesson:" in exploration["notes"]
    assert exploration["subject_term"] == "マリア"

    brief = _author_brief_exploration(exploration)
    assert brief is not None
    assert brief["api_endpoints"]
    assert brief["api_endpoints"][0] == endpoints[0]
    assert brief["capture_summary"]["capture_count"] == 6
    assert brief["capture_summary"]["sampled_media_count"] == 1
    assert brief["capture_summary"]["sampled_content_types"] == summary[
        "sampled_content_types"
    ]
    assert brief["capture_summary"]["sampled_stored_bytes"] == summary[
        "sampled_stored_bytes"
    ]
    assert brief["media_examples"][0]["content_type"] == "image/jpeg"
    assert brief["subject_term"] == "マリア"
    assert len(_bootstrap_json(brief)) <= 1000
    assert brief["notes"].startswith("[candidate/general.md]")
    oversized = _author_brief_exploration({**exploration, "notes": "x" * 1600})
    assert oversized is not None
    assert len(_bootstrap_json(oversized)) <= 1000
    assert len(oversized["notes"]) < 1600
    assert _author_brief_exploration(None) is None
    assert _author_brief_exploration({}) is None
    get_settings.cache_clear()


def test_author_brief_exploration_hard_budget_handles_long_multibyte_urls() -> None:
    from webarchiver.site_ai.agent_generation import (
        _author_brief_exploration,
        _bootstrap_json,
    )

    long_url = "https://api.example.test/items/" + "項目" * 180
    brief = _author_brief_exploration(
        {
            "subject_term": "主題" * 200,
            "capture_summary": {
                "capture_count": 500,
                "sampled_capture_count": 120,
                "captures_truncated": True,
                "sampled_content_types": {
                    f"application/x-long-type-{index}-" + "種" * 40: index + 1
                    for index in range(20)
                },
                "sampled_stored_bytes": 999_999,
                "sampled_api_count": 100,
                "sampled_media_count": 20,
                "first_fetched_at": "2026-07-19T00:00:00+00:00",
                "last_fetched_at": "2026-07-19T01:00:00+00:00",
            },
            "api_endpoints": [f"{long_url}?page={index}" for index in range(20)],
            "media_examples": [
                {
                    "url": f"{long_url}/image-{index}.jpg",
                    "content_type": "image/jpeg",
                    "size_bytes": 1000 + index,
                }
                for index in range(10)
            ],
            "notes": "schema and freshness evidence " * 300,
        }
    )

    assert brief is not None
    assert len(_bootstrap_json(brief)) <= 1000
    assert brief["subject_term"]
    assert brief["capture_summary"]["captures_truncated"] is True
    assert brief["api_endpoints"]
    assert brief["media_examples"]
    assert brief["notes"]
