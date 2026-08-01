from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from webarchiver.site_ai.codex_tool_guard import (
    SITE_AI_CODEX_TOOL_DENIAL_REASON,
    codex_tool_guard_result,
)


@pytest.mark.parametrize(
    "tool_name",
    (
        "exec",
        "mcp__webarchiver__list_draft_files",
        "mcp__webarchiver__write_draft_files",
    ),
)
def test_guard_allows_only_the_code_host_and_scoped_mcp(tool_name: str) -> None:
    assert codex_tool_guard_result({"tool_name": tool_name}) == {}


@pytest.mark.parametrize(
    "payload",
    (
        {"tool_name": "Bash"},
        {"tool_name": "apply_patch"},
        {"tool_name": "write_stdin"},
        {"tool_name": "view_image"},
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


def test_guard_module_fails_closed_on_malformed_input() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "webarchiver.site_ai.codex_tool_guard"],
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
