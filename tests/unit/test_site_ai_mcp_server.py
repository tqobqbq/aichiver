from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.ai.cli_runtime import build_claude_argv, codex_mcp_config_flags
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    GetUrl,
)
from webarchiver.db.session import Base
from webarchiver.site_ai.mcp_meta import (
    META_TOOL_DEFINITIONS,
    SELECT_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION,
    WRITE_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION,
    SiteAiMetaTools,
    dispatch_meta_tool,
)
from webarchiver.site_ai.mcp_server import build_context_from_env, handle_request, serve
from webarchiver.site_ai.tool_catalog import (
    AUTHOR_DIRECT_TOOL_NAMES,
    SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    WRITE_DIRECT_TOOL_NAMES,
    WRITE_EVIDENCE_BOOTSTRAP_TOOL_NAME,
)
from webarchiver.site_ai.tools import (
    SiteAiToolContext,
    build_site_ai_tool_executor,
    guide_topic_available_in_phase,
    site_ai_tool_definitions,
    tool_available_in_phase,
)


def _context(*, phase: str | None = "write") -> SiteAiToolContext:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    return SiteAiToolContext(
        db=session, apex_domain_id=1, apex_hostname="example.com",
        phase=phase, storage=None, archive_service=None, package_path=None, script_table_names=(),
    )


def _meta(*, phase: str = "write") -> SiteAiMetaTools:
    return SiteAiMetaTools(_context(phase=phase))


def test_meta_list_describe_call_progressive_disclosure() -> None:
    meta = _meta()
    listing = meta.list_tools()
    names = {t["name"] for t in listing["tools"]}
    assert {"query_apex_urls", "count_apex_evidence"} <= names
    assert set(WRITE_DIRECT_TOOL_NAMES).isdisjoint(names)
    assert all(set(t) == {"name", "summary"} for t in listing["tools"])  # cheap menu, no schemas

    guide = meta.call_tool("read_generation_guide", {"topic": "codec"})
    assert guide["status"] == "ok"
    assert guide["version"] == "site-ai-generation-guide-v22"
    package = meta.call_tool("read_generation_guide", {"topic": "package"})
    assert "scripts.system.site_script_base" in package["content"]
    assert "do not inspect the repository" in package["content"]
    assert "singleton structure never creates a oneof arm" in guide["content"]
    assert "identifiable presence/absence may be opt" in guide["content"]
    assert "otherwise keep indivisible residue var" in guide["content"]
    assert "output_path:'N.codec.html'" in guide["content"]
    assert "without inlining" in guide["content"]
    assert "bounded codec_path/hash/chars" in guide["content"]
    assert "direct tool never overwrites" in guide["content"]
    assert "Repeated HTML tags/literals inside a rich hole prove the template is not maximal" in guide["content"]
    assert "Coexisting stored holes need unique record addresses" in guide["content"]
    assert "Induction already freezes every scope-safe, full-sample exact equality" in guide["content"]
    assert "After any structural or field edit" in guide["content"]
    assert "presence/absence structure with opt" in guide["content"]
    assert "fields:[...]" in guide["content"]
    assert "compact relation scan" in guide["content"]
    assert '["identity",{"field":"<source>"}]' in guide["content"]
    assert "profile_codec_holes(fields:[one exact named field]) remains insufficient" in guide["content"]
    assert "never bulk-fetch or repeat captures" in guide["content"]
    assert "URLs, body text, and business fields are never volatile" in guide["content"]
    assert "never use it to hide markup, maximality work, or drift" in guide["content"]
    assert "must_lift_shared_markup=true is mandatory structural work" in guide["content"]
    assert "Every generic rich field must resolve before finish" in guide["content"]
    assert "semantically rename it from adjacent label context" in guide["content"]
    plans = meta.call_tool("read_generation_guide", {"topic": "plans"})
    assert "Prefer fetch_http" in plans["content"]
    assert "fetch_playwright only when rendered DOM is required" in plans["content"]
    assert "reserve_rate_limit" in plans["content"]
    assert "document/unknown 10, known non-document 1" in plans["content"]
    assert "must assert its ordering/completeness premise on every run" in plans["content"]
    assert "submit_url or capture_routed_url" in plans["content"]
    finish = meta.call_tool("read_generation_guide", {"topic": "finish"})
    assert "prior non-negative database script_id integer" in finish["content"]
    assert "never a filename" in finish["content"]
    assert "use {} when no crawler is replaced" in finish["content"]
    write = meta.call_tool("read_generation_guide", {"topic": "write"})
    assert all(section["content"] in write["content"] for section in (package, guide, finish))
    assert "plans.py only when evidence supports" not in write["content"]
    assert "draft is not a git repository" in write["content"]
    assert "Use python3 only, never python" in write["content"]
    assert "Shell cwd is already the active draft" in write["content"]
    assert "mcp__webarchiver__NAME" in write["content"]
    assert "never inspect ALL_TOOLS" in write["content"]
    assert "escape hatches only for one named capability" in write["content"]
    assert "validate_codec owns codec parsing, text fixed-point, governance, and compile checks" in write["content"]
    assert meta.call_tool("read_generation_guide", {"topic": "unknown"})["error"] == "unknown_topic"

    described = meta.describe_tool("count_apex_evidence")
    assert described["parameters"]["type"] == "object"
    validate = meta.describe_tool("validate_codec")
    assert {"codec_path", "codec_html", "capture_ids", "detail"} <= set(validate["parameters"]["properties"])
    induce = meta.describe_tool("induce_page_codec")
    assert {"output_path", "overwrite"} <= set(induce["parameters"]["properties"])
    profile = meta.describe_tool("profile_codec_holes")
    assert profile["parameters"]["properties"]["fields"]["maxItems"] == 12
    assert meta.call_tool("validate_codec", {})["error"] == "ValueError"
    assert meta.describe_tool("nope")["error"] == "unknown_tool"

    called = meta.call_tool("count_apex_evidence", {})
    assert called["status"] == "ok"
    assert called["url_count"] == 0
    assert meta.call_tool("nope", {})["error"] == "unknown_tool"


