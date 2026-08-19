from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.site_ai.authoring.agents.codex import home, native_runtime, provider
from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError
from aichiver.site_ai.authoring.visibility.scan import (
    audit_model_visible_value,
)
from tests.unit.site_ai.authoring.agents.codex.support import (
    _REAL_PREPARE_SITE_AI_CODEX_HOME,
    _mark_isolated_codex_home_owner_stale,
)


def test_anonymous_codex_runtime_paths_are_fresh_empty_and_allowlisted(
    monkeypatch,
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "codex-agent-runtime"
    monkeypatch.setattr(
        native_runtime,
        "site_ai_codex_anonymous_runtime_root",
        lambda: runtime_root,
    )

    def prepare_home(path, **_kwargs):
        Path(path).mkdir(mode=0o700)
        return {}

    monkeypatch.setattr(home, "prepare_site_ai_codex_home", prepare_home)
    runtime = home.prepare_site_ai_codex_runtime()
    workspace = runtime["workspace"]
    codex_home = runtime["codex_home"]

    assert workspace.parent == codex_home.parent == runtime["session_root"]
    assert workspace.name == "workspace"
    assert codex_home.name == "codex-home"
    assert list(workspace.iterdir()) == []
    literals = native_runtime._anonymous_cli_path_literals(workspace, codex_home)
    assert literals == (str(workspace.resolve()), str(codex_home.resolve()))

    audit = audit_model_visible_value(
        {"cwd": str(workspace), "skills": str(codex_home / "skills")},
        forbidden_values={"host_path": literals},
        allowed_literals=literals,
    )
    assert audit["passed"] is True

    outside = tmp_path / "evaluation-run" / "workspace"
    outside.mkdir(parents=True)
    with pytest.raises(CodexAgentTurnError, match="anonymous Codex CLI paths"):
        native_runtime._anonymous_cli_path_literals(outside, codex_home)


def test_anonymous_codex_runtime_rejects_inherited_project_instructions(
    monkeypatch,
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "codex-agent-runtime"
    (tmp_path / "AGENTS.md").write_text("hidden instructions", encoding="utf-8")
    monkeypatch.setattr(
        native_runtime,
        "site_ai_codex_anonymous_runtime_root",
        lambda: runtime_root,
    )

    with pytest.raises(CodexAgentTurnError, match="instruction ancestry is not clean"):
        home.prepare_site_ai_codex_runtime()


def test_isolated_codex_home_rejects_later_config_widening(tmp_path) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    (target / "config.toml").write_text(
        'mcp_servers = { leak = { command = "/bin/false" } }\n',
        encoding="utf-8",
    )

    with pytest.raises(CodexAgentTurnError, match="unsafe settings"):
        _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)


@pytest.mark.parametrize("mode", (0o755, 0o770))
def test_isolated_codex_home_rejects_widened_home_on_reuse(
    tmp_path: Path,
    mode: int,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    target.chmod(mode)

    with pytest.raises(CodexAgentTurnError, match="private owned directory"):
        _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)


@pytest.mark.parametrize(
    "relative",
    (
        home.SITE_AI_CODEX_HOME_MARKER,
        "config.toml",
        "auth.json",
    ),
)
def test_isolated_codex_home_rejects_widened_private_file_on_reuse(
    tmp_path: Path,
    relative: str,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_text("credential", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    (target / relative).chmod(0o644)

    with pytest.raises(CodexAgentTurnError, match="private owned regular file"):
        _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)


def test_isolated_codex_home_rejects_foreign_home_owner_on_reuse(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    real_lstat = Path.lstat

    def foreign_lstat(path: Path):
        identity = real_lstat(path)
        if path == target:
            return SimpleNamespace(
                st_mode=identity.st_mode,
                st_uid=identity.st_uid + 1,
            )
        return identity

    monkeypatch.setattr(Path, "lstat", foreign_lstat)

    with pytest.raises(CodexAgentTurnError, match="private owned directory"):
        _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)


def test_isolated_codex_home_rejects_symlinked_sessions_root_on_reuse(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    outside = tmp_path / "outside-sessions"
    source.mkdir()
    outside.mkdir(mode=0o700)
    (source / "config.toml").write_text("", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    (target / "sessions").rmdir()
    (target / "sessions").symlink_to(outside, target_is_directory=True)

    with pytest.raises(CodexAgentTurnError, match="private owned directory"):
        _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)

    assert (target / "sessions").is_symlink()
    assert outside.is_dir()


def test_isolated_codex_home_cleanup_removes_only_secret_copies(tmp_path) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_bytes(b'{"synthetic":"credential"}')
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    rollout = target / "sessions" / "rollout.jsonl"
    rollout.parent.mkdir(exist_ok=True)
    rollout.write_text("audit", encoding="utf-8")

    home.cleanup_site_ai_codex_home(target)
    home.cleanup_site_ai_codex_home(target)

    assert not (target / "config.toml").exists()
    assert not (target / "auth.json").exists()
    assert rollout.read_text(encoding="utf-8") == "audit"
    assert (source / "config.toml").exists()
    assert (source / "auth.json").exists()


def test_stale_codex_home_scrub_removes_fixed_pending_secret_copies(
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "runs" / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_text("copied", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    pending_paths = (
        target / ".config.toml.pending",
        target / ".auth.json.pending",
    )
    for pending in pending_paths:
        pending.write_text("synthetic-crash-residue", encoding="utf-8")
        pending.chmod(0o600)
    _mark_isolated_codex_home_owner_stale(target)

    audit = home.scrub_stale_site_ai_codex_homes(tmp_path / "runs")

    assert audit == {"homes_checked": 1, "active_homes": 0, "stale_homes": 1}
    assert all(not os.path.lexists(path) for path in pending_paths)
    assert not (target / "config.toml").exists()
    assert not (target / "auth.json").exists()


def test_stale_codex_home_scrub_rejects_pending_symlink_atomically(
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "runs" / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_text("copied", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    outside = tmp_path / "outside-pending-target"
    outside.write_text("must-not-delete", encoding="utf-8")
    pending = target / ".auth.json.pending"
    pending.symlink_to(outside)
    _mark_isolated_codex_home_owner_stale(target)

    with pytest.raises(CodexAgentTurnError, match="secret copy is invalid"):
        home.scrub_stale_site_ai_codex_homes(tmp_path / "runs")

    assert pending.is_symlink()
    assert outside.read_text(encoding="utf-8") == "must-not-delete"
    assert (target / "config.toml").is_file()
    assert (target / "auth.json").is_file()


def test_stale_codex_home_scrub_requires_exact_pending_mode(tmp_path) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "runs" / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_text("copied", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    pending = target / ".config.toml.pending"
    pending.write_text("synthetic-crash-residue", encoding="utf-8")
    pending.chmod(0o400)
    _mark_isolated_codex_home_owner_stale(target)

    with pytest.raises(CodexAgentTurnError, match="secret copy is invalid"):
        home.scrub_stale_site_ai_codex_homes(tmp_path / "runs")

    assert pending.read_text(encoding="utf-8") == "synthetic-crash-residue"
    assert (target / "config.toml").is_file()
    assert (target / "auth.json").is_file()


def test_stale_codex_home_scrub_requires_current_pending_owner(
    monkeypatch,
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "runs" / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_text("copied", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    pending = target / ".auth.json.pending"
    pending.write_text("synthetic-crash-residue", encoding="utf-8")
    pending.chmod(0o600)
    _mark_isolated_codex_home_owner_stale(target)
    real_stat = Path.stat

    def foreign_pending_stat(path: Path, *args, **kwargs):
        info = real_stat(path, *args, **kwargs)
        if path == pending:
            return SimpleNamespace(st_mode=info.st_mode, st_uid=info.st_uid + 1)
        return info

    monkeypatch.setattr(Path, "stat", foreign_pending_stat)

    with pytest.raises(CodexAgentTurnError, match="secret copy is invalid"):
        home.scrub_stale_site_ai_codex_homes(tmp_path / "runs")

    assert pending.read_text(encoding="utf-8") == "synthetic-crash-residue"
    assert (target / "config.toml").is_file()
    assert (target / "auth.json").is_file()


def test_stale_codex_home_scrub_removes_only_secret_copies(tmp_path) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "runs" / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_bytes(b'{"synthetic":"credential"}')
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    rollout = target / "sessions" / "rollout.jsonl"
    rollout.parent.mkdir(exist_ok=True)
    rollout.write_text("audit", encoding="utf-8")
    _mark_isolated_codex_home_owner_stale(target)

    audit = home.scrub_stale_site_ai_codex_homes(tmp_path / "runs")

    assert audit == {"homes_checked": 1, "active_homes": 0, "stale_homes": 1}
    assert not (target / "config.toml").exists()
    assert not (target / "auth.json").exists()
    assert rollout.read_text(encoding="utf-8") == "audit"
    assert (target / home.SITE_AI_CODEX_HOME_MARKER).is_file()
    # A repeated crash scrub is state-idempotent and retains audit evidence.
    home.scrub_stale_site_ai_codex_homes(tmp_path / "runs")
    assert rollout.read_text(encoding="utf-8") == "audit"


def test_stale_codex_home_scrub_preserves_active_home(tmp_path) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "runs" / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_bytes(b'{"synthetic":"credential"}')
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)

    audit = home.scrub_stale_site_ai_codex_homes(tmp_path / "runs")

    assert audit == {"homes_checked": 1, "active_homes": 1, "stale_homes": 0}
    assert (target / "config.toml").is_file()
    assert (target / "auth.json").is_file()


def test_stale_codex_home_scrub_rejects_fake_marker(tmp_path) -> None:
    target = tmp_path / "runs" / "run-a" / "codex-home"
    target.mkdir(parents=True)
    secret = target / "auth.json"
    secret.write_text("do-not-delete", encoding="utf-8")
    (target / home.SITE_AI_CODEX_HOME_MARKER).write_text(
        json.dumps({"profile": home.SITE_AI_CODEX_HOME_PROFILE}),
        encoding="utf-8",
    )

    with pytest.raises(CodexAgentTurnError, match="scrub marker is invalid"):
        home.scrub_stale_site_ai_codex_homes(tmp_path / "runs")

    assert secret.read_text(encoding="utf-8") == "do-not-delete"


def test_stale_codex_home_scrub_rejects_symlink_escape(tmp_path) -> None:
    runs = tmp_path / "runs"
    run = runs / "run-a"
    outside = tmp_path / "outside"
    run.mkdir(parents=True)
    outside.mkdir()
    secret = outside / "auth.json"
    secret.write_text("do-not-delete", encoding="utf-8")
    (run / "codex-home").symlink_to(outside, target_is_directory=True)

    with pytest.raises(CodexAgentTurnError, match="scrub target is invalid"):
        home.scrub_stale_site_ai_codex_homes(runs)

    assert secret.read_text(encoding="utf-8") == "do-not-delete"


def test_stale_codex_home_scrub_rejects_symlink_secret_atomically(
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "runs" / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    (source / "auth.json").write_text("copied", encoding="utf-8")
    _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)
    outside = tmp_path / "outside-secret"
    outside.write_text("do-not-delete", encoding="utf-8")
    (target / "auth.json").unlink()
    (target / "auth.json").symlink_to(outside)
    _mark_isolated_codex_home_owner_stale(target)

    with pytest.raises(CodexAgentTurnError, match="secret copy is invalid"):
        home.scrub_stale_site_ai_codex_homes(tmp_path / "runs")

    assert (target / "config.toml").is_file()
    assert outside.read_text(encoding="utf-8") == "do-not-delete"


def test_prepare_codex_home_cleanup_does_not_mask_root_error(
    monkeypatch,
    tmp_path,
) -> None:
    source = tmp_path / "source-home"
    target = tmp_path / "runs" / "run-a" / "codex-home"
    source.mkdir()
    (source / "config.toml").write_text("", encoding="utf-8")
    root_error = RuntimeError("synthetic auth-copy failure")
    monkeypatch.setattr(
        provider,
        "_copy_source_auth",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(root_error),
    )
    original_unlink = Path.unlink

    def _flaky_unlink(path: Path, *, missing_ok: bool = False) -> None:
        if path == target / "config.toml":
            raise PermissionError("synthetic cleanup failure")
        original_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", _flaky_unlink)

    with pytest.raises(RuntimeError) as raised:
        _REAL_PREPARE_SITE_AI_CODEX_HOME(target, source_codex_home=source)

    assert raised.value is root_error
    assert (target / home.SITE_AI_CODEX_HOME_MARKER).is_file()
    assert (target / "config.toml").is_file()
    monkeypatch.setattr(Path, "unlink", original_unlink)
    _mark_isolated_codex_home_owner_stale(target)

    home.scrub_stale_site_ai_codex_homes(tmp_path / "runs")

    assert not (target / "config.toml").exists()
    assert (target / home.SITE_AI_CODEX_HOME_MARKER).is_file()


def test_codex_sessions_root_is_created_private_and_revalidated(
    tmp_path: Path,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir(mode=0o700)

    home._ensure_private_codex_sessions_root(codex_home)
    sessions = codex_home / "sessions"
    assert stat.S_IMODE(sessions.stat().st_mode) == 0o700

    sessions.chmod(0o755)
    with pytest.raises(CodexAgentTurnError, match="private owned directory"):
        home._ensure_private_codex_sessions_root(codex_home)
