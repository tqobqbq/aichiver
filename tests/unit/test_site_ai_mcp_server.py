from __future__ import annotations

import json

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.ai.cli_runtime import build_claude_argv, codex_mcp_config_flags
from webarchiver.db.models import ApexDomain, Artifact, ArtifactFile
from webarchiver.db.session import Base
from webarchiver.site_ai.mcp_meta import META_TOOL_DEFINITIONS, SiteAiMetaTools, dispatch_meta_tool
from webarchiver.site_ai.mcp_server import handle_request, serve
from webarchiver.site_ai.tools import SiteAiToolContext


def _meta() -> SiteAiMetaTools:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    context = SiteAiToolContext(
        db=session, apex_domain_id=1, apex_hostname="example.com",
        storage=None, archive_service=None, package_path=None, script_table_names=(),
    )
    return SiteAiMetaTools(context)


def test_meta_list_describe_call_progressive_disclosure() -> None:
    meta = _meta()
    listing = meta.list_tools()
    names = {t["name"] for t in listing["tools"]}
    assert "query_apex_urls" in names and "count_apex_evidence" in names
    assert all(set(t) == {"name", "summary"} for t in listing["tools"])  # cheap menu, no schemas

    described = meta.describe_tool("count_apex_evidence")
    assert described["parameters"]["type"] == "object"
    assert meta.describe_tool("nope")["error"] == "unknown_tool"

    called = meta.call_tool("count_apex_evidence", {})
    assert called["status"] == "ok"
    assert called["url_count"] == 0
    assert meta.call_tool("nope", {})["error"] == "unknown_tool"


def test_dispatch_meta_tool_routes_by_name() -> None:
    meta = _meta()
    assert "tools" in dispatch_meta_tool(meta, "list_tools", {})
    assert dispatch_meta_tool(meta, "describe_tool", {"name": "query_captures"})["name"] == "query_captures"
    assert dispatch_meta_tool(meta, "bogus", {})["error"] == "unknown_meta_tool"


def test_query_table_supports_explicit_database_walk() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    try:
        session.add(ApexDomain(apex_hostname="example.com", success_count=11, failure_count=2))
        session.commit()
        meta = SiteAiMetaTools(SiteAiToolContext(db=session, apex_domain_id=1, apex_hostname="example.com"))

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
            SiteAiToolContext(db=session, apex_domain_id=1, apex_hostname="example.com", storage=Storage())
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
    assert [t["name"] for t in listed["result"]["tools"]] == [d["name"] for d in META_TOOL_DEFINITIONS]

    called = handle_request(meta, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_tools", "arguments": {}}})
    payload = json.loads(called["result"]["content"][0]["text"])
    assert "tools" in payload

    assert handle_request(meta, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    unknown = handle_request(meta, {"jsonrpc": "2.0", "id": 9, "method": "bogus/method"})
    assert unknown["error"]["code"] == -32601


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
        "webarchiver", command="python", args=["-m", "webarchiver.site_ai.mcp_server"], env={"WEBARCHIVER_SITE_AI_MCP_APEX_ID": "7"}
    )
    joined = " ".join(flags)
    assert "mcp_servers.webarchiver.command=python" in joined
    assert 'mcp_servers.webarchiver.args=["-m", "webarchiver.site_ai.mcp_server"]' in joined
    assert "mcp_servers.webarchiver.env=" in joined and "WEBARCHIVER_SITE_AI_MCP_APEX_ID" in joined


def test_build_claude_argv_registers_mcp_config_and_allowed_tools() -> None:
    argv = build_claude_argv(
        schema_path="/tmp/s.json", permission_mode="plan",
        mcp_config_path="/tmp/mcp.json", allowed_tools=["mcp__webarchiver__list_tools"],
    )
    assert "--mcp-config" in argv and "/tmp/mcp.json" in argv
    assert "--strict-mcp-config" in argv
    assert "--allowedTools" in argv and "mcp__webarchiver__list_tools" in argv