def test_select_phase_exposes_only_evidence_and_blocks_authoring_tools() -> None:
    context = _context(phase="select")
    meta = SiteAiMetaTools(context)
    expected = {
        "read_generation_guide",
        "query_apex_urls",
        "count_apex_evidence",
        "query_captures",
        "query_artifacts",
        "query_system_table",
        "query_table",
        "query_script_table",
        "fetch_artifact_content",
        "fetch_capture_summary",
        "read_notes",
    }
    assert {item["name"] for item in meta.list_tools()["tools"]} == expected
    assert [item["name"] for item in meta.mcp_tool_definitions()] == [
        SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME,
        *[item["name"] for item in META_TOOL_DEFINITIONS],
    ]
    assert SELECT_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION["inputSchema"] == {
        "type": "object",
        "additionalProperties": False,
        "properties": {},
    }
    guide_schema = meta.describe_tool("read_generation_guide")["parameters"]
    assert guide_schema["properties"]["topic"]["enum"] == ["evidence", "mission"]

    for topic in ("mission", "evidence"):
        assert meta.call_tool("read_generation_guide", {"topic": topic})["status"] == "ok"
    for topic in ("package", "codec", "write", "plans", "finish"):
        assert meta.call_tool("read_generation_guide", {"topic": topic}) == {
            "status": "error",
            "error": "phase_blocked",
            "phase": "select",
            "tool": "read_generation_guide",
            "topic": topic,
        }

    for name in (
        "induce_page_codec",
        "assert_codec",
        "validate_codec",
        "render_codec_preview",
        "merge_page_codecs",
        "profile_codec_holes",
        "scan_codec_relations",
    ):
        blocked = {"status": "error", "error": "phase_blocked", "phase": "select", "tool": name}
        assert meta.describe_tool(name) == blocked
        assert meta.call_tool(name, {}) == blocked

    execute = build_site_ai_tool_executor(context)
    assert execute is not None
    assert execute("validate_codec", {}) == {
        "status": "error",
        "error": "phase_blocked",
        "phase": "select",
        "tool": "validate_codec",
    }


