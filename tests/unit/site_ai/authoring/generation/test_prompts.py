from __future__ import annotations

import json

import pytest

from aichiver.site_ai.authoring.generation.prompts import (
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
        "approved knowledge",
        "unapproved knowledge",
        "real network access",
        "no custom site-ai mcp server",
        "ordinary writable candidate",
    ):
        assert phrase in folded


def test_prompt_uses_strict_declarative_frontend_manifest() -> None:
    folded = AUTONOMOUS_BUILD_PROMPT.casefold()

    assert "frontend.json" in folded
    assert "name and static_root" in folded
    assert "lifecycle code never registers or unregisters" in folded
    assert "ctx.frontend" not in folded


def test_target_context_is_filtered_and_encoded_as_untrusted_json() -> None:
    prompt = build_autonomous_prompt(
        apex_hostname="example.test",
        apex_domain_id=7,
        context={
            "operation": "create",
            "review_instruction": "repair the parser",
            "ignored_secret": "must-not-appear",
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


@pytest.mark.parametrize("apex_domain_id", (True, 1 << 31, -(1 << 31) - 1))
def test_target_context_rejects_invalid_database_identity(apex_domain_id: object) -> None:
    with pytest.raises(ValueError, match="signed PostgreSQL INTEGER"):
        build_autonomous_prompt(
            apex_hostname="example.test",
            apex_domain_id=apex_domain_id,  # type: ignore[arg-type]
        )
