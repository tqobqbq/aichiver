from __future__ import annotations

import json

from jsonschema import Draft202012Validator

from webarchiver.site_ai.generation_guide import read_generation_guide
from webarchiver.site_ai.tool_catalog import (
    BUILD_DIRECT_TOOL_NAMES,
    DRAFT_FILE_ARGUMENT_ERROR_RECOVERY,
    PATCH_DRAFT_FILES_MINIMAL_ARGUMENTS,
    READ_DRAFT_FILES_LINE_ARGUMENTS,
    READ_DRAFT_FILES_MINIMAL_ARGUMENTS,
    READ_DRAFT_FILES_SYMBOL_ARGUMENTS,
    VALIDATION_REVISION_DIRECT_TOOL_NAMES,
    VALIDATION_REVISION_POLICY,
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
    read_item = definitions["read_draft_files"]["parameters"]["properties"]["files"][
        "items"
    ]
    patch_item = definitions["patch_draft_files"]["parameters"]["properties"]["files"][
        "items"
    ]
    write_item = definitions["write_draft_files"]["parameters"]["properties"]["files"][
        "items"
    ]
    delete_item = definitions["delete_draft_files"]["parameters"]["properties"][
        "files"
    ]["items"]

    assert "pattern" not in read_item["properties"]["path"]
    assert "pattern" not in write_item["properties"]["path"]
    assert patch_item["properties"]["expected_sha256"]["pattern"] == "^[0-9a-f]{64}$"
    assert patch_item["properties"]["replacements"]["items"]["required"] == [
        "old",
        "new",
    ]
    assert (
        write_item["properties"]["expected_sha256"]["pattern"]
        == "^(?:absent|[0-9a-f]{64})$"
    )
    assert delete_item["properties"]["expected_sha256"]["pattern"] == "^[0-9a-f]{64}$"
    assert (
        "paired-file deletion rules" in definitions["delete_draft_files"]["description"]
    )


def test_draft_read_and_patch_publish_copyable_minimal_shapes() -> None:
    definitions = _definitions()
    read = definitions["read_draft_files"]
    patch = definitions["patch_draft_files"]

    read_arguments = json.loads(READ_DRAFT_FILES_MINIMAL_ARGUMENTS)
    assert not list(
        Draft202012Validator(read["parameters"]).iter_errors(read_arguments)
    )
    assert READ_DRAFT_FILES_MINIMAL_ARGUMENTS in str(read["description"])
    assert (
        "offset, line, symbol, context_lines, and max_chars belong inside that file item"
        in str(read["description"])
    )
    assert "each canonical path may appear once" in str(
        read["parameters"]["properties"]["files"]["description"]
    )

    patch_arguments = json.loads(
        PATCH_DRAFT_FILES_MINIMAL_ARGUMENTS.replace(
            "SHA256_FROM_READ_DRAFT_FILES",
            "0" * 64,
        )
    )
    assert not list(
        Draft202012Validator(patch["parameters"]).iter_errors(patch_arguments)
    )
    assert PATCH_DRAFT_FILES_MINIMAL_ARGUMENTS in str(patch["description"])
    assert "exact unique excerpt copied from current read" in (
        PATCH_DRAFT_FILES_MINIMAL_ARGUMENTS
    )
    assert "Copy each old verbatim from the current read" in str(patch["description"])
    assert "omit old==new replacements" in str(patch["description"])
    assert "replacement_index is 0-based" in str(patch["description"])
    assert "match_count is the exact bounded count" in str(patch["description"])
    assert "instead of retrying unchanged" in str(patch["description"])
    patch_item = patch["parameters"]["properties"]["files"]["items"]
    assert (
        patch_item["properties"]["replacements"]["description"]
        == "Ordered replacements copied from a current read; old and new must differ, and each old must match exactly once at its ordered step."
    )
    assert "each canonical path may appear once" in str(
        patch["parameters"]["properties"]["files"]["description"]
    )

    package_guide = str(read_generation_guide("package")["content"])
    assert READ_DRAFT_FILES_MINIMAL_ARGUMENTS not in package_guide
    assert PATCH_DRAFT_FILES_MINIMAL_ARGUMENTS not in package_guide
    assert (
        "Draft-tool schemas already provide copyable read and patch shapes"
        in package_guide
    )
    assert "after invalid_tool_arguments, correct the call directly" in package_guide
    assert (
        "guessing alternate field names or trying a parameter-shape matrix"
        in package_guide
    )
    assert "do not guess alternate field names or try a parameter-shape matrix" in (
        DRAFT_FILE_ARGUMENT_ERROR_RECOVERY
    )
    assert "current lowercase digest returned by the read" in (
        DRAFT_FILE_ARGUMENT_ERROR_RECOVERY
    )


def test_draft_read_schema_enforces_line_and_symbol_centered_modes() -> None:
    read = _definitions()["read_draft_files"]
    validator = Draft202012Validator(read["parameters"])

    assert not list(
        validator.iter_errors(
            {
                "files": [
                    {
                        "path": "module.py",
                        "line": 40,
                        "context_lines": 20,
                        "max_chars": 4_000,
                    }
                ]
            }
        )
    )
    assert not list(
        validator.iter_errors(
            {
                "files": [
                    {
                        "path": "module.py",
                        "symbol": "trial_shape_complete",
                        "context_lines": 40,
                        "max_chars": 4_000,
                    }
                ]
            }
        )
    )
    for invalid in (
        {"path": "module.py", "line": 40, "offset": 0},
        {"path": "module.py", "symbol": "target", "offset": 0},
        {"path": "module.py", "symbol": "target", "line": 40},
        {"path": "module.py", "symbol": "target()"},
        {"path": "module.py", "context_lines": 20},
        {"path": "module.py", "line": 40, "context_lines": 0},
        {"path": "module.py", "line": 40, "context_lines": 201},
    ):
        assert list(validator.iter_errors({"files": [invalid]}))

    item = read["parameters"]["properties"]["files"]["items"]
    assert item["properties"]["line"]["minimum"] == 1
    assert item["properties"]["context_lines"] == {
        "type": "integer",
        "minimum": 1,
        "maximum": 200,
        "default": 20,
        "description": "Surrounding logical lines on each side; valid only with line or symbol.",
    }
    description = str(read["description"])
    assert "line/symbol-centered excerpts" in description
    assert "256 KiB" in description
    assert "50,000 AST nodes" in description
    assert "use line or offset mode for larger files" in description
    assert "start_line/end_line" in description
    assert "whole-file SHA-256 for CAS" in description
    line_example = json.loads(READ_DRAFT_FILES_LINE_ARGUMENTS)
    assert not list(validator.iter_errors(line_example))
    assert READ_DRAFT_FILES_LINE_ARGUMENTS in description
    symbol_example = json.loads(READ_DRAFT_FILES_SYMBOL_ARGUMENTS)
    assert not list(validator.iter_errors(symbol_example))
    assert READ_DRAFT_FILES_SYMBOL_ARGUMENTS in description
    symbol_description = str(item["properties"]["symbol"]["description"])
    assert "256 KiB" in symbol_description
    assert "50,000 AST nodes" in symbol_description
    revision_hint = autonomous_tool_prompt_hint(
        "codex", revision=True, validation_revision=True
    )
    assert READ_DRAFT_FILES_LINE_ARGUMENTS in revision_hint
    assert READ_DRAFT_FILES_SYMBOL_ARGUMENTS in revision_hint


def test_validation_revision_policy_targets_cause_and_requires_shape_evidence() -> None:
    for phrase in (
        "the failing exception chain (type and message, infrastructure coordinates redacted)",
        "the nearest candidate code frames ending at the symptom line",
        "Start from the symptom frame and innermost error",
        "trace candidate-owned state, SQL construction, identity and URL provenance locally",
        "executed/server SQL, parameters, values, credentials, host paths",
        "logs or hidden diagnostics",
        "Never skip, delete, early-return past, or falsely complete",
        "required fetch, parse, persist, completeness, or trial-verification work",
        "Do not reopen apex/routes, notes/knowledge, guides/reference",
        "Web Search",
        "focused fetch_live_url read",
        "already implicated code-supplied or current-code URL",
        "including proving required request headers",
        "not route discovery",
        "before entity validation",
        "must not commit partial membership or advance a cursor",
        "blindly loosen a validator",
        "Follow only this repair path: read the implicated draft path or controlling Python symbol",
        "smallest causal patch_draft_files CAS",
        "call validate_candidate({}) once",
        "finish unchanged with action=finish",
    ):
        assert phrase in VALIDATION_REVISION_POLICY
    assert "Apps" not in VALIDATION_REVISION_POLICY
    assert "codex_apps" not in VALIDATION_REVISION_POLICY.casefold()
    assert "unless the current error" not in VALIDATION_REVISION_POLICY
    assert "refuse" not in VALIDATION_REVISION_POLICY.casefold()
    for removed_budget in (
        "up to three",
        "once only",
        "one bounded fetch",
        "at most one failed patch",
        "exactly one corrected patch",
    ):
        assert removed_budget not in VALIDATION_REVISION_POLICY


def test_validation_revision_hint_renders_the_capability_allowlist() -> None:
    *always_tools, conditional_tool = VALIDATION_REVISION_DIRECT_TOOL_NAMES
    expected = ", ".join(always_tools)

    hint = autonomous_tool_prompt_hint(
        "codex",
        revision=True,
        validation_revision=True,
    )

    assert f": {expected}; {conditional_tool} is conditional" in hint


def test_catalog_exposes_optional_codec_without_restoring_governance_identity() -> None:
    definitions = _definitions()
    assert "induce_page_codec" in definitions
    assert "validate_page_codec" in definitions
    assert "induce_page_codec" in BUILD_DIRECT_TOOL_NAMES
    assert "validate_page_codec" in BUILD_DIRECT_TOOL_NAMES
    for optional_tool in (
        "profile_page_codec",
        "scan_page_codec_relations",
        "render_page_codec_preview",
        "merge_page_codecs",
    ):
        assert optional_tool in definitions
        assert optional_tool not in BUILD_DIRECT_TOOL_NAMES
    for legacy_tool in (
        "validate_codec",
        "execute_plan_check",
    ):
        assert legacy_tool not in definitions
    combined = "\n".join(str(item) for item in definitions.values())
    assert "N.codec.html" not in combined
    assert "FinishArtifacts" not in combined
    assert "active_crawl" not in combined
    assert "live_checks" not in combined


def test_low_frequency_evidence_and_reference_listing_use_meta_disclosure() -> None:
    definitions = _definitions()

    for optional_tool in (
        "fetch_capture_summary",
        "fetch_artifact_content",
        "list_reference_files",
    ):
        assert optional_tool in definitions
        assert optional_tool not in BUILD_DIRECT_TOOL_NAMES


def test_archive_identity_tools_accept_zero_codec_values() -> None:
    definitions = _definitions()
    artifact_schema = definitions["fetch_artifact_content"]["parameters"]
    capture_schema = definitions["fetch_capture_summary"]["parameters"]

    assert artifact_schema["properties"]["artifact_id"]["minimum"] == 0
    assert capture_schema["properties"]["capture_id"]["minimum"] == 0
    assert not list(
        Draft202012Validator(artifact_schema).iter_errors({"artifact_id": 0})
    )
    assert not list(Draft202012Validator(capture_schema).iter_errors({"capture_id": 0}))


def test_codec_catalog_rejects_untrimmed_names_and_advertises_uniqueness() -> None:
    definitions = _definitions()
    scan = definitions["scan_page_codec_relations"]["parameters"]
    merge = definitions["merge_page_codecs"]["parameters"]

    assert list(
        Draft202012Validator(scan).iter_errors(
            {
                "codec_path": "item.codec.html",
                "codec_sha256": "0" * 64,
                "response_handles": ["live:" + "1" * 24],
                "fields": [" field "],
            }
        )
    )
    assert list(
        Draft202012Validator(merge).iter_errors(
            {
                "inputs": [
                    {"path": "one.codec.html", "sha256": "1" * 64},
                    {"path": "two.codec.html", "sha256": "2" * 64},
                ],
                "form_names": ["one", " two "],
                "output_path": "merged.codec.html",
            }
        )
    )
    inputs = merge["properties"]["inputs"]
    assert inputs["uniqueItems"] is True
    assert "canonical paths" in inputs["description"]
    form_names = merge["properties"]["form_names"]
    assert form_names["uniqueItems"] is True
    assert "paired positionally" in form_names["description"]
    duplicate_ref = {"path": "one.codec.html", "sha256": "1" * 64}
    assert list(
        Draft202012Validator(merge).iter_errors(
            {
                "inputs": [duplicate_ref, duplicate_ref],
                "form_names": ["one", "two"],
                "output_path": "merged.codec.html",
            }
        )
    )
    assert list(
        Draft202012Validator(merge).iter_errors(
            {
                "inputs": [
                    {"path": "one.codec.html", "sha256": "1" * 64},
                    {"path": "two.codec.html", "sha256": "2" * 64},
                ],
                "form_names": ["same", "same"],
                "output_path": "merged.codec.html",
            }
        )
    )


def test_codec_catalog_describes_failure_and_bounded_roundtrip_semantics() -> None:
    definitions = _definitions()

    induction = definitions["induce_page_codec"]["description"]
    assert "no_template" in induction
    assert "multiple_templates" in induction
    assert "writes nothing" in induction

    validation = definitions["validate_page_codec"]["description"]
    assert "record and render round-trip equality" in validation
    assert "status alone does not pass" in validation

    profile = definitions["profile_page_codec"]["description"]
    assert "bounded examples" in profile
    assert "multiple diverse samples" in profile

    relations = definitions["scan_page_codec_relations"]["description"]
    assert "bounded examples" in relations
    assert "focused_fields_required" in relations
    assert "multiple diverse samples" in relations.lower()

    preview = definitions["render_page_codec_preview"]["description"]
    assert "including {}" in preview
    assert "only an omitted record" in preview


def test_guide_schema_lists_only_real_fresh_topics() -> None:
    guide = _definitions()["read_generation_guide"]
    assert guide["parameters"]["properties"]["topic"]["enum"] == [
        "index",
        "package",
        "lifecycle",
        "data",
        "content",
        "codec",
        "recurrence",
        "evidence",
        "knowledge",
        "validate",
        "finish",
    ]


def test_tool_hint_is_compact_and_mentions_empty_validation_call() -> None:
    hint = autonomous_tool_prompt_hint("codex")
    assert len(hint) <= 900
    for phrase in (
        "validate_candidate({})",
        "tools.mcp__webarchiver__<name>",
        "ALL_TOOLS",
        "Start with list_draft_files({}), list_fetch_routes({}) and inspect_apex_evidence({})",
        "representative current evidence for each distinct code-supplied entry shape",
        "write the smallest complete tree",
        "Default to no guide/reference read",
        "one named blocker",
        "matching guide topic",
        "one exact production symbol",
        "Stop when enough to author or validate",
        "Reuse live response_handle values",
        "prefer body_queries",
        "integer artifact_id returned by stored apex evidence",
        "approved knowledge only for a named reusable gap",
        "do not spend a response only planning",
    ):
        assert phrase in hint
    assert hint.index("representative current evidence") < hint.index(
        "write the smallest complete tree"
    )
    assert hint.index("write the smallest complete tree") < hint.index(
        "Default to no guide/reference read"
    )
    assert "Guide topics:" not in hint
    assert "authoring_stage_notice" not in hint
    assert "validate_draft" not in hint

    claude = autonomous_tool_prompt_hint("claude")
    assert "mcp__webarchiver__<name>" in claude
    assert "inside `exec`" not in claude

    revision = autonomous_tool_prompt_hint("codex", revision=True)
    assert len(revision) <= 850
    for phrase in (
        "draft already contains a candidate",
        "read only implicated content by path, line or Python symbol",
        "patch_draft_files for localized CAS edits",
        "current digest and exact unique old text",
        "write_draft_files only for creation or full replacement",
        "one unresolved platform-code gap",
        "next_body_offset as body_offset",
        "prefer body_queries",
        "Do not repeat apex, route, notes, guide, reference or live-evidence reads",
        "return to patching and validation",
    ):
        assert phrase in revision


def test_draft_read_description_forbids_duplicate_paths() -> None:
    description = str(_definitions()["read_draft_files"]["description"])
    assert "each path at most once per call" in description
    assert (
        "omitted max_chars divides the 24000-character response cap fairly"
        in description
    )
    assert "explicit ranges must fit it" in description


def test_live_fetch_is_explicit_zero_persistence_authoring_evidence() -> None:
    description = str(_definitions()["fetch_live_url"]["description"])
    assert "Explicit authoring-evidence action" in description
    assert "bounded in-memory observation" in description
    assert "does not archive" in description
    assert "not router fetch behavior" in description
    assert (
        "cross-apex URL is allowed only as an exact host-supplied entry URL"
        in description
    )
    assert "exact URL observed in" in description
    assert "successfully fetched response in the current capability" in description
    assert "necessary to inspect that same target content" in description
    assert "body_queries batch of up to 8 unique" in description
    assert "compact body_query_results" in description
    assert "shared de-duplicated body_match_chunks" in description
    assert "at most 8000 characters" in description
    assert "do not apply a guessed query matrix across response handles" in description
    assert "repeat a successful handle/query pair" in description
    assert "URL calls sharing one apex are sequential" in description
    assert "retry_after_seconds" in description
    assert "body_bytes/body_sha256 identify captured response bytes" in description
    assert "chunks and handles exist only for a textual representation" in description
    assert "Only the 8 most recently created textual handles" in description
    assert "after unknown_response_handle" in description
    assert "refetch its original URL once only if" in description
    assert "A non-2xx response is evidence" in description
    route = _definitions()["fetch_live_url"]["parameters"]["properties"]["route_id"]
    assert "default" not in route
    assert "default_route_id from list_fetch_routes" in route["description"]
    assert "retry_route_id at most once" in route["description"]
    handle = _definitions()["fetch_live_url"]["parameters"]["properties"][
        "response_handle"
    ]
    assert "8 most recently" in handle["description"]
    assert "never invent or alter one" in handle["description"]


def test_fetch_route_catalog_describes_single_safe_route_recovery() -> None:
    description = str(_definitions()["list_fetch_routes"]["description"])

    assert "without exposing proxy coordinates or credentials" in description
    assert "do not reuse its failed route_id" in description
    assert "returned retry_route_id at most once" in description
