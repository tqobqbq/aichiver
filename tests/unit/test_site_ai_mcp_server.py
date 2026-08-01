from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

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
from webarchiver.site_ai import tools as site_ai_tools
from webarchiver.site_ai.mcp_meta import (
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION,
    META_TOOL_DEFINITIONS,
    SiteAiMetaTools,
    dispatch_meta_tool,
)
from webarchiver.site_ai.mcp_server import build_context_from_env, handle_request, serve
from webarchiver.site_ai.induction_state import (
    INDUCTION_STATE_ENV,
    INDUCTION_STATE_PROFILE,
    write_induction_state,
)
from webarchiver.site_ai.tool_catalog import (
    BUILD_DIRECT_TOOL_NAMES,
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    autonomous_tool_prompt_hint,
)
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.tools import (
    SiteAiToolContext,
    build_site_ai_tool_executor,
    guide_topic_available_in_phase,
    site_ai_tool_definitions,
    tool_available_in_phase,
)


def _context(*, phase: str | None = "build") -> SiteAiToolContext:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    return SiteAiToolContext(
        db=session, apex_domain_id=1, apex_hostname="example.com",
        phase=phase, storage=None, archive_service=None, package_path=None, script_table_names=(),
    )


def _meta(*, phase: str = "build") -> SiteAiMetaTools:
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
    assert set(BUILD_DIRECT_TOOL_NAMES).isdisjoint(names)
    assert all(set(t) == {"name", "summary"} for t in listing["tools"])  # cheap menu, no schemas

    guide = meta.call_tool("read_generation_guide", {"topic": "codec"})
    assert guide["status"] == "ok"
    assert guide["version"] == "site-ai-generation-guide-v68"
    assert "common_shape" in guide["content"]
    index = meta.call_tool(
        "read_generation_guide", {"topic": "index"}
    )
    assert "Use tools in whatever order the evidence requires" in index["content"]
    knowledge = meta.call_tool("read_generation_guide", {"topic": "knowledge"})
    assert "progressive global prompt library" in knowledge["content"]
    assert "Only approved topics are generation input" in knowledge["content"]
    assert "never input from a prior run" in knowledge["content"]
    package = meta.call_tool("read_generation_guide", {"topic": "package"})
    assert "scripts.system.site_script_base" in package["content"]
    assert "Keep URL-distinguishable structures" in package["content"]
    assert (
        "capture_result is a CaptureResult object, never a mapping"
        in package["content"]
    )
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
    ] == "invalid_tool_arguments"
    assert meta.call_tool("read_generation_guide", {"topic": "unknown"})[
        "error"
    ] == "invalid_tool_arguments"
    assert meta.call_tool("read_generation_guide", {})["topic"] == "index"
    assert meta.call_tool("read_generation_guide", {"topic": "crawler"})["topic"] == "package"
    assert meta.call_tool("read_generation_guide", {"topic": "validation"})["topic"] == "finish"

    described = meta.describe_tool("count_apex_evidence")
    assert described["parameters"]["type"] == "object"
    validate = meta.describe_tool("validate_codec")
    assert set(validate["parameters"]["properties"]) == {
        "codec_path",
        "capture_ids",
        "contract_offset",
        "contract_limit",
    }
    induce = meta.describe_tool("induce_page_codec")
    assert set(induce["parameters"]["properties"]) == {
        "capture_ids",
        "output_path",
        "overwrite",
    }
    profile = meta.describe_tool("profile_codec_holes")
    assert profile["parameters"]["properties"]["fields"]["maxItems"] == 12
    assert meta.call_tool("validate_codec", {})["error"] == "invalid_tool_arguments"
    assert meta.describe_tool("nope")["error"] == "unknown_tool"

    called = meta.call_tool("count_apex_evidence", {})
    assert called["status"] == "ok"
    assert called["url_count"] == 0
    assert meta.call_tool("nope", {})["error"] == "unknown_tool"


