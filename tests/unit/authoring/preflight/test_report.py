from __future__ import annotations

from pathlib import Path

from aichiver.authoring.preflight import report


def test_preflight_checks_only_host_prerequisites(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(report, "_cgroup_operational", lambda _root: True)

    result = report.build_site_ai_agent_preflight(
        authoring_cgroup_root=tmp_path / "cgroup",
        run_root=tmp_path / "runs",
    )

    assert result == {
        "status": "ready",
        "checks": {
            "authoring_cgroup_operational": True,
            "run_root_outside_repo": True,
        },
        "reasons": [],
    }


def test_preflight_names_each_missing_prerequisite(tmp_path: Path) -> None:
    result = report.build_site_ai_agent_preflight(
        authoring_cgroup_root=tmp_path / "missing-cgroup-root",
        run_root=report.DEFAULT_PROJECT_ROOT / "runs",
    )

    assert result["status"] == "not_ready"
    assert result["reasons"] == [
        "the authoring cgroup root cannot contain process trees",
        "site-ai run root must be outside the repository",
    ]