def test_write_phase_exposes_full_tool_surface() -> None:
    meta = _meta(phase="write")
    expected = {str(item["name"]) for item in site_ai_tool_definitions()}

    assert {item["name"] for item in meta.list_tools()["tools"]} == expected - set(WRITE_DIRECT_TOOL_NAMES)
    assert all(meta.describe_tool(name).get("error") != "phase_blocked" for name in expected)
    definitions = meta.mcp_tool_definitions()
    assert [item["name"] for item in definitions] == [
        WRITE_EVIDENCE_BOOTSTRAP_TOOL_NAME,
        *WRITE_DIRECT_TOOL_NAMES,
        *[item["name"] for item in META_TOOL_DEFINITIONS],
    ]
    assert [item["name"] for item in definitions[:6]] == [
        "inspect_write_evidence",
        "induce_page_codec",
        "read_generation_guide",
        "profile_codec_holes",
        "scan_codec_relations",
        "validate_codec",
    ]
    assert WRITE_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION["inputSchema"] == {
        "type": "object",
        "additionalProperties": False,
        "properties": {},
    }
    direct = {item["name"]: item for item in definitions}
    assert definitions[0]["description"].startswith("WRITE 1/6")
    assert direct["induce_page_codec"]["description"].startswith("WRITE 2/6")
    assert direct["read_generation_guide"]["description"].startswith("WRITE 3/6")
    assert direct["profile_codec_holes"]["description"].startswith("WRITE 4/6")
    assert direct["scan_codec_relations"]["description"].startswith("WRITE 5/6")
    assert direct["validate_codec"]["description"].startswith("WRITE 6/6")
    assert all("Escape hatch" in item["description"] for item in definitions[-3:])
    assert direct["read_generation_guide"]["inputSchema"]["properties"]["topic"]["enum"] == [
        "write",
        "plans",
    ]
    induce_schema = direct["induce_page_codec"]["inputSchema"]
    assert set(induce_schema["properties"]) == {"capture_ids", "output_path"}
    assert induce_schema["required"] == ["capture_ids", "output_path"]
    assert "overwrite" not in induce_schema["properties"]
    assert "detail" not in induce_schema["properties"]
    assert set(direct["validate_codec"]["inputSchema"]["properties"]) == {
        "codec_path",
        "capture_ids",
    }
    profile_schema = direct["profile_codec_holes"]["inputSchema"]
    assert set(profile_schema["properties"]) == {
        "codec_path",
        "capture_ids",
        "fields",
        "markup_offset",
    }
    assert profile_schema["required"] == ["codec_path", "capture_ids"]
    assert {"codec_html", "limit", "detail"}.isdisjoint(profile_schema["properties"])
    relation_schema = direct["scan_codec_relations"]["inputSchema"]
    assert set(relation_schema["properties"]) == {"codec_path", "capture_ids"}
    assert relation_schema["required"] == ["codec_path", "capture_ids"]
    meta._execute = lambda name, arguments: {"name": name, "arguments": arguments}
    profiled = meta.call_direct_tool(
        "profile_codec_holes",
        {"codec_path": "0.codec.html", "capture_ids": [1], "fields": ["title"]},
    )
    assert profiled["arguments"]["detail"] == "compact"
    scanned = meta.call_direct_tool(
        "scan_codec_relations",
        {"codec_path": "0.codec.html", "capture_ids": [1, 2]},
    )
    assert scanned["arguments"]["detail"] == "compact"
    assert meta.call_direct_tool(
        "profile_codec_holes",
        {"codec_path": "0.codec.html", "capture_ids": [1], "detail": "full"},
    )["error"] == "invalid_direct_arguments"
    rejected = meta.call_direct_tool(
        "induce_page_codec",
        {"capture_ids": [1, 2]},
    )
    assert rejected["error"] == "invalid_direct_arguments"
    assert "output_path" in rejected["message"]
    assert "codec_html" not in json.dumps(rejected)
    assert meta.inspect_select_evidence() == {
        "status": "error",
        "error": "phase_blocked",
        "phase": "write",
        "tool": SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    }


