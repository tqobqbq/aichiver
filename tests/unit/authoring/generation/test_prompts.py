from __future__ import annotations

import json

import pytest

from aichiver.authoring.generation.prompts import (
    AUTONOMOUS_BUILD_PROMPT,
    TARGET_CONTEXT_KEYS,
    build_autonomous_prompt,
)


def test_prompt_states_irreversible_full_sql_and_clean_room_boundary() -> None:
    folded = " ".join(AUTONOMOUS_BUILD_PROMPT.casefold().split())

    for phrase in (
        "full postgresql sql",
        "dml",
        "ddl",
        "not automatically rolled back",
        "raw packfile",
        "aichiver_site_ai_authoring_evidence_tool",
        "graph-verified capture url/status/type/time",
        "do not rediscover the capture schema",
        "approved knowledge",
        "unapproved knowledge",
        "real network access",
        "no custom site-ai mcp server",
        "ordinary writable candidate",
    ):
        assert phrase in folded


def test_prompt_guides_evidence_backed_build_and_progressive_disclosure() -> None:
    folded = " ".join(AUTONOMOUS_BUILD_PROMPT.casefold().split())

    for phrase in (
        'cat "$aichiver_authoring_quickstart"',
        "read deeper source/docs for concrete questions",
        "build an evidence-backed end-to-end path early",
        "every materially distinct content family justified by evidence",
        "do not submit a placeholder",
        "python syntax checks (no imports or execution)",
        "current-turn errors and same-session validation feedback are usable evidence",
        "aichiver_site_ai_authoring_candidate_tool",
        "ordinary observations",
        "not a declaration of the site's complete scope",
    ):
        assert phrase in folded
    assert "127.0.0.1:20171" not in AUTONOMOUS_BUILD_PROMPT


def test_prompt_keeps_exploration_bounded_and_prioritizes_durable_storage() -> None:
    folded = " ".join(AUTONOMOUS_BUILD_PROMPT.casefold().split())

    for phrase in (
        "keep command output bounded",
        "rather than printing complete html",
        "javascript bundles",
        "unbounded json",
        "redirect large responses to temporary scratch",
        "switch to a named route promptly",
        "compact normalized custom sql tables first",
        "lower-priority fallback",
        "never persist the same durable fact redundantly",
        "install package-owned schema idempotently from prepare",
        "assess whether proactive periodic discovery would yield durable new information",
        "store content once and reference it from relations",
        "a remote url is a locator, not archived bytes",
        "without live network access",
    ):
        assert phrase in folded
    assert "pixiv" not in folded


def test_prompt_distinguishes_processing_from_fetch_and_requires_storage_readback() -> None:
    folded = " ".join(AUTONOMOUS_BUILD_PROMPT.casefold().split())

    for phrase in (
        "process_url may complete through apis and business-table writes",
        "without fetching an html shell",
        "processurlresult.completed() denotes processing success",
        "urls.stage_fetch_observation only for an actual selected canonical get",
        "never relabel another api response",
        "actual postgresql writes and readback",
        "complete → partial/unavailable → recovered observations",
        "checking table existence alone is insufficient",
    ):
        assert phrase in folded


def test_prompt_uses_strict_declarative_frontend_manifest() -> None:
    folded = " ".join(AUTONOMOUS_BUILD_PROMPT.casefold().split())

    assert "frontend.json" in folded
    assert "name and static_root" in folded
    assert "lifecycle code never registers or unregisters" in folded
    assert "ctx.frontend" not in folded


def test_prompt_covers_round_notes_storage_and_observation_semantics() -> None:
    folded = " ".join(AUTONOMOUS_BUILD_PROMPT.casefold().split())

    for phrase in (
        "the host manages review and persistence of shared notes",
        "do not authorize unreviewed cross-round inheritance",
        "notes are independent of candidate validation, package review, and activation",
        "artifact/capture",
        "utc timestamp",
        "durable new information",
        "route details",
        "successful recheck must remain distinguishable",
        "local .gitignore",
    ):
        assert phrase in folded
    assert "human-approved baseline" not in folded
    assert "experiment-controller" not in folded
    assert "auto atomically replaces" not in folded


def test_target_context_is_filtered_and_encoded_as_untrusted_json() -> None:
    prompt = build_autonomous_prompt(
        apex_hostname="example.test",
        apex_domain_id=7,
        context={
            "operation": "create",
            "review_instruction": "repair the parser",
            "ignored_secret": "must-not-appear",
            "tool_call_limit": 1,
            "uncached_token_limit": 1,
        },
    )
    encoded = prompt.rsplit(": ", 1)[1]
    payload = json.loads(encoded)

    assert set(payload) == {
        "apex_domain",
        "apex_domain_id",
        "operation",
        "review_instruction",
    }
    assert "must-not-appear" not in prompt
    assert "ignored_secret" not in TARGET_CONTEXT_KEYS
    assert "tool_call_limit" not in TARGET_CONTEXT_KEYS
    assert "uncached_token_limit" not in TARGET_CONTEXT_KEYS


@pytest.mark.parametrize("apex_domain_id", (True, 1 << 31, -(1 << 31) - 1))
def test_target_context_rejects_invalid_database_identity(apex_domain_id: object) -> None:
    with pytest.raises(ValueError, match="signed PostgreSQL INTEGER"):
        build_autonomous_prompt(
            apex_hostname="example.test",
            apex_domain_id=apex_domain_id,  # type: ignore[arg-type]
        )
