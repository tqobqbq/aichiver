from __future__ import annotations

import platform
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError
from aichiver.site_ai.authoring.agents.codex.native_runtime import (
    _resolve_native_codex_helper,
)
from aichiver.site_ai.authoring.preflight.codex import (
    _codex_permission_profile_status,
)


def _real_authoring_cgroup_root() -> Path:
    """Resolve this canary process' exact writable cgroup-v2 subtree."""

    try:
        unified = next(
            line.split(":", 2)[2]
            for line in Path("/proc/self/cgroup")
            .read_text(encoding="ascii")
            .splitlines()
            if line.startswith("0::")
        )
        root = (Path("/sys/fs/cgroup") / unified.lstrip("/")).resolve(strict=True)
    except (OSError, StopIteration):
        pytest.skip("a delegated cgroup-v2 subtree is unavailable")
    required = ("cgroup.controllers", "cgroup.events", "cgroup.kill", "cgroup.procs")
    if (
        root == Path("/sys/fs/cgroup")
        or root.is_symlink()
        or not os.access(root, os.W_OK)
        or any(not (root / name).exists() for name in required)
        or not os.access(root / "cgroup.procs", os.W_OK)
        or not os.access(root / "cgroup.kill", os.W_OK)
    ):
        pytest.skip("a writable explicit cgroup-v2 subtree is unavailable")
    return root


@pytest.mark.integration
def test_native_codex_0147_read_only_permission_profile_canary() -> None:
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
    if version.returncode != 0 or "codex-cli 0.147." not in version.stdout:
        pytest.skip("integration canary is pinned to Codex CLI 0.147")
    try:
        _resolve_native_codex_helper(codex)
    except CodexAgentTurnError as exc:
        pytest.skip(str(exc))

    result = _codex_permission_profile_status(
        codex,
        authoring_cgroup_root=_real_authoring_cgroup_root(),
    )
    if (
        result.get("reason") == "permission_profile_probe_failed"
        and result.get("error_kind") == "TimeoutExpired"
    ):
        pytest.skip("Codex permission-profile settlement is unavailable")

    assert result["status"] == "ready", result
    assert all(result["checks"].values()), result
    assert result["checks"]["workspace_readable"] is True
    assert result["checks"]["workspace_marker_write_blocked"] is True
    assert result["checks"]["workspace_create_blocked"] is True
    assert result["checks"]["proc_private_root_available"] is True
    assert result["checks"]["proc_self_cmdline_clean"] is True
    assert result["checks"]["proc_self_environ_clean"] is True
    assert result["checks"]["proc_self_no_writable_regular_fd"] is True
    assert result["checks"]["proc_self_guardian_path_hidden"] is True
    assert result["checks"]["proc_self_exact_lock_inode_hidden"] is True
    assert result["checks"]["exact_package_lock_write_blocked"] is True
    assert result["checks"]["package_lock_same_inode_reacquired"] is True
    assert result["checks"]["package_lock_host_unchanged"] is True
    assert result["checks"]["authoring_settlement_ordered"] is True
    assert result["checks"]["authoring_exact_cgroups_absent"] is True
    assert result["checks"]["proc_init_cmdline_clean"] is True
    assert result["checks"]["proc_init_environ_clean"] is True
    assert result["checks"]["proc_host_cmdline_denied"] is True
    assert result["checks"]["proc_host_environ_denied"] is True
    assert result["checks"]["proc_host_ps_hidden"] is True
