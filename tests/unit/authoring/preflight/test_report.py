from __future__ import annotations

from pathlib import Path

import pytest

from aichiver.authoring.preflight import report


@pytest.mark.parametrize("adapter", ["codex", "claude"])
def test_preflight_checks_only_the_selected_cli(
    adapter, monkeypatch,
    tmp_path: Path,
) -> None:
    command = "claude1" if adapter == "claude" else adapter
    monkeypatch.setattr(report.shutil, "which", lambda name: f"/usr/bin/{name}" if name == command else None)
    monkeypatch.setattr(report, "_cgroup_operational", lambda _root: True)

    result = report.build_site_ai_agent_preflight(
        adapter=adapter,
        authoring_cgroup_root=tmp_path / "cgroup",
        run_root=tmp_path / "runs",
    )

    assert result == {
        "adapter": adapter,
        "status": "ready",
        "checks": {
            "cli_available": True,
            "authoring_cgroup_operational": True,
            "run_root_outside_repo": True,
        },
        "reasons": ["site-ai agent generation preflight is ready"],
    }


def test_preflight_names_each_missing_prerequisite(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(report.shutil, "which", lambda _name: None)

    result = report.build_site_ai_agent_preflight(
        adapter="codex",
        authoring_cgroup_root=tmp_path / "missing-cgroup-root",
        run_root=report.DEFAULT_PROJECT_ROOT / "runs",
    )

    assert result["status"] == "not_ready"
    assert result["reasons"] == [
        "the codex CLI is not on PATH",
        "the authoring cgroup root cannot contain process trees",
        "site-ai run root must be outside the repository",
    ]
