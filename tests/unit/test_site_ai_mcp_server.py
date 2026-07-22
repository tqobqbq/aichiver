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
    PostCapture,
    PostUrl,
    RequestBody,
    SchemeCode,
)
from webarchiver.db.enums import CaptureStatus, TriggerType
from webarchiver.db.session import Base
from webarchiver.site_ai.mcp_meta import (
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION,
    META_TOOL_DEFINITIONS,
    SELECT_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION,
    WRITE_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION,
    SiteAiMetaTools,
    dispatch_meta_tool,
)
from webarchiver.site_ai.mcp_server import build_context_from_env, handle_request, serve
from webarchiver.site_ai.tool_catalog import (
    AUTHOR_DIRECT_TOOL_NAMES,
    BUILD_DIRECT_TOOL_NAMES,
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    WRITE_DIRECT_TOOL_NAMES,
    WRITE_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    autonomous_tool_prompt_hint,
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


def _attach_get_artifact_to_apex(
    session,
    *,
    apex_id: int = 1,
    artifact_id: int = 7,
    capture_id: int = 1,
    url_id: int = 1,
    full_domain_id: int = 1,
) -> None:
    session.add(ApexDomain(id=apex_id, apex_hostname=f"example-{apex_id}.com"))
    session.add(FullDomain(id=full_domain_id, apex_domain_id=apex_id, subdomain=None))
    session.add(SchemeCode(id=1, name="https"))
    session.add(
        GetUrl(
            id=url_id,
            full_domain_id=full_domain_id,
            scheme_code=1,
            path="/",
            original_url=f"https://example-{apex_id}.com/",
        )
    )
    session.add(
        GetCapture(
            id=capture_id,
            url_id=url_id,
            script_id=0,
            artifact_id=artifact_id,
            trigger_type=TriggerType.SEED,
            status=CaptureStatus.COMPLETED,
            http_status=200,
        )
    )


def test_meta_list_describe_call_progressive_disclosure() -> None:
    meta = _meta()
    listing = meta.list_tools()
    names = {t["name"] for t in listing["tools"]}
    assert {"query_apex_urls", "count_apex_evidence"} <= names
    assert set(WRITE_DIRECT_TOOL_NAMES).isdisjoint(names)
    assert all(set(t) == {"name", "summary"} for t in listing["tools"])  # cheap menu, no schemas

    guide = meta.call_tool("read_generation_guide", {"topic": "codec"})
    assert guide["status"] == "ok"
    assert guide["version"] == "site-ai-generation-guide-v43"
    assert "common_shape" in guide["content"]
    index = meta.call_tool(
        "read_generation_guide", {"topic": "index"}
    )
    assert "Use tools in whatever order the evidence requires" in index["content"]
    knowledge = meta.call_tool("read_generation_guide", {"topic": "knowledge"})
    assert "progressive global prompt library" in knowledge["content"]
    assert "current-apex candidate" in knowledge["content"]
    package = meta.call_tool("read_generation_guide", {"topic": "package"})
    assert "scripts.system.site_script_base" in package["content"]
    assert "Keep distinct semantic structures" in package["content"]
    assert "a singleton is not an arm" in guide["content"]
    assert "presence/absence represented by opt" in guide["content"]
    assert "semantically named rich boundary" in guide["content"]
    assert "output_path:'N.codec.html'" in guide["content"]
    assert "Every useful value needs a semantic field name" in guide["content"]
    assert "scan_codec_relations" in guide["content"]
    assert "byte-exact round trip" in guide["content"]
    evidence = meta.call_tool("read_generation_guide", {"topic": "evidence"})
    assert "json_path" in evidence["content"]
    assert "[] array wildcards" in evidence["content"]
    plans = meta.call_tool("read_generation_guide", {"topic": "plans"})
    assert "FetchResponse.body bytes" in plans["content"]
    assert "store_artifact" in plans["content"]
    assert "fetch_playwright only for required rendered DOM" in plans["content"]
    assert "reserve_rate_limit" in plans["content"]
    assert "submit_url or capture_routed_url" in plans["content"]
    assert "pixiv" not in plans["content"].casefold()
    assert "beachaudio" not in plans["content"].casefold()
    finish = meta.call_tool("read_generation_guide", {"topic": "finish"})
    assert "validate_draft is available throughout" in finish["content"]
    assert "use it iteratively" in finish["content"]
    assert "prior non-negative database script_id integer" in finish["content"]
    assert "never filenames" in finish["content"]
    assert meta.call_tool("read_generation_guide", {"topic": "write"})[
        "error"
    ] == "unknown_topic"
    assert meta.call_tool("read_generation_guide", {"topic": "unknown"})["error"] == "unknown_topic"
    assert meta.call_tool("read_generation_guide", {})["topic"] == "index"
    assert meta.call_tool("read_generation_guide", {"topic": "crawler"})["topic"] == "package"
    assert meta.call_tool("read_generation_guide", {"topic": "validation"})["topic"] == "finish"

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
        "query_script_table",
        "fetch_artifact_content",
        "fetch_capture_summary",
        "read_notes",
        "list_knowledge",
        "read_knowledge",
        "update_notes",
        "list_fetch_routes",
        "fetch_live_url",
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
    assert guide_schema["properties"]["topic"]["enum"] == ["evidence"]
    routes_schema = meta.describe_tool("list_fetch_routes")["parameters"]
    assert routes_schema["type"] == "object"
    assert routes_schema["additionalProperties"] is False
    assert routes_schema["properties"] == {}
    fetch_schema = meta.describe_tool("fetch_live_url")["parameters"]
    assert fetch_schema["properties"]["route_id"]["default"] == "pool:auto"
    transport_schema = fetch_schema["properties"]["transport"]
    assert transport_schema["enum"] == ["http", "browser", "playwright"]
    assert "output transport is canonicalized to browser" in transport_schema["description"]
    knowledge_schema = meta.describe_tool("list_knowledge")["parameters"]
    assert knowledge_schema["properties"]["scope"]["enum"] == [
        "approved",
        "candidate",
        "all",
    ]
    assert meta.describe_tool("read_knowledge")["parameters"]["properties"][
        "max_chars"
    ]["maximum"] == 50000

    assert meta.call_tool("read_generation_guide", {"topic": "evidence"})["status"] == "ok"
    for topic in ("package", "codec", "plans", "finish"):
        assert meta.call_tool("read_generation_guide", {"topic": topic}) == {
            "status": "error",
            "error": "phase_blocked",
            "phase": "select",
            "tool": "read_generation_guide",
            "topic": topic,
        }
    assert meta.call_tool("read_generation_guide", {"topic": "write"})[
        "error"
    ] == "unknown_topic"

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
    assert [item["name"] for item in definitions[:8]] == [
        "inspect_write_evidence",
        "induce_page_codec",
        "read_generation_guide",
        "profile_codec_holes",
        "scan_codec_relations",
        "canonicalize_codec",
        "edit_codec_contract",
        "validate_codec",
    ]
    assert WRITE_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION["inputSchema"] == {
        "type": "object",
        "additionalProperties": False,
        "properties": {},
    }
    direct = {item["name"]: item for item in definitions}
    assert "at least two different capture IDs" in definitions[0]["description"]
    assert "same-structure" in direct["induce_page_codec"]["description"]
    assert all("WRITE " not in item["description"] for item in definitions[:7])
    assert all("Escape hatch" in item["description"] for item in definitions[-3:])
    assert set(direct["read_generation_guide"]["inputSchema"]["properties"]["topic"]["enum"]) == {
        "codec",
        "package",
        "plans",
        "finish",
        "crawler",
        "maximal_templates",
        "validation",
    }
    assert direct["read_generation_guide"]["inputSchema"]["required"] == []
    induce_schema = direct["induce_page_codec"]["inputSchema"]
    assert set(induce_schema["properties"]) == {"capture_ids", "output_path"}
    assert induce_schema["required"] == ["capture_ids", "output_path"]
    assert "overwrite" not in induce_schema["properties"]
    assert "detail" not in induce_schema["properties"]
    assert set(direct["validate_codec"]["inputSchema"]["properties"]) == {
        "codec_path",
        "capture_ids",
        "contract_offset",
        "contract_limit",
    }
    assert set(direct["canonicalize_codec"]["inputSchema"]["properties"]) == {
        "codec_path",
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
    assert set(relation_schema["properties"]) == {
        "codec_path",
        "capture_ids",
        "fields",
        "relation_offset",
        "relation_limit",
    }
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
    paged = meta.call_direct_tool(
        "validate_codec",
        {
            "codec_path": "0.codec.html",
            "capture_ids": [1],
            "contract_offset": 64,
            "contract_limit": 32,
        },
    )
    assert paged["arguments"] == {
        "codec_path": "0.codec.html",
        "capture_ids": [1],
        "contract_offset": 64,
        "contract_limit": 32,
        "detail": "compact",
    }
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


def test_build_phase_exposes_one_autonomous_progressive_tool_surface() -> None:
    meta = _meta(phase="build")
    all_tool_names = {str(item["name"]) for item in site_ai_tool_definitions()}
    build_tool_names = all_tool_names - {"query_table"}
    direct_names = [item["name"] for item in meta.mcp_tool_definitions()]

    assert direct_names == [
        BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
        *BUILD_DIRECT_TOOL_NAMES,
        *[item["name"] for item in META_TOOL_DEFINITIONS],
    ]
    assert BUILD_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION["inputSchema"] == {
        "type": "object",
        "additionalProperties": False,
        "properties": {},
    }
    assert "before authoring" not in BUILD_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION["description"]
    assert all(tool_available_in_phase(name, "build") for name in build_tool_names)
    assert tool_available_in_phase("query_table", "build") is False
    assert tool_available_in_phase(BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME, "build")
    assert all(
        guide_topic_available_in_phase(topic, "build")
        for topic in (
            "index",
            "evidence",
            "knowledge",
            "codec",
            "package",
            "plans",
            "finish",
        )
    )
    low_frequency_names = {
        item["name"] for item in meta.list_tools()["tools"]
    }
    assert low_frequency_names == build_tool_names - set(BUILD_DIRECT_TOOL_NAMES)
    assert low_frequency_names | set(BUILD_DIRECT_TOOL_NAMES) == build_tool_names

    prompt_hint = autonomous_tool_prompt_hint()
    assert "registered Codex custom tool `exec`" in prompt_hint
    assert "tools.mcp__webarchiver__<name>" in prompt_hint
    assert "edit with `tools.apply_patch`" in prompt_hint
    assert "`tools.exec_command`" in prompt_hint
    assert "Never put" in prompt_hint
    assert "tools.mcp__webarchiver__describe_tool" in prompt_hint
    assert "tools.mcp__webarchiver__call_tool" in prompt_hint
    assert "without scanning ALL_TOOLS or the runtime registry" in prompt_hint
    for name in (BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME, *BUILD_DIRECT_TOOL_NAMES):
        assert name in prompt_hint
    assert prompt_hint.index(BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME) < prompt_hint.index(
        BUILD_DIRECT_TOOL_NAMES[0]
    )

    direct = {item["name"]: item for item in meta.mcp_tool_definitions()}
    assert "WRITE" not in direct["induce_page_codec"]["description"]
    for name in BUILD_DIRECT_TOOL_NAMES:
        described = meta.describe_tool(name)
        assert described["description"] == direct[name]["description"]
        assert described["parameters"] == direct[name]["inputSchema"]
        assert "WRITE " not in described["description"]
    assert set(
        direct["read_generation_guide"]["inputSchema"]["properties"]["topic"][
            "enum"
        ]
    ) == {
        "index",
        "evidence",
        "knowledge",
        "codec",
        "package",
        "plans",
        "finish",
        "crawler",
        "maximal_templates",
        "validation",
    }
    assert direct["read_generation_guide"]["inputSchema"]["required"] == []
    assert set(direct["induce_page_codec"]["inputSchema"]["properties"]) == {
        "capture_ids",
        "output_path",
    }
    assert {
        "json_path",
        "query",
        "match_offset",
        "max_matches",
        "context_chars",
        "case_sensitive",
        "max_value_chars",
    } <= set(direct["fetch_artifact_content"]["inputSchema"]["properties"])
    assert {
        "codec_path",
        "capture_ids",
        "fields",
        "relation_offset",
        "relation_limit",
    } == set(direct["scan_codec_relations"]["inputSchema"]["properties"])
    original_execute = meta._execute
    meta._execute = lambda name, arguments: {"name": name, "arguments": arguments}
    focused_relations = meta.call_direct_tool(
        "scan_codec_relations",
        {
            "codec_path": "0.codec.html",
            "capture_ids": [1, 2],
            "fields": ["title"],
            "relation_offset": 12,
        },
    )
    assert focused_relations["arguments"]["fields"] == ["title"]
    assert focused_relations["arguments"]["relation_offset"] == 12
    assert focused_relations["arguments"]["detail"] == "compact"
    meta._execute = original_execute
    artifacts_schema = direct["validate_draft"]["inputSchema"]["properties"][
        "artifacts"
    ]
    assert artifacts_schema["required"] == [
        "scripts",
        "codecs",
        "router",
        "live_checks",
    ]

    evidence = dispatch_meta_tool(
        meta,
        BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
        {},
    )
    assert evidence["status"] == "ok"
    assert evidence["html_capture_ids"] == []
    assert evidence["ready_for_induction"] is False


def test_build_evidence_is_not_induction_ready_from_global_html_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    meta = _meta(phase="build")
    meta._execute = lambda name, _arguments: (
        {
            "status": "ok",
            "apex_hostname": "example.com",
            "url_count": 3,
            "capture_count": 3,
            "successful_capture_count": 3,
        }
        if name == "count_apex_evidence"
        else {"status": "ok", "limit": 10, "offset": 0, "items": []}
    )
    candidates = [
        {"capture_id": index, "url": f"https://example.com/family-{index}"}
        for index in (1, 2, 3)
    ]
    groups = [
        {
            "group_id": f"structure-{index}",
            "route_pattern": f"https://example.com/family-{index}",
            "dom_shape_sha256": str(index) * 64,
            "capture_ids": [index],
            "captures": [candidates[index - 1]],
            "capture_count": 1,
            "ready_for_induction": False,
        }
        for index in (1, 2, 3)
    ]
    from webarchiver.site_ai import mcp_meta

    monkeypatch.setattr(
        mcp_meta,
        "write_capture_evidence",
        lambda *_args, **_kwargs: (candidates, groups),
    )

    result = meta.inspect_apex_evidence()

    assert result["status"] == "ok"
    assert result["html_capture_ids"] == [1, 2, 3]
    assert result["induction_groups"] == groups
    assert result["ready_for_induction"] is False


@pytest.mark.parametrize(
    "sensitive_table",
    ["proxy_endpoints", "apex_credentials", "apex_sessions"],
)
def test_build_phase_cannot_query_sensitive_database_tables(
    sensitive_table: str,
) -> None:
    context = _context(phase="build")
    meta = SiteAiMetaTools(context)
    blocked = {
        "status": "error",
        "error": "phase_blocked",
        "phase": "build",
        "tool": "query_table",
    }

    assert "query_table" not in {
        item["name"] for item in meta.list_tools()["tools"]
    }
    assert meta.describe_tool("query_table") == blocked
    assert meta.call_tool("query_table", {"table": sensitive_table}) == blocked
    assert dispatch_meta_tool(
        meta,
        "call_tool",
        {
            "name": "query_table",
            "arguments": {"table": sensitive_table},
        },
    ) == blocked

    execute = build_site_ai_tool_executor(context)
    assert execute is not None
    assert execute("query_table", {"table": sensitive_table}) == blocked

    scoped = meta.call_tool("query_system_table", {"table": "urls"})
    assert scoped["status"] == "ok"
    assert scoped["items"] == []


def test_build_validate_draft_returns_actionable_report_without_throwing(
    monkeypatch,
    tmp_path,
) -> None:
    from webarchiver.site_ai import agent_draft_validation

    artifacts = {
        "scripts": ["0.py"],
        "codecs": ["0.codec.html"],
        "router": "router.py",
        "live_checks": [
            {
                "url": "https://example.com/item/1",
                "page_type": "item",
                "crawler": "0.py",
                "source_capture_ids": [7],
                "record_types": ["item"],
                "required_fields": ["source_url", "title"],
            }
        ],
    }
    seen: dict[str, object] = {}

    def fail_validation(**kwargs):
        seen.update(kwargs)
        raise agent_draft_validation.DraftValidationError(
            ["0.codec.html: unresolved field"],
            {
                "profile": "webarchiver-agent-draft-validation-v1",
                "status": "failed",
                "issues": ["0.codec.html: unresolved field"],
                "repair_targets": [
                    {
                        "codec": "0.codec.html",
                        "kind": "semantic_name",
                        "field": "region_1",
                    }
                ],
                "repair_targets_total": 1,
                "repair_targets_omitted": 0,
                "repair_target_page": {
                    "offset": 0,
                    "returned": 1,
                    "total": 1,
                    "omitted": 0,
                },
            },
        )

    monkeypatch.setattr(agent_draft_validation, "validate_agent_draft", fail_validation)
    context = _context(phase="build")
    context.package_path = str(tmp_path)
    meta = SiteAiMetaTools(context)

    result = dispatch_meta_tool(meta, "validate_draft", {"artifacts": artifacts})

    assert result["status"] == "failed"
    assert result["issues"] == ["0.codec.html: unresolved field"]
    assert result["repair_targets"] == [
        {
            "codec": "0.codec.html",
            "kind": "semantic_name",
            "field": "region_1",
        }
    ]
    assert seen["draft_root"] == str(tmp_path)
    assert seen["apex_hostname"] == "example.com"
    assert seen["apex_domain_id"] == 1


def test_build_validate_draft_rejects_invalid_finish_artifacts(tmp_path) -> None:
    context = _context(phase="build")
    context.package_path = str(tmp_path)
    result = SiteAiMetaTools(context).call_tool(
        "validate_draft",
        {"artifacts": {"scripts": [], "codecs": [], "router": "router.py"}},
    )

    assert result["status"] == "error"
    assert result["error"] == "invalid_artifacts"
    assert result["issue_count"] >= 3


def test_build_reference_tools_are_read_only_relative_and_paged(tmp_path) -> None:
    reference = tmp_path / "reference"
    (reference / "src").mkdir(parents=True)
    (reference / "src" / "contract.py").write_text(
        "first\nsecond\n",
        encoding="utf-8",
    )
    context = _context(phase="build")
    context.reference_root = str(reference)
    meta = SiteAiMetaTools(context)

    listing = dispatch_meta_tool(
        meta,
        "list_reference_files",
        {"prefix": "src", "limit": 10, "offset": 0},
    )
    root_listing = dispatch_meta_tool(
        meta,
        "list_reference_files",
        {"prefix": "", "limit": 10, "offset": 0},
    )
    page = dispatch_meta_tool(
        meta,
        "read_reference_file",
        {"path": "src/contract.py", "offset": 0, "max_chars": 5},
    )

    assert listing["items"] == [{"path": "src/contract.py", "bytes": 13}]
    assert root_listing["reference_workflow"]["strategy"] == "progressive"
    assert "Full source access remains available" in root_listing[
        "reference_workflow"
    ]["instruction"]
    assert page["text"] == "first"
    assert page["next_offset"] == 5
    assert str(reference) not in json.dumps([listing, page])
    assert SiteAiMetaTools(_context(phase="select")).call_tool(
        "read_reference_file",
        {"path": "src/contract.py"},
    )["error"] == "phase_blocked"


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


def test_author_phase_exposes_no_mcp_tools_or_meta_escape_hatch() -> None:
    context = _context(phase="author")
    meta = SiteAiMetaTools(context)
    definitions = meta.mcp_tool_definitions()
    names = [item["name"] for item in definitions]

    assert AUTHOR_DIRECT_TOOL_NAMES == ()
    assert names == []
    assert meta.list_tools()["tools"] == []

    execute = build_site_ai_tool_executor(context)
    assert execute is not None
    for name in (
        "read_generation_guide",
        "query_artifacts",
        "fetch_artifact_content",
        "assert_codec",
        "profile_codec_holes",
        "scan_codec_relations",
        "validate_codec",
        "induce_page_codec",
        "merge_page_codecs",
    ):
        blocked = {"status": "error", "error": "phase_blocked", "phase": "author", "tool": name}
        assert meta.describe_tool(name) == blocked
        assert meta.call_tool(name, {}) == blocked
        assert execute(name, {}) == blocked
    for name in ("list_tools", "describe_tool", "call_tool"):
        assert dispatch_meta_tool(meta, name, {}) == {
            "status": "error",
            "error": "phase_blocked",
            "phase": "author",
            "tool": name,
        }


@pytest.mark.parametrize("phase", [None, "", "unknown"])
def test_missing_empty_or_unknown_phase_never_grants_tool_access(phase: str | None) -> None:
    assert tool_available_in_phase("validate_codec", phase) is False
    assert tool_available_in_phase("count_apex_evidence", phase) is False
    assert guide_topic_available_in_phase("codec", phase) is False
    assert guide_topic_available_in_phase("evidence", phase) is False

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
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_MCP_REFERENCE_ROOT", "/safe/reference")

    context = build_context_from_env()

    assert context.db is db
    assert context.storage is storage
    assert context.archive_service is archive
    assert context.apex_domain_id == 7
    assert context.apex_hostname == "example.com"
    assert context.phase == "select"
    assert context.reference_root == "/safe/reference"


@pytest.mark.parametrize("phase", [None, "", "not-a-phase"], ids=["missing", "empty", "invalid"])
def test_build_context_from_env_rejects_missing_empty_or_invalid_phase(
    monkeypatch, phase: str | None
) -> None:
    if phase is None:
        monkeypatch.delenv("WEBARCHIVER_SITE_AI_MCP_PHASE", raising=False)
    else:
        monkeypatch.setenv("WEBARCHIVER_SITE_AI_MCP_PHASE", phase)

    with pytest.raises(ValueError, match="phase must be 'build', 'select', 'write', 'author', or 'repair'"):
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
                "started_at",
                "finished_at",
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
                path=f"/valid/{index}",
                original_url=f"https://example.com/valid/{index}",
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
        assert result["ready_for_induction"] is True
        assert all(
            len(group["capture_ids"]) == len(set(group["capture_ids"]))
            for group in result["induction_groups"]
        )
        assert sorted(
            len(group["capture_ids"]) for group in result["induction_groups"]
        ) == [2, 3]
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
        _attach_get_artifact_to_apex(session)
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


def test_fetch_artifact_content_pages_forward_and_rejects_overlapping_ranges() -> None:
    payload = b"abcdefghijklmnopqrstuvwxyz0123456789"

    class Storage:
        def get_bytes(self, key: str) -> bytes:
            assert key == "artifact-pack://1/0/36"
            return payload

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    try:
        session.add(ArtifactFile(id=1, written_bytes=len(payload)))
        session.add(
            Artifact(
                id=7,
                file_id=1,
                offset=0,
                size_bytes=len(payload),
                content_hash="b" * 32,
            )
        )
        _attach_get_artifact_to_apex(session)
        session.commit()
        meta = SiteAiMetaTools(
            SiteAiToolContext(
                db=session,
                apex_domain_id=1,
                apex_hostname="example.com",
                storage=Storage(),
                phase="build",
            )
        )

        first = meta.call_tool(
            "fetch_artifact_content",
            {"artifact_id": 7, "content_type": "text/plain", "max_bytes": 10},
        )
        duplicate = meta.call_tool(
            "fetch_artifact_content",
            {"artifact_id": 7, "content_type": "text/plain", "offset": 5, "max_bytes": 10},
        )
        second = meta.call_tool(
            "fetch_artifact_content",
            {"artifact_id": 7, "content_type": "text/plain", "offset": 10, "max_bytes": 10},
        )

        assert first["text"] == "abcdefghij"
        assert first["next_offset"] == 10
        assert duplicate["error"] == "artifact_range_already_disclosed"
        assert duplicate["suggested_offset"] == 10
        assert second["text"] == "klmnopqrst"
        assert second["offset"] == 10
    finally:
        session.close()
        engine.dispose()


def test_fetch_artifact_content_searches_with_bounded_match_pagination() -> None:
    payload = (
        "prefix "
        + "x" * 500
        + "needle-one "
        + "y" * 500
        + "needle-two "
        + "z" * 500
        + "needle-three suffix"
    ).encode()

    class Storage:
        def get_bytes(self, key: str) -> bytes:
            return payload

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    try:
        session.add(ArtifactFile(id=1, written_bytes=len(payload)))
        session.add(
            Artifact(
                id=7,
                file_id=1,
                offset=0,
                size_bytes=len(payload),
                content_hash="c" * 32,
            )
        )
        _attach_get_artifact_to_apex(session)
        session.commit()
        meta = SiteAiMetaTools(
            SiteAiToolContext(
                db=session,
                apex_domain_id=1,
                apex_hostname="example.com",
                storage=Storage(),
                phase="build",
            )
        )

        first = meta.call_tool(
            "fetch_artifact_content",
            {
                "artifact_id": 7,
                "content_type": "text/plain",
                "query": "needle-",
                "max_matches": 2,
                "context_chars": 30,
            },
        )
        second = meta.call_tool(
            "fetch_artifact_content",
            {
                "artifact_id": 7,
                "content_type": "text/plain",
                "query": "needle-",
                "match_offset": first["next_match_offset"],
                "max_matches": 2,
                "context_chars": 30,
            },
        )

        assert first["mode"] == "search"
        assert first["match_count"] == 3
        assert first["matches_returned"] == 2
        assert first["next_match_offset"] == 2
        assert all(len(item["excerpt"]) <= 68 for item in first["matches"])
        assert [item["match_index"] for item in second["matches"]] == [2]
        assert second["next_match_offset"] is None
    finally:
        session.close()
        engine.dispose()


def test_fetch_artifact_content_projects_embedded_json_paths_compactly() -> None:
    payload = b"""<html><body><script id="__NEXT_DATA__" type="application/json">
    {"props":{"items":[
      {"id":"one","body":"first body","accessToken":"hidden", "url":"https://example.test/x?token=hidden"},
      {"id":"two","body":"second body is intentionally longer than the requested projection budget"}
    ]}}
    </script></body></html>"""

    class Storage:
        def get_bytes(self, key: str) -> bytes:
            return payload

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    try:
        session.add(ArtifactFile(id=1, written_bytes=len(payload)))
        session.add(
            Artifact(
                id=7,
                file_id=1,
                offset=0,
                size_bytes=len(payload),
                content_hash="d" * 32,
            )
        )
        _attach_get_artifact_to_apex(session)
        session.commit()
        meta = SiteAiMetaTools(
            SiteAiToolContext(
                db=session,
                apex_domain_id=1,
                apex_hostname="example.com",
                storage=Storage(),
                phase="build",
            )
        )

        first = meta.call_tool(
            "fetch_artifact_content",
            {
                "artifact_id": 7,
                "content_type": "text/html",
                "json_path": "props.items[]",
                "max_matches": 1,
                "max_value_chars": 160,
            },
        )
        second = meta.call_tool(
            "fetch_artifact_content",
            {
                "artifact_id": 7,
                "content_type": "text/html",
                "json_path": "props.items[]",
                "match_offset": first["next_match_offset"],
                "max_matches": 1,
                "max_value_chars": 64,
            },
        )
        bodies = meta.call_tool(
            "fetch_artifact_content",
            {
                "artifact_id": 7,
                "content_type": "text/html",
                "json_path": "props.items[].body",
            },
        )
        blocked = meta.call_tool(
            "fetch_artifact_content",
            {
                "artifact_id": 7,
                "content_type": "text/html",
                "json_path": "props.items[].accessToken",
            },
        )

        assert first["status"] == "ok"
        assert first["mode"] == "json_projection"
        assert first["json_document_count"] == 1
        assert first["match_count"] == 2
        assert first["matches_returned"] == 1
        assert first["next_match_offset"] == 1
        assert first["matches"][0]["carrier_key"] == "__NEXT_DATA__"
        assert first["matches"][0]["resolved_path"] == "$.props.items[0]"
        assert first["matches"][0]["sensitive_values_redacted"] is True
        assert "accessToken" not in repr(first)
        assert "token=hidden" not in repr(first)
        assert second["matches"][0]["resolved_path"] == "$.props.items[1]"
        assert second["matches"][0]["value_truncated"] is True
        assert [item["value"] for item in bodies["matches"]] == [
            "first body",
            "second body is intentionally longer than the requested projection budget",
        ]
        assert blocked["status"] == "error"
        assert blocked["error"] == "ValueError"
        assert "credential-like" in blocked["message"]
    finally:
        session.close()
        engine.dispose()


def test_fetch_artifact_content_projects_raw_json_document_root() -> None:
    payload = json.dumps(
        {"data": {"items": [{"id": 1}, {"id": 2}]}}
    ).encode()

    class Storage:
        def get_bytes(self, key: str) -> bytes:
            return payload

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    try:
        session.add(ArtifactFile(id=1, written_bytes=len(payload)))
        session.add(
            Artifact(
                id=7,
                file_id=1,
                offset=0,
                size_bytes=len(payload),
                content_hash="e" * 32,
            )
        )
        _attach_get_artifact_to_apex(session)
        session.commit()
        meta = SiteAiMetaTools(
            SiteAiToolContext(
                db=session,
                apex_domain_id=1,
                apex_hostname="example.com",
                storage=Storage(),
                phase="build",
            )
        )

        result = meta.call_tool(
            "fetch_artifact_content",
            {
                "artifact_id": 7,
                "content_type": "application/json",
                "json_path": "data.items[].id",
            },
        )

        assert result["status"] == "ok"
        assert result["json_document_count"] == 1
        assert [item["value"] for item in result["matches"]] == [1, 2]
        assert [item["resolved_path"] for item in result["matches"]] == [
            "$.data.items[0].id",
            "$.data.items[1].id",
        ]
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