def test_merge_page_codecs_mcp_uses_draft_paths_cas_and_compact_output(
    tmp_path,
) -> None:
    first = to_codec_html(
        Template(parts=["<article><h1>", Hole(field="title"), "</h1></article>"])
    )
    second = to_codec_html(
        Template(parts=["<section><p>", Hole(field="body"), "</p></section>"])
    )
    (tmp_path / "0.codec.html").write_text(first, encoding="utf-8")
    (tmp_path / "1.codec.html").write_text(second, encoding="utf-8")
    context = _context(phase="build")
    context.package_path = str(tmp_path)
    meta = SiteAiMetaTools(context)

    described = meta.describe_tool("merge_page_codecs")
    schema = described["parameters"]
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["forms", "output_path"]
    assert set(schema["properties"]) == {
        "forms",
        "output_path",
        "expected_sha256",
    }
    assert schema["properties"]["forms"]["minItems"] == 2
    assert schema["properties"]["forms"]["maxItems"] == 8
    assert schema["properties"]["forms"]["items"]["additionalProperties"] is False
    assert schema["properties"]["expected_sha256"]["default"] == "absent"
    assert "No codec text is exposed" in described["description"]

    legacy = meta.call_tool(
        "merge_page_codecs",
        {
            "codecs": ["sensitive-inline-codec"],
            "form_names": ["sensitive-form-name"],
        },
    )
    assert legacy["error"] == "invalid_tool_arguments"
    assert "sensitive-inline-codec" not in json.dumps(legacy)
    assert "sensitive-form-name" not in json.dumps(legacy)

    result = dispatch_meta_tool(
        meta,
        "call_tool",
        {
            "name": "merge_page_codecs",
            "arguments": {
                "forms": [
                    {"codec_path": "0.codec.html", "form_name": "article"},
                    {"codec_path": "1.codec.html", "form_name": "section"},
                ],
                "output_path": "2.codec.html",
            },
        },
    )

    assert result["status"] == "ok"
    assert result["codec_path"] == "2.codec.html"
    assert result["action"] == "created"
    assert result["form_names"] == ["article", "section"]
    assert "codec_html" not in result
    assert "region_digest" not in result
    assert first not in json.dumps(result)
    assert second not in json.dumps(result)
    assert len(json.dumps(result).encode()) < 4_096
    assert (tmp_path / "2.codec.html").is_file()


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
    assert "TOOL MAP" in prompt_hint
    assert "tools.mcp__webarchiver__<name>" in prompt_hint
    assert "inspect_apex_evidence({})" in prompt_hint
    assert "list_fetch_routes({})" in prompt_hint
    assert "read_notes({})" in prompt_hint
    assert "list_reference_files({})" in prompt_hint
    assert "read_generation_guide({})" in prompt_hint
    assert "index, evidence, knowledge, codec, package, plans, finish" in prompt_hint
    assert "tools.apply_patch" not in prompt_hint
    assert "tools.exec_command" not in prompt_hint
    assert "Shell paths stay inside draft" not in prompt_hint
    for name in (
        "list_draft_files",
        "read_draft_files",
        "write_draft_files",
        "delete_draft_files",
    ):
        assert name in prompt_hint
    assert "merge_page_codecs" in BUILD_DIRECT_TOOL_NAMES
    assert "merge_page_codecs" in prompt_hint
    assert "without scanning ALL_TOOLS or the runtime registry" in prompt_hint
    for name in (BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME, *BUILD_DIRECT_TOOL_NAMES):
        assert name in prompt_hint
    assert prompt_hint.index(BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME) < prompt_hint.index(
        BUILD_DIRECT_TOOL_NAMES[0]
    )

    direct = {item["name"]: item for item in meta.mcp_tool_definitions()}
    assert "WRITE" not in direct["induce_page_codec"]["description"]
    write_item = direct["write_draft_files"]["inputSchema"]["properties"][
        "files"
    ]["items"]
    assert write_item["required"] == ["path", "content"]
    expected_digest = write_item["properties"]["expected_sha256"]
    assert expected_digest["pattern"] == "^(?:absent|[0-9a-f]{64})$"
    assert expected_digest["default"] == "absent"
    assert "Omit only to create" in expected_digest["description"]
    delete_item = direct["delete_draft_files"]["inputSchema"]["properties"][
        "files"
    ]["items"]
    assert delete_item["required"] == ["path", "expected_sha256"]
    assert delete_item["properties"]["expected_sha256"]["pattern"] == (
        "^[0-9a-f]{64}$"
    )
    assert "same-number crawler/codec pair" in direct["delete_draft_files"][
        "description"
    ]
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
    assert set(direct["read_reference_file"]["inputSchema"]["properties"]) == {
        "path",
        "symbol",
        "offset",
        "max_chars",
    }
    assert direct["search_reference_files"]["inputSchema"]["required"] == [
        "query"
    ]
    assert set(
        direct["search_reference_files"]["inputSchema"]["properties"]
    ) == {"query", "prefix", "limit", "offset"}
    assert set(direct["induce_page_codec"]["inputSchema"]["properties"]) == {
        "capture_ids",
        "output_path",
        "overwrite",
    }
    assert direct["induce_page_codec"]["inputSchema"]["properties"]["overwrite"][
        "default"
    ] is False
    assert "stronger samples" in direct["induce_page_codec"]["description"]
    assert "query or fragment variants" in direct["induce_page_codec"][
        "description"
    ]
    merge = direct["merge_page_codecs"]
    assert set(merge["inputSchema"]["properties"]) == {
        "forms",
        "output_path",
        "expected_sha256",
    }
    assert "single-form draft codecs" in merge["description"]
    assert "sharing one route shape" in merge["description"]
    assert "No codec text is exposed" in merge["description"]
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
    focused_relations = dispatch_meta_tool(
        meta,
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
    assert "detail" not in focused_relations["arguments"]
    meta._execute = original_execute
    artifacts_schema = direct["validate_draft"]["inputSchema"]["properties"][
        "artifacts"
    ]
    validate_description = direct["validate_draft"]["description"]
    assert 'validate_draft({"artifacts": {...}})' in validate_description
    assert '"pagination":{"next_url_field":"...","target_crawler":"N.py"}' in (
        validate_description
    )
    assert "live-check or tool top level" in validate_description
    assert artifacts_schema["required"] == [
        "scripts",
        "codecs",
        "router",
        "active_crawl",
        "live_checks",
        "knowledge",
    ]
    knowledge_schema = artifacts_schema["properties"]["knowledge"]
    assert knowledge_schema["oneOf"] == [
        {"required": ["updated_topics"]},
        {"required": ["no_candidate_reason"]},
    ]
    assert knowledge_schema["properties"]["updated_topics"]["minItems"] == 1
    assert knowledge_schema["properties"]["updated_topics"]["uniqueItems"] is True
    assert knowledge_schema["properties"]["no_candidate_reason"]["minLength"] == 1
    assert "default" not in knowledge_schema["properties"]["updated_topics"]
    assert "default" not in knowledge_schema["properties"]["no_candidate_reason"]
    check_schema = artifacts_schema["properties"]["live_checks"]["items"]
    assert "reason" in check_schema["required"]
    assert check_schema["properties"]["reason"]["minLength"] == 1
    assert "default" not in check_schema["properties"]["reason"]
    assert "expected_media_count_field" in check_schema["properties"]
    execute_schema = direct["execute_live_check"]
    assert execute_schema["inputSchema"]["required"] == ["checks"]
    assert "stateless" in execute_schema["description"].casefold()
    assert "listing discovery/pagination" in execute_schema["description"]
    assert "runtime-enriched primary content" in execute_schema["description"]
    assert "expect_media=true" in execute_schema["description"]
    assert "repeated after later changes" in execute_schema["description"]
    assert '{"checks": [<objects>]}' in execute_schema["inputSchema"]["properties"][
        "checks"
    ]["description"]
    plan_schema = direct["execute_plan_check"]
    assert plan_schema["inputSchema"]["required"] == ["plans"]
    assert plan_schema["inputSchema"]["properties"]["plans"]["minProperties"] == 1
    assert "rollback-only" in plan_schema["description"]
    update_schema = direct["update_notes"]["inputSchema"]
    assert update_schema["required"] == ["path", "content"]
    assert "default" not in update_schema["properties"]["path"]

    evidence = dispatch_meta_tool(
        meta,
        BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
        {},
    )
    assert evidence["status"] == "ok"
    assert evidence["html_capture_ids"] == []
    assert evidence["ready_for_induction"] is False


def test_direct_delete_draft_files_dispatches_with_listed_hash(tmp_path: Path) -> None:
    (tmp_path / "router.py").write_text("route = 1\n", encoding="utf-8")
    context = _context()
    context.package_path = str(tmp_path)
    meta = SiteAiMetaTools(context)

    listed = dispatch_meta_tool(meta, "list_draft_files", {})
    result = dispatch_meta_tool(
        meta,
        "delete_draft_files",
        {
            "files": [
                {
                    "path": "router.py",
                    "expected_sha256": listed["items"][0]["sha256"],
                }
            ]
        },
    )

    assert result["status"] == "ok"
    assert result["items"][0]["path"] == "router.py"
    assert not (tmp_path / "router.py").exists()


def test_direct_write_capability_error_is_actionable_and_path_safe(
    tmp_path: Path,
) -> None:
    context = _context()
    context.package_path = str(tmp_path)

    result = dispatch_meta_tool(
        SiteAiMetaTools(context),
        "write_draft_files",
        {
            "files": [
                {
                    "path": "0.py",
                    "content": (
                        "def query_text(url):\n"
                        "    return urlsplit(url).query\n"
                    ),
                }
            ]
        },
    )

    assert result["status"] == "error"
    assert "parse_qs(urlsplit(url)[3])" in result["message"]
    assert str(tmp_path) not in json.dumps(result)
    assert list(tmp_path.iterdir()) == []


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
        "plans": {"plans.py:incremental": 900},
        "active_crawl": {
            "worthwhile": True,
            "evidence": "stable freshness ordering supports incremental discovery",
        },
        "live_checks": [
                {
                    "url": "https://example.com/item/1",
                    "page_type": "item",
                    "page_role": "listing",
                    "crawler": "0.py",
                    "source_capture_ids": [7],
                    "record_types": ["item"],
                    "required_fields": [
                        "source_url",
                        "title",
                        "inline_items",
                        "is_terminal",
                    ],
                    "inline_entity_fields": ["inline_items"],
                    "pagination": {"terminal_field": "is_terminal"},
                    "reason": "representative listing route",
                }
        ],
        "knowledge": {"no_candidate_reason": "no reusable lesson"},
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
    context.codec_induction_evidence = {
        "0.codec.html": (
            {
                "structure_group_id": "structure-test",
                "capture_ids": (11, 12),
                "instance_urls": (
                    "https://example.com/items/11",
                    "https://example.com/items/12",
                ),
            },
        )
    }
    context.codec_induction_certifications = {}
    meta = SiteAiMetaTools(context)

    result = dispatch_meta_tool(meta, "validate_draft", {"artifacts": artifacts})

    assert result["status"] == "failed"
    assert seen["induction_state"] == {
        "profile": INDUCTION_STATE_PROFILE,
        "evidence": context.codec_induction_evidence,
        "certifications": {},
    }
    assert result["issues"] == ["0.codec.html: unresolved field"]
    assert result["repair_targets"] == [
        {
            "codec": "0.codec.html",
            "kind": "semantic_name",
            "field": "region_1",
        }
    ]
    assert result["live_check_request"] == {
        "checks": [
            {
                "url": "https://example.com/item/1",
                "page_type": "item",
                "page_role": "listing",
                "crawler": "0.py",
                "source_capture_ids": [7],
                "record_types": ["item"],
                "required_fields": [
                    "source_url",
                    "title",
                    "inline_items",
                    "is_terminal",
                ],
                "primary_content_fields": [],
                "min_records": 1,
                "expect_media": False,
                "media_fields": [],
                "inline_entity_fields": ["inline_items"],
                "pagination": {"terminal_field": "is_terminal"},
                "reason": "representative listing route",
            }
        ]
    }
    assert "stateless" in result["live_check_instruction"]
    assert "every check must pass" in result["live_check_instruction"]
    assert "Decide whether" not in result["live_check_instruction"]
    assert result["plan_check_request"] == {
        "plans": {"plans.py:incremental": 900}
    }
    assert "rollback-only" in result["plan_check_instruction"]
    assert seen["draft_root"] == str(tmp_path)
    assert seen["apex_hostname"] == "example.com"
    assert seen["apex_domain_id"] == 1


def test_execute_live_check_is_stateless_and_repeatable_with_complete_batch(
    monkeypatch,
    tmp_path,
) -> None:
    from webarchiver.site_ai import draft_live_gate, mcp_meta, tool_live_fetch

    seen: dict[str, object] = {}
    batches: list[list[str]] = []

    def run_batch(db, **kwargs):
        seen["db"] = db
        seen.update(kwargs)
        batches.append([check.url for check in kwargs["checks"]])
        return {"status": "ok", "check_count": len(kwargs["checks"])}

    monkeypatch.setattr(tool_live_fetch, "live_explore_enabled", lambda: True)
    monkeypatch.setattr(draft_live_gate, "run_draft_live_gate", run_batch)
    context = _context(phase="build")
    context.package_path = str(tmp_path)
    execute = build_site_ai_tool_executor(context)
    assert execute is not None
    checks = [
        {
            "url": f"https://example.com/items/{index}",
            "page_type": "item",
            "page_role": "other",
            "crawler": f"{index}.py",
            "source_capture_ids": [index + 1],
            "record_types": ["item"],
            "required_fields": ["source_url", "title"],
            "reason": "representative route",
        }
        for index in range(2)
    ]

    result = execute("execute_live_check", {"checks": checks})
    repeated = execute("execute_live_check", {"checks": checks})

    assert result == {"status": "ok", "check_count": 2}
    assert repeated == result
    assert batches == [
        ["https://example.com/items/0", "https://example.com/items/1"],
        ["https://example.com/items/0", "https://example.com/items/1"],
    ]
    assert [check.url for check in seen["checks"]] == [
        "https://example.com/items/0",
        "https://example.com/items/1",
    ]
    assert seen["draft_root"] == str(tmp_path)
    assert seen["apex_hostname"] == "example.com"
    invalid = execute("execute_live_check", {"checks": []})
    assert invalid["error"] == "invalid_checks"
    assert invalid["issues"][0]["path"] == "checks"
    assert "non-empty {checks: [LiveCheck, ...]}" in mcp_meta._BUILD_DIRECT_DESCRIPTIONS[
        "execute_live_check"
    ]
    assert "must pass" in mcp_meta._BUILD_DIRECT_DESCRIPTIONS[
        "execute_live_check"
    ]


def test_execute_plan_check_is_explicit_and_rollback_only(
    monkeypatch,
    tmp_path,
) -> None:
    from webarchiver.site_ai import draft_plan_gate, mcp_meta, tool_live_fetch

    seen: dict[str, object] = {}

    def run_plans(db, **kwargs):
        seen["db"] = db
        seen.update(kwargs)
        return {"status": "ok", "passed": True, "plans": []}

    monkeypatch.setattr(tool_live_fetch, "live_explore_enabled", lambda: True)
    monkeypatch.setattr(draft_plan_gate, "run_draft_plan_gate", run_plans)
    context = _context(phase="build")
    context.package_path = str(tmp_path)
    execute = build_site_ai_tool_executor(context)
    assert execute is not None
    plans = {
        "plans.py:incremental": {
            "interval_seconds": 900,
            "max_run_seconds": 30,
        }
    }

    result = execute("execute_plan_check", {"plans": plans})

    assert result == {"status": "ok", "passed": True, "plans": []}
    assert seen["plans"] == plans
    assert seen["draft_root"] == str(tmp_path)
    assert seen["apex_hostname"] == "example.com"
    invalid = execute("execute_plan_check", {"plans": {}})
    assert invalid["error"] == "invalid_plans"
    assert invalid["issues"][0]["path"] == "plans"
    assert "rollback-only" in mcp_meta._BUILD_DIRECT_DESCRIPTIONS[
        "execute_plan_check"
    ]


def test_build_validate_draft_returns_one_bounded_repair_batch(
    monkeypatch,
    tmp_path,
) -> None:
    from webarchiver.site_ai import agent_draft_validation

    artifacts = {
        "scripts": ["0.py"],
        "codecs": ["0.codec.html"],
        "router": "router.py",
        "active_crawl": {
            "worthwhile": False,
            "reason": "no evidence-backed periodic discovery value",
        },
        "live_checks": [
                {
                    "url": "https://example.com/item/1",
                    "page_type": "item",
                    "page_role": "listing",
                    "crawler": "0.py",
                    "source_capture_ids": [7],
                    "record_types": ["item"],
                    "required_fields": [
                        "source_url",
                        "title",
                        "inline_items",
                        "is_terminal",
                    ],
                    "inline_entity_fields": ["inline_items"],
                    "pagination": {"terminal_field": "is_terminal"},
                    "reason": "representative listing route",
                }
        ],
        "knowledge": {"no_candidate_reason": "no reusable lesson"},
    }
    targets = [
        {
            "codec": "0.codec.html",
            "kind": "resolve_generic_field",
            "field": f"region_{index}",
        }
        for index in range(65)
    ]

    def fail_validation(**_kwargs):
        raise agent_draft_validation.DraftValidationError(
            ["0.codec.html: unresolved fields"],
            {
                "status": "failed",
                "issues": ["0.codec.html: unresolved fields"],
                "repair_targets": targets,
                "repair_targets_total": len(targets),
                "repair_targets_omitted": 0,
                "repair_target_page": {
                    "limit": 128,
                    "returned": len(targets),
                    "total": len(targets),
                    "omitted": 0,
                },
            },
        )

    monkeypatch.setattr(agent_draft_validation, "validate_agent_draft", fail_validation)
    context = _context(phase="build")
    context.package_path = str(tmp_path)

    result = dispatch_meta_tool(
        SiteAiMetaTools(context),
        "validate_draft",
        {"artifacts": artifacts},
    )

    assert len(result["repair_targets"]) == 24
    assert result["repair_targets"][0]["field"] == "region_0"
    assert result["repair_targets"][-1]["field"] == "region_23"
    assert result["repair_targets_returned"] == 24
    assert result["repair_targets_omitted_from_response"] == 41


def test_bounded_validation_report_stratifies_repair_targets_deterministically() -> None:
    targets = [
        {
            "codec": "0.codec.html",
            "kind": "resolve_generic_field",
            "field": f"target_{index}",
            "private_payload": f"must-not-cross-{index}",
        }
        for index in range(30)
    ]
    targets.extend(
        {
            "codec": "0.codec.html",
            "kind": "historical_drift",
            "field": f"target_{index}",
        }
        for index in range(30, 34)
    )
    targets.extend(
        {
            "codec": "1.codec.html",
            "kind": "resolve_generic_field",
            "field": f"target_{index}",
        }
        for index in range(34, 38)
    )
    targets.extend(
        {
            "file": "router.py",
            "kind": "router_contract",
            "field": f"target_{index}",
        }
        for index in range(38, 40)
    )
    source_report = {
        "status": "failed",
        "repair_targets": targets,
        "repair_targets_total": 50,
        "repair_targets_omitted": 10,
        "repair_target_page": {
            "limit": 40,
            "returned": 40,
            "total": 50,
            "omitted": 10,
        },
    }

    result = site_ai_tools._bounded_draft_validation_report(
        source_report,
        status="failed",
    )
    repeated = site_ai_tools._bounded_draft_validation_report(
        source_report,
        status="failed",
    )

    assert result == repeated
    assert len(result["repair_targets"]) == 24
    assert result["repair_targets_returned"] == 24
    assert result["repair_targets_omitted_from_response"] == 16
    assert result["repair_targets_total"] == 50
    assert result["repair_targets_omitted"] == 10
    assert result["repair_target_page"] == source_report["repair_target_page"]
    selected = result["repair_targets"]
    selected_indexes = [int(row["field"].removeprefix("target_")) for row in selected]
    assert selected_indexes == sorted(selected_indexes)
    assert any(row.get("codec") == "1.codec.html" for row in selected)
    assert any(row.get("file") == "router.py" for row in selected)
    assert any(row.get("kind") == "historical_drift" for row in selected)
    assert all("private_payload" not in row for row in selected)


def test_compact_repair_target_keeps_structure_split_evidence() -> None:
    result = site_ai_tools._compact_repair_target(
        {
            "codec": "0.codec.html",
            "kind": "codec_route_structure_mismatch",
            "field": "listing",
            "drift_kind": "route",
            "reason": "root_anchor_absent",
            "required_action": "create a separate numbered crawler/codec pair",
            "successful_capture_ids": [1, 4],
            "failing_capture_ids": [2, 5],
            "structure_group_id": "structure-example",
            "recommended_capture_ids": [2, 5],
            "expected": "<main><h1>",
            "observed": None,
            "samples": [
                {
                    "index": 1,
                    "capture_id": 2,
                    "url": "https://example.com/cards?page=1",
                },
                {
                    "index": 4,
                    "capture_id": 5,
                    "url": "https://example.com/cards?page=2",
                },
            ],
        }
    )

    assert result["kind"] == "codec_route_structure_mismatch"
    assert result["drift_kind"] == "route"
    assert result["reason"] == "root_anchor_absent"
    assert result["failing_capture_ids"] == [2, 5]
    assert result["recommended_capture_ids"] == [2, 5]
    assert result["samples"] == [
        {
            "index": 1,
            "capture_id": 2,
            "url": "https://example.com/cards?page=1",
        },
        {
            "index": 4,
            "capture_id": 5,
            "url": "https://example.com/cards?page=2",
        },
    ]


def test_compact_router_target_keeps_safe_multi_codec_assignments_and_groups() -> None:
    result = site_ai_tools._compact_repair_target(
        {
            "kind": "router_contract",
            "file": "router.py",
            "error": "router left codecs without samples",
            "required_export": "route_url",
            "allowed_scripts": ["0.py", "1.py"],
            "sample_urls": [
                "https://example.com/items?page=1",
                "https://example.com/cards?page=1",
            ],
            "expected_routes": [
                {
                    "url": "https://example.com/items?page=1",
                    "script": "0.py",
                },
                {
                    "url": "https://example.com/cards?page=1",
                    "script": "1.py",
                },
            ],
            "structure_groups": [
                {
                    "group_id": "structure-items",
                    "route_pattern": "https://example.com/items",
                    "capture_ids": [1, 4],
                    "recommended_capture_ids": [1, 4],
                    "sample_urls": ["https://example.com/items?page=1"],
                },
                {
                    "group_id": "structure-cards",
                    "route_pattern": "https://example.com/cards",
                    "capture_ids": [2, 5],
                    "recommended_capture_ids": [2, 5],
                    "sample_urls": ["https://example.com/cards?page=1"],
                },
            ],
            "required_action": "split the evidence-backed route groups",
            "replace_entire_file": True,
        }
    )

    assert result["file"] == "router.py"
    assert result["required_export"] == "route_url"
    assert result["allowed_scripts"] == ["0.py", "1.py"]
    assert [row["script"] for row in result["expected_routes"]] == [
        "0.py",
        "1.py",
    ]
    assert [row["group_id"] for row in result["structure_groups"]] == [
        "structure-items",
        "structure-cards",
    ]
    assert result["replace_entire_file"] is True
    assert result["required_action"] == "split the evidence-backed route groups"


def test_compact_repair_target_keeps_fallback_shape_and_nested_codec_span() -> None:
    result = site_ai_tools._compact_repair_target(
        {
            "codec": "0.codec.html",
            "codec_sha256": "a" * 64,
            "kind": "historical_sample_failure",
            "sample": {
                "index": 3,
                "capture_id": 9,
                "url": "https://example.com/items/9",
            },
            "error": "round trip failed",
            "round_trip_difference": {"reason": "unmasked_mismatch"},
            "common_shape": [["open", "main"], ["close", "main"]],
            "profiled_values": 2,
            "codec_span": {
                "file": "0.codec.html",
                "field": "title",
                "match_kind": "direct",
                "occurrence_count": 1,
                "spans": [
                    {
                        "match_start": 10,
                        "match_end": 20,
                        "excerpt": "<h1>{{title}}</h1>",
                        "sha256": "b" * 64,
                    }
                ],
            },
        }
    )

    assert result["codec_sha256"] == "a" * 64
    assert result["sample"]["capture_id"] == 9
    assert result["round_trip_difference"] == {"reason": "unmasked_mismatch"}
    assert result["common_shape"] == [["open", "main"], ["close", "main"]]
    assert result["profiled_values"] == 2
    assert result["codec_span"]["match_kind"] == "direct"
    assert result["codec_span"]["spans"][0]["match_start"] == 10


def test_bounded_validation_report_keeps_compact_primary_and_source_provenance() -> None:
    report = site_ai_tools._bounded_draft_validation_report(
        {
            "status": "failed",
            "primary_content_evidence": [
                {
                    "codec": "0.codec.html",
                    "crawler": "0.py",
                    "url": "https://example.com/items/1",
                    "issues": ["primary content missing"],
                }
            ],
            "source_capture_provenance": {
                "profile": "webarchiver-source-capture-provenance-v1",
                "result_schema_version": 2,
                "passed": False,
                "issue_count": 1,
                "counts": {"check_count": 1, "invalid_capture_count": 1},
                "reason_counts": {"route_mismatch": 1},
                "checks": [
                    {
                        "url": "https://example.com/private-not-needed",
                        "crawler": "0.py",
                        "declared_capture_ids": [1, 2],
                        "runtime_enrichment_fields": ["body"],
                        "primary": [
                            {
                                "capture_id": 1,
                                "content_type": "text/html",
                                "url": "https://example.com/items/1",
                            }
                        ],
                        "auxiliary": [],
                        "invalid": [
                            {
                                "capture_id": 2,
                                "content_type": "application/json",
                                "reason": "route_mismatch",
                                "url": "https://example.com/private-not-needed",
                            }
                        ],
                        "issues": ["route_mismatch"],
                        "counts": {"declared": 2, "primary": 1, "invalid": 1},
                        "passed": False,
                    }
                ],
            },
        },
        status="failed",
    )

    assert report["primary_content_evidence"][0]["issues"] == [
        "primary content missing"
    ]
    provenance = report["source_capture_provenance"]
    assert provenance["reason_counts"] == {"route_mismatch": 1}
    assert provenance["checks"][0]["declared_capture_ids"] == [1, 2]
    assert provenance["checks"][0]["invalid"] == [
        {
            "capture_id": 2,
            "content_type": "application/json",
            "reason": "route_mismatch",
        }
    ]
    assert "private-not-needed" not in json.dumps(provenance)


def test_build_validate_draft_rejects_invalid_finish_artifacts(tmp_path) -> None:
    context = _context(phase="build")
    context.package_path = str(tmp_path)
    result = SiteAiMetaTools(context).call_tool(
        "validate_draft",
        {"artifacts": {"scripts": [], "codecs": [], "router": "router.py"}},
    )

    assert result["status"] == "error"
    assert result["error"] == "invalid_tool_arguments"
    assert result["category"] == "validation_error"
    assert "missing required property 'active_crawl'" in result["message"]
    listing = result["expected_shape"]["artifacts"]["live_checks"][0]
    assert listing["pagination"] == {
        "next_url_field": "next_url",
        "target_crawler": "N.py",
    }
    assert "next_url_field" not in listing
    assert "target_crawler" not in listing


def test_validate_draft_top_level_shape_error_shows_artifacts_wrapper(
    tmp_path,
) -> None:
    context = _context(phase="build")
    context.package_path = str(tmp_path)
    result = SiteAiMetaTools(context).call_tool(
        "validate_draft",
        {"scripts": ["N.py"], "live_checks": [{"next_url_field": "next_url"}]},
    )

    assert result["status"] == "error"
    assert result["error"] == "invalid_tool_arguments"
    assert result["required_properties"] == ["artifacts"]
    expected = result["expected_shape"]
    assert set(expected) == {"artifacts"}
    assert expected["artifacts"]["live_checks"][0]["pagination"] == {
        "next_url_field": "next_url",
        "target_crawler": "N.py",
    }


def test_build_reference_tools_are_read_only_relative_and_paged(tmp_path) -> None:
    from webarchiver.site_ai.agent_reference import build_agent_reference_tree

    reference = tmp_path / "reference"
    build_agent_reference_tree(Path(__file__).resolve().parents[2], reference)
    context = _context(phase="build")
    context.reference_root = str(reference)
    meta = SiteAiMetaTools(context)

    listing = dispatch_meta_tool(
        meta,
        "list_reference_files",
        {"prefix": "docs", "limit": 10, "offset": 0},
    )
    root_listing = dispatch_meta_tool(
        meta,
        "list_reference_files",
        {"prefix": "", "limit": 10, "offset": 0},
    )
    page = dispatch_meta_tool(
        meta,
        "read_reference_file",
        {"path": "docs/script-runtime.md", "offset": 0, "max_chars": 5},
    )
    symbol = dispatch_meta_tool(
        meta,
        "read_reference_file",
        {
            "path": "scripts/system/site_script_base.py",
            "symbol": "SiteScript",
        },
    )
    search = dispatch_meta_tool(
        meta,
        "search_reference_files",
        {
            "query": "SiteAiToolContext",
            "prefix": "src/webarchiver/site_ai",
            "limit": 10,
        },
    )

    assert listing["profile"] == "webarchiver-site-ai-production-source-snapshot-v22"
    assert any(item["path"] == "docs/script-runtime.md" for item in listing["items"])
    assert root_listing["reference_workflow"]["strategy"] == "progressive"
    assert "complete clean-room production source" in root_listing[
        "reference_workflow"
    ]["instruction"]
    assert len(page["text"]) == 5
    assert page["next_offset"] == 5
    assert "SiteScript" in symbol["text"]
    assert search["matched_file_count"] >= 1
    assert any(
        item["path"].startswith("src/webarchiver/site_ai/")
        for item in search["items"]
    )
    assert symbol["symbol"] == "SiteScript"
    assert str(reference) not in json.dumps([listing, page, symbol])


@pytest.mark.parametrize(
    "context",
    [
        None,
        SimpleNamespace(),
        *(SimpleNamespace(phase=phase) for phase in (None, "", "select", "write", "author", "repair", "unknown")),
    ],
)
def test_missing_or_non_build_context_is_rejected(context: object | None) -> None:
    with pytest.raises(ValueError, match="autonomous build context"):
        SiteAiMetaTools(context)

def test_build_context_from_env_is_always_build_scoped(monkeypatch) -> None:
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
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_MCP_REFERENCE_ROOT", "/safe/reference")
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_MCP_CANDIDATE_KNOWLEDGE_BASELINE",
        '{"candidate/principles/retries.md":"digest-before-session"}',
    )

    context = build_context_from_env()

    assert context.db is db
    assert context.storage is storage
    assert context.archive_service is archive
    assert context.apex_domain_id == 7
    assert context.apex_hostname == "example.com"
    assert context.phase == "build"
    assert context.reference_root == "/safe/reference"
    assert context.candidate_knowledge_baseline == {
        "candidate/principles/retries.md": "digest-before-session"
    }