def test_repair_phase_exposes_only_focused_codec_repair_tools() -> None:
    context = _context(phase="repair")
    meta = SiteAiMetaTools(context)
    assert meta.list_tools()["tools"] == []
    assert meta.mcp_tool_definitions() == []

    execute = build_site_ai_tool_executor(context)
    assert execute is not None
    for name in (
        "fetch_artifact_content",
        "induce_page_codec",
        "profile_codec_holes",
        "scan_codec_relations",
        "validate_codec",
    ):
        blocked = {"status": "error", "error": "phase_blocked", "phase": "repair", "tool": name}
        assert meta.describe_tool(name) == blocked
        assert meta.call_tool(name, {}) == blocked
        assert execute(name, {}) == blocked


def test_author_phase_exposes_review_tools_and_programmatically_blocks_induction() -> None:
    context = _context(phase="author")
    meta = SiteAiMetaTools(context)
    definitions = meta.mcp_tool_definitions()
    names = [item["name"] for item in definitions]

    assert names == [
        *AUTHOR_DIRECT_TOOL_NAMES,
        *[item["name"] for item in META_TOOL_DEFINITIONS],
    ]
    assert "induce_page_codec" not in names
    assert "merge_page_codecs" not in names
    direct = {item["name"]: item for item in definitions}
    assert direct["read_generation_guide"]["inputSchema"]["properties"]["topic"]["enum"] == [
        "supervisor_write",
        "plans",
        "finish",
    ]
    assert all(direct[name]["description"].startswith("AUTHOR ") for name in AUTHOR_DIRECT_TOOL_NAMES)

    execute = build_site_ai_tool_executor(context)
    assert execute is not None
    for name in ("induce_page_codec", "merge_page_codecs"):
        blocked = {"status": "error", "error": "phase_blocked", "phase": "author", "tool": name}
        assert meta.describe_tool(name) == blocked
        assert meta.call_tool(name, {}) == blocked
        assert execute(name, {}) == blocked
    assert dispatch_meta_tool(meta, "induce_page_codec", {}) == {
        "status": "error",
        "error": "phase_blocked",
        "phase": "author",
        "tool": "induce_page_codec",
    }
    assert dispatch_meta_tool(meta, "merge_page_codecs", {}) == {
        "status": "error",
        "error": "unknown_meta_tool",
        "name": "merge_page_codecs",
    }

    assert meta.call_tool("read_generation_guide", {"topic": "supervisor_write"})["status"] == "ok"
    for topic in ("codec", "write"):
        assert meta.call_tool("read_generation_guide", {"topic": topic}) == {
            "status": "error",
            "error": "phase_blocked",
            "phase": "author",
            "tool": "read_generation_guide",
            "topic": topic,
        }


@pytest.mark.parametrize("phase", [None, "", "unknown"])
def test_missing_empty_or_unknown_phase_never_grants_tool_access(phase: str | None) -> None:
    assert tool_available_in_phase("validate_codec", phase) is False
    assert tool_available_in_phase("count_apex_evidence", phase) is False
    assert guide_topic_available_in_phase("codec", phase) is False
    assert guide_topic_available_in_phase("mission", phase) is False

    context = _context(phase=phase)
    meta = SiteAiMetaTools(context)
    assert meta.list_tools() == {"tools": []}
    assert meta.call_tool("validate_codec", {})["error"] == "phase_blocked"
    execute = build_site_ai_tool_executor(context)
    assert execute is not None
    assert execute("count_apex_evidence", {})["error"] == "phase_blocked"


