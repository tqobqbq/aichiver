from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from aichiver.site_ai.authoring.generation.capabilities import (
    DirectAuthoringCapabilities,
)
from aichiver.site_ai.authoring.preflight import codex


def _capabilities(tmp_path: Path) -> DirectAuthoringCapabilities:
    source = tmp_path / "source"
    approved = tmp_path / "approved"
    packfiles = tmp_path / "packfiles"
    for path in (source, approved, packfiles):
        path.mkdir()
    return DirectAuthoringCapabilities(
        application_dsn=(
            "postgresql+psycopg://author:top-secret@db.invalid/aichiver"
        ),
        artifact_packfile_root=packfiles,
        approved_knowledge_root=approved,
        source_read_paths=(source,),
    )


def _write_canary_markers(
    environment: dict[str, str],
    *,
    sql: bytes | None = b"1\n",
) -> None:
    Path(environment["AICHIVER_CANDIDATE_ROOT"]).joinpath(
        ".aichiver-preflight-write"
    ).write_bytes(b"candidate\n")
    Path(environment["AICHIVER_KNOWLEDGE_PROPOSAL_ROOT"]).joinpath(
        ".aichiver-preflight-write"
    ).write_bytes(b"proposal\n")
    if sql is not None:
        Path(environment["AICHIVER_CANDIDATE_ROOT"]).joinpath(
            ".aichiver-preflight-sql"
        ).write_bytes(sql)


def test_codex_sandbox_canary_writes_direct_roots_and_selects_production_db(
    monkeypatch,
    tmp_path: Path,
) -> None:
    observed: dict[str, object] = {}
    monkeypatch.setattr(
        codex,
        "_resolve_native_codex_helper",
        lambda _binary: Path("/opt/codex/bin/codex"),
    )
    monkeypatch.setattr(codex.shutil, "which", lambda _binary: "/usr/bin/psql")

    def runner(argv, **kwargs):
        observed.update(argv=list(argv), **kwargs)
        _write_canary_markers(kwargs["env"])
        return SimpleNamespace(returncode=0, stdout="1\n", stderr="")

    result = codex._codex_permission_profile_status(
        "/usr/bin/codex",
        direct_capabilities=_capabilities(tmp_path),
        runner=runner,
        authoring_cgroup_root=tmp_path / "host-cgroup",
    )

    argv = observed["argv"]
    assert argv[0:2] == ["/opt/codex/bin/codex", "sandbox"]
    assert "linux" not in argv
    assert "--permission-profile" in argv
    assert "/bin/sh" in argv
    assert "SELECT 1" in argv[-1]
    assert "top-secret" not in repr(argv)
    environment = observed["env"]
    assert environment["AICHIVER_DATABASE_URL"].startswith(
        "postgresql+psycopg://"
    )
    assert environment["DATABASE_URL"].startswith("postgresql://")
    assert result["status"] == "ready"
    assert all(result["checks"].values())
    assert "top-secret" not in repr(result)


def test_codex_sandbox_canary_reads_private_sql_marker_when_stdout_is_consumed(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        codex,
        "_resolve_native_codex_helper",
        lambda _binary: Path("/opt/codex/bin/codex"),
    )
    monkeypatch.setattr(codex.shutil, "which", lambda _binary: "/usr/bin/psql")

    def runner(_argv, **kwargs):
        _write_canary_markers(kwargs["env"])
        return SimpleNamespace(returncode=0, stdout="", stderr="native warning")

    result = codex._codex_permission_profile_status(
        "/usr/bin/codex",
        direct_capabilities=_capabilities(tmp_path),
        runner=runner,
        authoring_cgroup_root=tmp_path / "host-cgroup",
    )

    assert result["status"] == "ready"
    assert result["checks"]["direct_production_sql"] is True
    assert "native warning" not in repr(result)


def test_codex_sandbox_canary_preserves_psql_launcher_symlink(
    monkeypatch,
    tmp_path: Path,
) -> None:
    target = tmp_path / "pg-wrapper"
    target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    target.chmod(0o755)
    launcher = tmp_path / "psql"
    launcher.symlink_to(target)
    observed: dict[str, str] = {}
    monkeypatch.setattr(
        codex,
        "_resolve_native_codex_helper",
        lambda _binary: Path("/opt/codex/bin/codex"),
    )
    monkeypatch.setattr(codex.shutil, "which", lambda _binary: str(launcher))

    def runner(_argv, **kwargs):
        environment = kwargs["env"]
        observed["psql"] = environment["AICHIVER_PREFLIGHT_PSQL"]
        _write_canary_markers(environment)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    result = codex._codex_permission_profile_status(
        "/usr/bin/codex",
        direct_capabilities=_capabilities(tmp_path),
        runner=runner,
        authoring_cgroup_root=tmp_path / "host-cgroup",
    )

    assert result["status"] == "ready"
    assert observed["psql"] == str(launcher)


def test_codex_sandbox_canary_rejects_zero_exit_without_exact_sql_marker(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        codex,
        "_resolve_native_codex_helper",
        lambda _binary: Path("/opt/codex/bin/codex"),
    )
    monkeypatch.setattr(codex.shutil, "which", lambda _binary: "/usr/bin/psql")

    def runner(_argv, **kwargs):
        _write_canary_markers(kwargs["env"], sql=None)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    result = codex._codex_permission_profile_status(
        "/usr/bin/codex",
        direct_capabilities=_capabilities(tmp_path),
        runner=runner,
        authoring_cgroup_root=tmp_path / "host-cgroup",
    )

    assert result["status"] == "not_ready"
    assert result["checks"]["direct_production_sql"] is False
    assert result["reason"] == "direct_capability_canary_failed"


def test_codex_sandbox_canary_fails_closed_without_returning_database_output(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        codex,
        "_resolve_native_codex_helper",
        lambda _binary: Path("/opt/codex/bin/codex"),
    )
    monkeypatch.setattr(codex.shutil, "which", lambda _binary: "/usr/bin/psql")

    def runner(_argv, **kwargs):
        _write_canary_markers(kwargs["env"])
        return SimpleNamespace(
            returncode=2,
            stdout="",
            stderr="connection rejected for top-secret",
        )

    result = codex._codex_permission_profile_status(
        "/usr/bin/codex",
        direct_capabilities=_capabilities(tmp_path),
        runner=runner,
        authoring_cgroup_root=tmp_path / "host-cgroup",
    )

    assert result["status"] == "not_ready"
    assert result["checks"]["direct_production_sql"] is False
    assert result["reason"] == "direct_capability_canary_failed"
    assert "top-secret" not in repr(result)


def test_codex_sandbox_canary_requires_host_only_cgroup_and_capabilities(
    tmp_path: Path,
) -> None:
    assert codex._codex_permission_profile_status(
        "/usr/bin/codex",
        direct_capabilities=_capabilities(tmp_path),
        authoring_cgroup_root=None,
    )["reason"] == "authoring_cgroup_root_unavailable"
    assert codex._codex_permission_profile_status(
        "/usr/bin/codex",
        direct_capabilities=None,
        authoring_cgroup_root=tmp_path / "host-cgroup",
    )["reason"] == "direct_authoring_capabilities_unavailable"