def test_new_mcp_process_restores_persisted_induction_state(tmp_path: Path) -> None:
    state_path = tmp_path / "host-private" / "induction.json"
    write_induction_state(
        state_path,
        {
            "profile": INDUCTION_STATE_PROFILE,
            "evidence": {
                "0.codec.html": [
                    {
                        "structure_group_id": "structure-test",
                        "capture_ids": [11, 12],
                        "instance_urls": [
                            "https://example.test/items/11",
                            "https://example.test/items/12",
                        ],
                    }
                ]
            },
            "certifications": {
                "0.codec.html": {
                    "codec_sha256": "a" * 64,
                    "evidence_sha256": "b" * 64,
                }
            },
        },
    )
    repo = Path(__file__).resolve().parents[2]
    child_code = """
import json
from webarchiver.site_ai.mcp_server import build_context_from_env

context = build_context_from_env()
print(json.dumps({
    "evidence_names": sorted(context.codec_induction_evidence),
    "group_count": len(context.codec_induction_evidence["0.codec.html"]),
    "certification_keys": sorted(
        context.codec_induction_certifications["0.codec.html"]
    ),
    "state_path_configured": context.induction_state_path is not None,
}, sort_keys=True))
context.db.close()
"""
    child_env = dict(os.environ)
    child_env.pop("WEBARCHIVER_SITE_AI_MCP_PHASE", None)
    child_env.update(
        {
            INDUCTION_STATE_ENV: str(state_path),
            "PYTHONPATH": os.pathsep.join((str(repo / "src"), str(repo))),
            "WEBARCHIVER_DATABASE_URL": "sqlite+pysqlite:///:memory:",
            "WEBARCHIVER_LOCAL_ARTIFACT_ROOT": str(tmp_path / "artifacts"),
            "WEBARCHIVER_SITE_AI_MCP_APEX_ID": "7",
            "WEBARCHIVER_SITE_AI_MCP_APEX_HOSTNAME": "example.test",
        }
    )

    child = subprocess.run(
        [sys.executable, "-c", child_code],
        cwd=repo,
        env=child_env,
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )

    assert json.loads(child.stdout) == {
        "evidence_names": ["0.codec.html"],
        "group_count": 1,
        "certification_keys": ["codec_sha256", "evidence_sha256"],
        "state_path_configured": True,
    }