def test_build_context_from_env_reads_phase(monkeypatch) -> None:
    import webarchiver.application.archive_service as archive_service
    import webarchiver.db.session as db_session
    import webarchiver.storage.factory as storage_factory

    db = object()
    storage = object()
    archive = object()
    monkeypatch.setattr(db_session, "SessionLocal", lambda: db)
    monkeypatch.setattr(storage_factory, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(archive_service, "ArchiveService", lambda: archive)
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_MCP_APEX_ID", "7")
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_MCP_APEX_HOSTNAME", "example.com")
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_MCP_PHASE", "SELECT")

    context = build_context_from_env()

    assert context.db is db
    assert context.storage is storage
    assert context.archive_service is archive
    assert context.apex_domain_id == 7
    assert context.apex_hostname == "example.com"
    assert context.phase == "select"


@pytest.mark.parametrize("phase", [None, "", "not-a-phase"], ids=["missing", "empty", "invalid"])
def test_build_context_from_env_rejects_missing_empty_or_invalid_phase(
    monkeypatch, phase: str | None
) -> None:
    if phase is None:
        monkeypatch.delenv("WEBARCHIVER_SITE_AI_MCP_PHASE", raising=False)
    else:
        monkeypatch.setenv("WEBARCHIVER_SITE_AI_MCP_PHASE", phase)

    with pytest.raises(ValueError, match="phase must be 'select', 'write', 'author', or 'repair'"):
        build_context_from_env()


def test_dispatch_meta_tool_routes_by_name() -> None:
    meta = _meta()
    assert "tools" in dispatch_meta_tool(meta, "list_tools", {})
    assert dispatch_meta_tool(meta, "describe_tool", {"name": "query_captures"})["name"] == "query_captures"
    assert dispatch_meta_tool(
        meta,
        "read_generation_guide",
        {"topic": "package"},
    )["status"] == "ok"
    assert dispatch_meta_tool(meta, "bogus", {})["error"] == "unknown_meta_tool"


def test_direct_select_evidence_is_bounded_and_never_returns_html() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    try:
        apex = ApexDomain(apex_hostname="example.com")
        session.add(apex)
        session.flush()
        full_domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
        session.add(full_domain)
        session.flush()
        for index in range(12):
            url = GetUrl(
                full_domain_id=full_domain.id,
                scheme_code=2,
                path=f"/{index}",
                original_url=f"https://example.com/{index}?q=" + ("x" * 600),
            )
            session.add(url)
            session.flush()
            session.add(
                GetCapture(
                    url_id=url.id,
                    script_id=0,
                    artifact_id=None,
                    http_status=200,
                )
            )
        session.commit()
        meta = SiteAiMetaTools(
            SiteAiToolContext(
                db=session,
                apex_domain_id=apex.id,
                apex_hostname=apex.apex_hostname,
                phase="select",
            )
        )

        result = dispatch_meta_tool(
            meta,
            SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME,
            {},
        )

        assert result["status"] == "ok"
        assert result["count_apex_evidence"] == {
            "status": "ok",
            "apex_hostname": "example.com",
            "url_count": 12,
            "capture_count": 12,
            "successful_capture_count": 12,
        }
        captures = result["query_captures"]
        assert captures["limit"] == 10
        assert captures["offset"] == 0
        assert len(captures["items"]) == 10
        assert all(len(item["url"]) <= 300 for item in captures["items"])
        assert all(
            set(item)
            == {
                "capture_id",
                "url",
                "http_status",
                "content_type",
                "has_artifact",
            }
            for item in captures["items"]
        )
        encoded = json.dumps(result)
        assert len(encoded) < 8_000
        assert "preview" not in encoded
        assert "artifact_content" not in encoded
        assert "x" * 301 not in encoded
    finally:
        session.close()
        engine.dispose()


def test_direct_write_evidence_returns_induction_ready_capture_ids() -> None:
    class Storage:
        def get_bytes(self, key: str) -> bytes:
            if key != "artifact-pack://1/0/31":
                raise FileNotFoundError(key)
            return b"<html><main>Stored page</main></html>"

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    try:
        apex = ApexDomain(apex_hostname="example.com")
        session.add(apex)
        session.flush()
        full_domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
        session.add(full_domain)
        html_type = ContentTypeCode(name="text/html; charset=utf-8")
        plain_type = ContentTypeCode(name="text/plain")
        session.add_all([html_type, plain_type])
        session.add(ArtifactFile(id=1, written_bytes=31))
        session.add(Artifact(id=7, file_id=1, offset=0, size_bytes=31, content_hash="a" * 32))
        session.add(
            Artifact(
                id=8,
                file_id=1,
                offset=31,
                size_bytes=30,
                content_hash="b" * 32,
                is_deleted=True,
            )
        )
        session.flush()
        expected: list[int] = []
        for index in range(10):
            url = GetUrl(
                full_domain_id=full_domain.id,
                scheme_code=2,
                path=f"/plain-{index}",
                original_url=f"https://example.com/plain-{index}",
            )
            session.add(url)
            session.flush()
            session.add(
                GetCapture(
                    url_id=url.id,
                    script_id=0,
                    artifact_id=7,
                    http_status=200,
                    content_type_code=plain_type.id,
                )
            )
        product = GetUrl(
            full_domain_id=full_domain.id,
            scheme_code=2,
            path="/product",
            original_url="https://example.com/product",
        )
        session.add(product)
        session.flush()
        for _index in range(3):
            capture = GetCapture(
                url_id=product.id,
                script_id=0,
                artifact_id=7,
                http_status=200,
                content_type_code=html_type.id,
            )
            session.add(capture)
            session.flush()
            if not expected:
                expected.append(capture.id)
        for index in range(2):
            url = GetUrl(
                full_domain_id=full_domain.id,
                scheme_code=2,
                path=f"/valid-{index}",
                original_url=f"https://example.com/valid-{index}",
            )
            session.add(url)
            session.flush()
            capture = GetCapture(
                url_id=url.id,
                script_id=0,
                artifact_id=7,
                http_status=200,
                content_type_code=html_type.id,
            )
            session.add(capture)
            session.flush()
            expected.append(capture.id)
        for index, artifact_id in enumerate((8, 999)):
            url = GetUrl(
                full_domain_id=full_domain.id,
                scheme_code=2,
                path=f"/unreadable-{index}",
                original_url=f"https://example.com/unreadable-{index}",
            )
            session.add(url)
            session.flush()
            session.add(
                GetCapture(
                    url_id=url.id,
                    script_id=0,
                    artifact_id=artifact_id,
                    http_status=200,
                    content_type_code=html_type.id,
                )
            )
        session.commit()
        meta = SiteAiMetaTools(
            SiteAiToolContext(
                db=session,
                apex_domain_id=apex.id,
                apex_hostname=apex.apex_hostname,
                storage=Storage(),
                phase="write",
            )
        )

        result = dispatch_meta_tool(
            meta,
            WRITE_EVIDENCE_BOOTSTRAP_TOOL_NAME,
            {},
        )

        assert result["status"] == "ok"
        assert result["capture_ids"] == expected
        assert result["next_tool"] == "induce_page_codec"
        assert len(result["captures"]) == 3
        encoded = json.dumps(result)
        assert len(encoded) < 8_000
        assert "preview" not in encoded
        assert meta.inspect_select_evidence()["error"] == "phase_blocked"
    finally:
        session.close()
        engine.dispose()


def test_query_table_supports_explicit_database_walk() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    try:
        session.add(ApexDomain(apex_hostname="example.com", success_count=11, failure_count=2))
        session.commit()
        meta = SiteAiMetaTools(
            SiteAiToolContext(db=session, apex_domain_id=1, apex_hostname="example.com", phase="write")
        )

        result = meta.call_tool(
            "query_table",
            {
                "table": "apex_domains",
                "columns": ["id", "apex_hostname", "success_count", "failure_count"],
                "where": {"apex_hostname": "example.com"},
                "order_by": "id",
            },
        )

        assert result["status"] == "ok"
        assert result["items"][0]["apex_hostname"] == "example.com"
        assert result["items"][0]["success_count"] == 11
    finally:
        session.close()
        engine.dispose()


def test_fetch_artifact_content_reads_stored_payload_by_artifact_id() -> None:
    class Storage:
        def get_bytes(self, key: str) -> bytes:
            assert key == "artifact-pack://1/0/31"
            return b"<html><main>Stored page</main></html>"

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    try:
        session.add(ArtifactFile(id=1, written_bytes=31))
        session.add(Artifact(id=7, file_id=1, offset=0, size_bytes=31, content_hash="a" * 32))
        session.commit()
        meta = SiteAiMetaTools(
            SiteAiToolContext(
                db=session,
                apex_domain_id=1,
                apex_hostname="example.com",
                storage=Storage(),
                phase="write",
            )
        )

        result = meta.call_tool("fetch_artifact_content", {"artifact_id": 7, "content_type": "text/html"})

        assert result["status"] == "ok"
        assert result["artifact_id"] == 7
        assert result["decode_ok"] is True
        assert "Stored page" in result["text"]
    finally:
        session.close()
        engine.dispose()


def test_handle_request_initialize_list_and_call() -> None:
    meta = _meta()
    init = handle_request(meta, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init["result"]["serverInfo"]["name"] == "webarchiver-site-ai"

    listed = handle_request(meta, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert [t["name"] for t in listed["result"]["tools"]] == [
        WRITE_EVIDENCE_BOOTSTRAP_TOOL_NAME,
        *WRITE_DIRECT_TOOL_NAMES,
        *[d["name"] for d in META_TOOL_DEFINITIONS],
    ]

    called = handle_request(meta, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_tools", "arguments": {}}})
    payload = json.loads(called["result"]["content"][0]["text"])
    assert "tools" in payload

    assert handle_request(meta, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    unknown = handle_request(meta, {"jsonrpc": "2.0", "id": 9, "method": "bogus/method"})
    assert unknown["error"]["code"] == -32601


def test_handle_request_exposes_phase_specific_direct_bootstraps() -> None:
    select_meta = _meta(phase="select")
    listed = handle_request(
        select_meta,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    names = [item["name"] for item in listed["result"]["tools"]]
    assert names[0] == SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME

    called = handle_request(
        select_meta,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME,
                "arguments": {},
            },
        },
    )
    payload = json.loads(called["result"]["content"][0]["text"])
    assert payload["status"] == "ok"
    assert set(payload) == {
        "status",
        "count_apex_evidence",
        "query_captures",
    }

    write_names = [
        item["name"]
        for item in handle_request(
            _meta(phase="write"),
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        )["result"]["tools"]
    ]
    assert SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME not in write_names
    assert write_names[: 1 + len(WRITE_DIRECT_TOOL_NAMES)] == [
        WRITE_EVIDENCE_BOOTSTRAP_TOOL_NAME,
        *WRITE_DIRECT_TOOL_NAMES,
    ]

    blocked = handle_request(
        _meta(phase="write"),
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME,
                "arguments": {},
            },
        },
    )
    assert blocked["result"]["isError"] is True
    blocked_payload = json.loads(blocked["result"]["content"][0]["text"])
    assert blocked_payload["error"] == "phase_blocked"


def test_serve_loop_processes_lines_until_eof() -> None:
    meta = _meta()
    inputs = iter([
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n",
        "",  # EOF
    ])
    out: list[str] = []
    serve(meta, read_line=lambda: next(inputs), write_line=out.append)
    assert len(out) == 1 and "tools" in out[0]


def test_codex_mcp_config_flags_register_stdio_server() -> None:
    flags = codex_mcp_config_flags(
        "webarchiver",
        command="python",
        args=["-m", "webarchiver.site_ai.mcp_server"],
        env_vars=["WEBARCHIVER_SITE_AI_MCP_APEX_ID"],
        default_tools_approval_mode="approve",
        required=True,
    )
    joined = " ".join(flags)
    assert "mcp_servers.webarchiver.command=python" in joined
    assert 'mcp_servers.webarchiver.args=["-m", "webarchiver.site_ai.mcp_server"]' in joined
    assert "mcp_servers.webarchiver.env_vars=" in joined
    assert "WEBARCHIVER_SITE_AI_MCP_APEX_ID" in joined
    assert "mcp_servers.webarchiver.default_tools_approval_mode=approve" in joined
    assert "mcp_servers.webarchiver.required=true" in joined


def test_build_claude_argv_registers_mcp_config_and_allowed_tools() -> None:
    argv = build_claude_argv(
        schema_path="/tmp/s.json", permission_mode="plan",
        mcp_config_path="/tmp/mcp.json", allowed_tools=["mcp__webarchiver__list_tools"],
    )
    assert "--mcp-config" in argv and "/tmp/mcp.json" in argv
    assert "--strict-mcp-config" in argv
    assert "--allowedTools" in argv and "mcp__webarchiver__list_tools" in argv
