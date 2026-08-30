from __future__ import annotations

from aichiver.site_ai.authoring.generation import prompts


def test_generation_prompts_use_one_direct_zero_mcp_protocol() -> None:
    for text in (
        prompts.AUTONOMOUS_BUILD_PROMPT,
        prompts.VALIDATION_REVISION_PROMPT,
    ):
        folded = text.casefold()
        assert "aichiver_database_url" in folded
        assert "raw packfile" in folded
        assert "real network" in folded
        assert "no custom site-ai mcp" in folded
        assert "action=submit" in folded
        assert "action=refuse" in folded
        assert "action=finish" not in folded
        assert "mcp__aichiver__" not in folded
