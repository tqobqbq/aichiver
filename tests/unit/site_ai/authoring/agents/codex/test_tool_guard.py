from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from aichiver.site_ai.authoring.agents.codex import permissions as agent_codex
from aichiver.site_ai.authoring.agents.codex.permissions import (
    SITE_AI_CODEX_TOOL_DENIAL_REASON,
    SITE_AI_CODEX_TOOL_GUARD_FRESH,
    SITE_AI_CODEX_TOOL_GUARD_VALIDATION,
    SITE_AI_CODEX_VALIDATION_MCP_TOOLS,
    codex_tool_guard_result,
)
from aichiver.site_ai.authoring.tools.catalog import (
    VALIDATION_REVISION_DIRECT_TOOL_NAMES,
)


@pytest.mark.parametrize(
    "tool_name",
    (
        "exec",
        "web_search",
        "mcp__aichiver__list_draft_files",
        "mcp__aichiver__write_draft_files",
    ),
)
def test_guard_allows_exec_web_search_and_scoped_project_mcp(
    tool_name: str,
) -> None:
    assert codex_tool_guard_result({"tool_name": tool_name}) == {}


@pytest.mark.parametrize(
    "tool_name",
    (
        "mcp__codex_apps__github_search_repositories",
        "mcp__codex_apps__public_reference_read",
    ),
)
@pytest.mark.parametrize(
    "profile",
    (SITE_AI_CODEX_TOOL_GUARD_FRESH, SITE_AI_CODEX_TOOL_GUARD_VALIDATION),
)
def test_guard_denies_apps_even_when_annotated_as_read_only_public(
    tool_name: str,
    profile: str,
) -> None:
    result = codex_tool_guard_result(
        {
            "tool_name": tool_name,
            "tool_input": {},
            "tool_annotations": {
                "readOnlyHint": True,
                "destructiveHint": False,
                "openWorldHint": True,
            },
        },
        profile=profile,
    )

    assert result["hookSpecificOutput"] == {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": SITE_AI_CODEX_TOOL_DENIAL_REASON,
    }


@pytest.mark.parametrize(
    "payload",
    (
        {"tool_name": "Bash"},
        {"tool_name": "apply_patch"},
        {"tool_name": "write_stdin"},
        {"tool_name": "view_image"},
        {"tool_name": "mcp__codex_apps_evil__read"},
        {"tool_name": "mcp__other__read"},
        {},
        None,
    ),
)
def test_guard_denies_every_other_local_tool_with_constant_feedback(
    payload: object,
) -> None:
    result = codex_tool_guard_result(payload)
    decision = result["hookSpecificOutput"]
    assert decision == {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": SITE_AI_CODEX_TOOL_DENIAL_REASON,
    }
    assert repr(payload) not in repr(result)


def test_validation_guard_mcp_names_derive_from_the_exact_direct_surface() -> None:
    assert SITE_AI_CODEX_VALIDATION_MCP_TOOLS == tuple(
        f"mcp__aichiver__{name}" for name in VALIDATION_REVISION_DIRECT_TOOL_NAMES
    )


@pytest.mark.parametrize(
    "tool_name",
    ("exec", *SITE_AI_CODEX_VALIDATION_MCP_TOOLS),
)
def test_guard_validation_profile_allows_only_bounded_repair_tools(
    tool_name: str,
) -> None:
    assert (
        codex_tool_guard_result(
            {"tool_name": tool_name},
            profile=SITE_AI_CODEX_TOOL_GUARD_VALIDATION,
        )
        == {}
    )


@pytest.mark.parametrize(
    "tool_name",
    (
        "web_search",
        "mcp__codex_apps__github_search_repositories",
        "mcp__aichiver__write_draft_files",
        "mcp__aichiver__read_generation_guide",
        "mcp__aichiver__list_tools",
        "mcp__aichiver__guessed_future_tool",
        "mcp__other__read",
    ),
)
def test_guard_validation_profile_denies_every_other_capability(
    tool_name: str,
) -> None:
    assert (
        codex_tool_guard_result(
            {"tool_name": tool_name},
            profile=SITE_AI_CODEX_TOOL_GUARD_VALIDATION,
        )["hookSpecificOutput"]["permissionDecision"]
        == "deny"
    )


def test_guard_unknown_profile_fails_closed() -> None:
    assert (
        codex_tool_guard_result(
            {"tool_name": "exec"},
            profile="unknown",
        )[
            "hookSpecificOutput"
        ]["permissionDecision"]
        == "deny"
    )


def test_guard_module_fails_closed_on_malformed_input() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "aichiver.site_ai.authoring.agents.codex.permissions"],
        input="not-json",
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
        env={**os.environ, "PYTHONPATH": str(Path.cwd() / "src")},
    )

    payload = json.loads(proc.stdout)
    assert payload["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert proc.stderr == ""


def test_generated_hook_command_cannot_write_bytecode_into_pinned_source(
    tmp_path: Path,
) -> None:
    flags = agent_codex._site_ai_codex_tool_guard_flags()
    config = str(flags[-1])
    encoded_command = config.split("command=", 1)[1].split(",timeout=", 1)[0]
    command = shlex.split(json.loads(encoded_command))
    assert command[1:4] == [
        "-B",
        "-m",
        "aichiver.site_ai.authoring.agents.codex.permissions",
    ]

    bytecode_root = tmp_path / "bytecode"
    environment = os.environ.copy()
    environment.pop("PYTHONDONTWRITEBYTECODE", None)
    environment["PYTHONPATH"] = str(Path.cwd() / "src")
    environment["PYTHONPYCACHEPREFIX"] = str(bytecode_root)
    proc = subprocess.run(
        command,
        input=json.dumps({"tool_name": "exec"}),
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
        env=environment,
    )

    assert json.loads(proc.stdout) == {}
    assert proc.stderr == ""
    assert not list(bytecode_root.rglob("*.pyc"))
