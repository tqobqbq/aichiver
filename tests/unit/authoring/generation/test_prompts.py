from __future__ import annotations

import json

import pytest

from aichiver.authoring.generation.prompts import (
    AUTONOMOUS_BUILD_PROMPT,
    VALIDATION_REVISION_PROMPT,
    build_autonomous_prompt,
)


def test_prompt_states_irreversible_full_sql_and_clean_room_boundary() -> None:
    folded = " ".join(AUTONOMOUS_BUILD_PROMPT.casefold().split())

    for phrase in (
        "full postgresql sql",
        "dml",
        "ddl",
        "not automatically rolled back",
        "export one raw body",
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


def test_prompt_keeps_exploration_bounded_and_references_injected_principles() -> None:
    folded = " ".join(AUTONOMOUS_BUILD_PROMPT.casefold().split())

    for phrase in (
        "keep command output bounded",
        "rather than printing complete html",
        "javascript bundles",
        "unbounded json",
        "redirect large responses to temporary scratch",
        "switch to a named route promptly",
        "follow the injected script design principles",
        "install package-owned schema idempotently from prepare",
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
        "route details",
        "local .gitignore",
    ):
        assert phrase in folded
    assert "human-approved baseline" not in folded
    assert "experiment-controller" not in folded
    assert "auto atomically replaces" not in folded


def test_target_context_is_encoded_as_untrusted_json() -> None:
    prompt = build_autonomous_prompt(
        design_principles="A single operator document.",
        apex_hostname="example.test",
        apex_domain_id=7,
        target_package_id=9,
        operation="create",
        review_instruction='repair the "parser"\n保留内容',
    )
    encoded = prompt.rsplit(": ", 1)[1]
    payload = json.loads(encoded)

    assert set(payload) == {
        "apex_domain",
        "apex_domain_id",
        "target_package_id",
        "operation",
        "review_instruction",
    }
    assert payload["review_instruction"] == 'repair the "parser"\n保留内容'


@pytest.mark.parametrize("base_prompt", (AUTONOMOUS_BUILD_PROMPT, VALIDATION_REVISION_PROMPT))
def test_platform_protection_tracks_metadata_in_build_and_repair_prompts(base_prompt: str) -> None:
    from sqlalchemy import Table

    from aichiver.db.models import Base

    added = Table("test_new_platform_table", Base.metadata, schema="platform_test")
    try:
        prompt = build_autonomous_prompt(
            design_principles="A single operator document.",
            apex_hostname="example.test",
            apex_domain_id=7,
            operation="create",
            base_prompt=base_prompt,
        )
        for name in (*Base.metadata.tables, "alembic_version"):
            assert json.dumps(name) in prompt
        assert "Generated package code and all authoring tool calls must not drop, rename or alter" in prompt
        assert "columns, constraints, indexes or owned sequences" in prompt
        assert "Package-owned business tables may be created and managed normally" in prompt
    finally:
        Base.metadata.remove(added)
