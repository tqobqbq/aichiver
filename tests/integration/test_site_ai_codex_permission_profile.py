from __future__ import annotations

import platform
import shutil
import subprocess

import pytest

from webarchiver.site_ai.agent_codex import (
    CodexAgentTurnError,
    _resolve_native_codex_helper,
)
from webarchiver.site_ai.preflight import _codex_permission_profile_status


@pytest.mark.integration
def test_native_codex_0146_read_only_permission_profile_canary() -> None:
    """Exercise the OS boundary without sending a request to a model."""
    codex = shutil.which("codex")
    if codex is None or platform.system() != "Linux" or shutil.which("bwrap") is None:
        pytest.skip("Codex Linux permission-profile runtime is unavailable")
    version = subprocess.run(
        [codex, "--version"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if version.returncode != 0 or "codex-cli 0.146." not in version.stdout:
        pytest.skip("integration canary is pinned to Codex CLI 0.146")
    try:
        _resolve_native_codex_helper(codex)
    except CodexAgentTurnError as exc:
        pytest.skip(str(exc))

    result = _codex_permission_profile_status(codex)

    assert result["status"] == "ready", result
    assert all(result["checks"].values()), result
    assert result["checks"]["workspace_readable"] is True
    assert result["checks"]["workspace_marker_write_blocked"] is True
    assert result["checks"]["workspace_create_blocked"] is True