@pytest.mark.parametrize("legacy_phase", ["", "build", "select"])
def test_build_context_rejects_legacy_phase_before_initializing_services(
    monkeypatch,
    legacy_phase: str,
) -> None:
    import webarchiver.application.archive_service as archive_service
    import webarchiver.db.session as db_session
    import webarchiver.storage.factory as storage_factory

    def unexpected_initialization():
        raise AssertionError("legacy phase must fail before service initialization")

    monkeypatch.setattr(db_session, "SessionLocal", unexpected_initialization)
    monkeypatch.setattr(
        storage_factory,
        "build_artifact_storage",
        unexpected_initialization,
    )
    monkeypatch.setattr(archive_service, "ArchiveService", unexpected_initialization)
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_MCP_PHASE", legacy_phase)

    with pytest.raises(ValueError, match="MCP_PHASE is no longer supported"):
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
    assert dispatch_meta_tool(meta, "bogus", {})["error"] == "unknown_tool"


def test_direct_build_evidence_is_bounded_and_never_returns_html() -> None:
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
                phase="build",
            )
        )

        result = dispatch_meta_tool(
            meta,
            BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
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


def test_direct_build_evidence_returns_induction_ready_capture_ids() -> None:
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
                phase="build",
            )
        )

        result = dispatch_meta_tool(
            meta,
            BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
            {},
        )

        assert result["status"] == "ok"
        assert result["html_capture_ids"] == expected
        assert result["ready_for_induction"] is True
        assert all(
            len(group["capture_ids"]) == len(set(group["capture_ids"]))
            for group in result["induction_groups"]
        )
        assert sorted(
            len(group["capture_ids"]) for group in result["induction_groups"]
        ) == [2, 3]
        assert len(result["html_captures"]) == 3
        encoded = json.dumps(result)
        assert len(encoded) < 8_000
        assert "preview" not in encoded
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
                phase="build",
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
        BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
        *BUILD_DIRECT_TOOL_NAMES,
        *[d["name"] for d in META_TOOL_DEFINITIONS],
    ]

    called = handle_request(meta, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_tools", "arguments": {}}})
    payload = json.loads(called["result"]["content"][0]["text"])
    assert "tools" in payload

    assert handle_request(meta, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    unknown = handle_request(meta, {"jsonrpc": "2.0", "id": 9, "method": "bogus/method"})
    assert unknown["error"]["code"] == -32601


def test_handle_request_enforces_direct_and_nested_tool_schemas_without_value_echo() -> None:
    meta = _meta()
    cases = [
        (
            "read_generation_guide",
            {"topic": "sensitive-unknown-topic"},
            {"must be one of", '"index"', '"finish"'},
            {"sensitive-unknown-topic"},
        ),
        (
            "edit_codec_contract",
            {
                "codec_path": "0.codec.html",
                "field_actions": [
                    {
                        "action": "rename",
                        "field": "sensitive-field-value",
                        "to": "sensitive-target-value",
                    }
                ],
            },
            {"new_field", "'to'"},
            {"sensitive-field-value", "sensitive-target-value"},
        ),
        (
            "edit_codec_contract",
            {"codec_path": "0.codec.html", "field_actions": [{}]},
            {"'action'"},
            set(),
        ),
        (
            "edit_codec_contract",
            {"codec_path": "0.codec.html"},
            {"requires one of", "'contract'", "'field_actions'"},
            set(),
        ),
        (
            "edit_codec_contract",
            {
                "codec_path": "0.codec.html",
                "contract_updates": {"private": "sensitive-contract-value"},
            },
            {"'contract_updates'"},
            {"sensitive-contract-value"},
        ),
        (
            "call_tool",
            {
                "name": "edit_codec_contract",
                "arguments": {
                    "codec_path": "0.codec.html",
                    "runtime_fields": ["sensitive-runtime-value"],
                },
            },
            {"'runtime_fields'"},
            {"sensitive-runtime-value"},
        ),
    ]

    for index, (name, arguments, expected, forbidden) in enumerate(cases, 1):
        response = handle_request(
            meta,
            {
                "jsonrpc": "2.0",
                "id": index,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
        )
        assert response is not None
        assert response["result"]["isError"] is True
        payload_text = response["result"]["content"][0]["text"]
        payload = json.loads(payload_text)
        assert payload["error"] == "invalid_tool_arguments"
        assert payload["category"] == "validation_error"
        assert len(payload["message"]) <= 400
        assert all(fragment in payload["message"] for fragment in expected)
        assert all(value not in payload_text for value in forbidden)


def test_handle_request_validates_meta_tool_arguments_before_dispatch() -> None:
    response = handle_request(
        _meta(),
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "list_tools",
                "arguments": {"unexpected": "sensitive-meta-value"},
            },
        },
    )

    assert response is not None
    payload_text = response["result"]["content"][0]["text"]
    payload = json.loads(payload_text)
    assert response["result"]["isError"] is True
    assert payload["error"] == "invalid_tool_arguments"
    assert "'unexpected'" in payload["message"]
    assert "sensitive-meta-value" not in payload_text


def test_handle_request_exposes_build_bootstrap() -> None:
    meta = _meta()
    listed = handle_request(
        meta,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    names = [item["name"] for item in listed["result"]["tools"]]
    assert names == [
        BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
        *BUILD_DIRECT_TOOL_NAMES,
        *[item["name"] for item in META_TOOL_DEFINITIONS],
    ]

    called = handle_request(
        meta,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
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
        "html_capture_ids",
        "html_captures",
        "induction_groups",
        "ready_for_induction",
    }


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
        json_schema='{"type":"object"}', permission_mode="plan",
        mcp_config_path="/tmp/mcp.json", allowed_tools=["mcp__webarchiver__list_tools"],
    )
    assert "--mcp-config" in argv and "/tmp/mcp.json" in argv
    assert "--strict-mcp-config" in argv
    assert "--allowedTools" in argv and "mcp__webarchiver__list_tools" in argv
