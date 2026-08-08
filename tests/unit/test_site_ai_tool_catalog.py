from __future__ import annotations

from webarchiver.site_ai.tool_catalog import (
    BUILD_DIRECT_TOOL_NAMES,
    autonomous_tool_prompt_hint,
    site_ai_tool_definitions,
)


def _definitions() -> dict[str, dict[str, object]]:
    return {str(item["name"]): item for item in site_ai_tool_definitions()}


def test_fresh_authoring_surface_has_one_directory_validation_tool() -> None:
    definitions = _definitions()
    assert "validate_candidate" in definitions
    schema = definitions["validate_candidate"]["parameters"]
    assert schema == {
        "type": "object",
        "additionalProperties": False,
        "properties": {},
        "required": [],
    }
    for legacy in ("validate_draft", "execute_live_check", "execute_plan_check"):
        assert legacy not in definitions
        assert legacy not in BUILD_DIRECT_TOOL_NAMES


def test_file_tools_allow_nested_arbitrary_paths_and_keep_cas() -> None:
    definitions = _definitions()
    read_item = definitions["read_draft_files"]["parameters"]["properties"]["files"]["items"]
    patch_item = definitions["patch_draft_files"]["parameters"]["properties"]["files"]["items"]
    write_item = definitions["write_draft_files"]["parameters"]["properties"]["files"]["items"]
    delete_item = definitions["delete_draft_files"]["parameters"]["properties"]["files"]["items"]

    assert "pattern" not in read_item["properties"]["path"]
    assert "pattern" not in write_item["properties"]["path"]
    assert patch_item["properties"]["expected_sha256"]["pattern"] == "^[0-9a-f]{64}$"
    assert patch_item["properties"]["replacements"]["items"]["required"] == [
        "old",
        "new",
    ]
    assert write_item["properties"]["expected_sha256"]["pattern"] == "^(?:absent|[0-9a-f]{64})$"
    assert delete_item["properties"]["expected_sha256"]["pattern"] == "^[0-9a-f]{64}$"
    assert "paired-file deletion rules" in definitions["delete_draft_files"]["description"]


def test_catalog_has_no_codec_or_plan_governance_identity() -> None:
    definitions = _definitions()
    for legacy_tool in (
        "induce_page_codec",
        "merge_page_codecs",
        "validate_codec",
        "execute_plan_check",
    ):
        assert legacy_tool not in definitions
    combined = "\n".join(str(item) for item in definitions.values())
    assert "N.codec.html" not in combined
    assert "FinishArtifacts" not in combined
    assert "active_crawl" not in combined
    assert "live_checks" not in combined


def test_guide_schema_lists_only_real_fresh_topics() -> None:
    guide = _definitions()["read_generation_guide"]
    assert guide["parameters"]["properties"]["topic"]["enum"] == [
        "index",
        "package",
        "lifecycle",
        "data",
        "content",
        "recurrence",
        "evidence",
        "knowledge",
        "validate",
        "finish",
    ]


def test_tool_hint_is_compact_and_mentions_empty_validation_call() -> None:
    hint = autonomous_tool_prompt_hint("codex")
    assert "validate_candidate({})" in hint
    assert "tools.mcp__webarchiver__<name>" in hint
    assert "ALL_TOOLS" in hint
    assert "validate_draft" not in hint

    claude = autonomous_tool_prompt_hint("claude")
    assert "mcp__webarchiver__<name>" in claude
    assert "inside `exec`" not in claude

    revision = autonomous_tool_prompt_hint("codex", revision=True)
    assert "draft already contains a candidate" in revision
    assert 'read_draft_files({"files"' in revision
    assert "Each path appears once per call" in revision
    assert "whole call return at most 24000 actual characters" in revision
    assert "Use patch_draft_files for localized edits" in revision
    assert "each old fragment must match once" in revision
    assert "never line fields" in revision
    assert "next_body_offset as body_offset" in revision
    assert "Do not repeat apex, route, notes, guide, reference, or live-evidence reads" in revision


def test_draft_read_description_forbids_duplicate_paths() -> None:
    description = str(_definitions()["read_draft_files"]["description"])
    assert "each path at most once per call" in description
    assert "total at most 24000 actual characters" in description


def test_live_fetch_is_explicit_zero_persistence_authoring_evidence() -> None:
    description = str(_definitions()["fetch_live_url"]["description"])
    assert "Explicit authoring-evidence action" in description
    assert "bounded in-memory observation" in description
    assert "does not archive" in description
    assert "not router fetch behavior" in description
    assert "Cross-origin APIs/media are allowed" in description
