from __future__ import annotations

from pathlib import Path

from aichiver.site_ai.authoring.preflight import providers


def test_authoring_provider_status_is_a_lightweight_transport_check(
    monkeypatch,
) -> None:
    monkeypatch.setattr(providers.shutil, "which", lambda binary: f"/usr/bin/{binary}")

    assert providers.build_authoring_provider_status() == {
        "status": "configured",
        "transport": "cli",
        "provider_name": "codex",
        "binary": "codex",
        "binary_path": "/usr/bin/codex",
        "transport_available": True,
    }


def test_codex_provider_runs_the_direct_capability_canary(monkeypatch, tmp_path: Path) -> None:
    capability = object()
    observed: dict[str, object] = {}
    monkeypatch.setattr(providers.shutil, "which", lambda _binary: "/usr/bin/codex")
    monkeypatch.setattr(
        providers,
        "site_ai_codex_stream_budget_status",
        lambda: {
            "configured": True,
            "enforcement_mode": "telemetry_only",
            "limits": {"completed_tool_calls": 100},
            "selection_sources": {"completed_tool_calls": "default"},
        },
    )

    def permission(binary, **kwargs):
        observed.update(binary=binary, **kwargs)
        return {
            "status": "ready",
            "profile": "aichiver_site_ai_isolated",
            "checks": {"direct_production_sql": True},
        }

    monkeypatch.setattr(providers, "_codex_permission_profile_status", permission)

    result = providers._provider_status(
        direct_capabilities=capability,  # type: ignore[arg-type]
        runner="runner",
        authoring_cgroup_root=tmp_path / "host-cgroup",
    )

    assert result["status"] == "ready"
    assert result["stream_budget"]["limits"] == {}
    assert result["stream_budget"]["selection_sources"] == {}
    assert observed["binary"] == "/usr/bin/codex"
    assert observed["direct_capabilities"] is capability
    assert observed["runner"] == "runner"
    assert observed["authoring_cgroup_root"] == tmp_path / "host-cgroup"


def test_codex_provider_fails_closed_without_an_explicit_cgroup(monkeypatch) -> None:
    monkeypatch.setattr(providers.shutil, "which", lambda _binary: "/usr/bin/codex")
    monkeypatch.setattr(
        providers,
        "_codex_permission_profile_status",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("canary must not run")
        ),
    )

    result = providers._provider_status(direct_capabilities=None)

    assert result["status"] == "not_ready"
    assert result["permission_profile"]["reason"] == (
        "authoring_cgroup_root_unavailable"
    )
