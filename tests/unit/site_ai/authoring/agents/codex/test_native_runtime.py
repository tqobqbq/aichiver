from __future__ import annotations


import pytest

from aichiver.site_ai.authoring.agents.codex import home, native_runtime
from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError
from aichiver.site_ai.authoring.visibility.scan import (
    audit_model_visible_value,
)
from tests.unit.site_ai.authoring.agents.codex.support import (
    _REAL_RESOLVE_NATIVE_CODEX_HELPER,
    _build_anonymous_native_cleanup_tree,
)


def test_native_codex_helper_accepts_a_standalone_elf(tmp_path) -> None:
    helper = tmp_path / "codex"
    helper.write_bytes(b"\x7fELFtest")
    helper.chmod(0o755)

    assert _REAL_RESOLVE_NATIVE_CODEX_HELPER(helper) == helper.resolve()


def test_native_codex_helper_resolves_the_npm_platform_package(
    monkeypatch,
    tmp_path,
) -> None:
    package_root = tmp_path / "node_modules" / "@openai" / "codex"
    launcher = package_root / "bin" / "codex.js"
    helper = (
        package_root
        / "node_modules"
        / "@openai"
        / "codex-linux-x64"
        / "vendor"
        / "x86_64-unknown-linux-musl"
        / "bin"
        / "codex"
    )
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    launcher.chmod(0o755)
    helper.parent.mkdir(parents=True)
    helper.write_bytes(b"\x7fELFtest")
    helper.chmod(0o755)
    monkeypatch.setattr(native_runtime.platform, "system", lambda: "Linux")
    monkeypatch.setattr(native_runtime.platform, "machine", lambda: "x86_64")
    monkeypatch.delenv("CODEX_MANAGED_PACKAGE_ROOT", raising=False)

    assert _REAL_RESOLVE_NATIVE_CODEX_HELPER(launcher) == helper.resolve()


def test_native_codex_helper_fails_closed_for_a_non_native_launcher(
    monkeypatch,
    tmp_path,
) -> None:
    launcher = tmp_path / "codex.js"
    launcher.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    launcher.chmod(0o755)
    monkeypatch.setattr(native_runtime.platform, "system", lambda: "Linux")
    monkeypatch.setattr(native_runtime.platform, "machine", lambda: "x86_64")
    monkeypatch.delenv("CODEX_MANAGED_PACKAGE_ROOT", raising=False)

    with pytest.raises(
        CodexAgentTurnError, match="native sandbox helper is unavailable"
    ):
        _REAL_RESOLVE_NATIVE_CODEX_HELPER(launcher)


def test_anonymous_native_runtime_maps_cli_and_shell_under_session(
    monkeypatch,
    tmp_path,
) -> None:
    runtime_root = tmp_path / "codex-agent-runtime"
    native_runtime_root = tmp_path / "codex-agent-native-runtime"
    monkeypatch.setattr(
        native_runtime,
        "site_ai_codex_anonymous_runtime_root",
        lambda: runtime_root,
    )
    monkeypatch.setattr(
        native_runtime,
        "site_ai_codex_anonymous_native_runtime_root",
        lambda: native_runtime_root,
    )
    session_root = runtime_root / ("session-" + "a" * 32)
    workspace = session_root / "workspace"
    codex_home = session_root / "codex-home"
    workspace.mkdir(parents=True)
    codex_home.mkdir()
    source_root = tmp_path / "source-native"
    source_helper = source_root / "bin" / "codex"
    source_code_mode_host = source_root / "bin" / "codex-code-mode-host"
    source_zsh = source_root / "codex-resources" / "zsh" / "bin" / "zsh"
    source_helper.parent.mkdir(parents=True)
    source_zsh.parent.mkdir(parents=True)
    for source in (source_helper, source_code_mode_host, source_zsh):
        source.write_bytes(b"\x7fELFtest")
        source.chmod(0o755)

    helper, native_root = native_runtime._prepare_anonymous_codex_native_runtime(
        codex_home,
        source_helper,
    )

    assert helper == native_root / "bin" / "codex"
    assert native_root == native_runtime_root / session_root.name
    assert native_root.parent != session_root
    code_mode_host = native_root / "bin/codex-code-mode-host"
    assert code_mode_host.is_file()
    assert (native_root / "codex-resources/zsh/bin/zsh").is_file()
    assert helper.stat().st_ino == source_helper.stat().st_ino
    assert code_mode_host.stat().st_ino == source_code_mode_host.stat().st_ino
    assert sorted(
        str(path.relative_to(native_root))
        for path in native_root.rglob("*")
        if path.is_file()
    ) == [
        "bin/codex",
        "bin/codex-code-mode-host",
        "codex-resources/zsh/bin/zsh",
    ]
    assert (
        audit_model_visible_value(
            {
                "helper": str(helper),
                "code_mode_host": str(code_mode_host),
                "shell": str(native_root / "codex-resources/zsh/bin/zsh"),
            },
            forbidden_values={"host_path": [str(source_root)]},
            allowed_literals=[str(native_root)],
        )["passed"]
        is True
    )
    repeated_helper, repeated_root = (
        native_runtime._prepare_anonymous_codex_native_runtime(
            codex_home,
            source_helper,
        )
    )
    assert (repeated_helper, repeated_root) == (helper, native_root)

    home.cleanup_site_ai_codex_home(codex_home)

    assert not native_root.exists()
    assert codex_home.is_dir()


def test_anonymous_native_runtime_cleanup_rejects_extra_entry(
    monkeypatch,
    tmp_path,
) -> None:
    codex_home, native_root, expected_files = _build_anonymous_native_cleanup_tree(
        monkeypatch, tmp_path
    )
    unexpected = native_root / "unexpected"
    unexpected.write_bytes(b"must-not-delete")

    with pytest.raises(
        CodexAgentTurnError,
        match="anonymous Codex native runtime cleanup is invalid",
    ):
        native_runtime._cleanup_anonymous_codex_native_runtime(codex_home)

    assert unexpected.read_bytes() == b"must-not-delete"
    assert all(path.is_file() for path in expected_files)


def test_anonymous_native_runtime_cleanup_rejects_nested_symlink_without_escape(
    monkeypatch,
    tmp_path,
) -> None:
    codex_home, native_root, expected_files = _build_anonymous_native_cleanup_tree(
        monkeypatch, tmp_path
    )
    outside = tmp_path / "outside-native-cleanup-target"
    outside.write_bytes(b"must-not-delete")
    nested_link = native_root / "codex-resources/zsh/bin/escape"
    nested_link.symlink_to(outside)

    with pytest.raises(
        CodexAgentTurnError,
        match="anonymous Codex native runtime cleanup is invalid",
    ) as caught:
        native_runtime._cleanup_anonymous_codex_native_runtime(codex_home)

    assert outside.read_bytes() == b"must-not-delete"
    assert nested_link.is_symlink()
    assert all(path.is_file() for path in expected_files)
    assert str(outside) not in str(caught.value)


@pytest.mark.parametrize(
    ("relative_target", "unsafe_mode"),
    (
        ("bin/codex", 0o775),
        ("bin/codex-code-mode-host", 0o757),
        ("bin", 0o770),
        ("codex-resources/zsh", 0o707),
    ),
    ids=(
        "group-writable-file",
        "world-writable-file",
        "group-writable-directory",
        "world-writable-directory",
    ),
)
def test_anonymous_native_runtime_cleanup_rejects_unsafe_modes(
    monkeypatch,
    tmp_path,
    relative_target,
    unsafe_mode,
) -> None:
    codex_home, native_root, expected_files = _build_anonymous_native_cleanup_tree(
        monkeypatch, tmp_path
    )
    unsafe_target = native_root / relative_target
    unsafe_target.chmod(unsafe_mode)

    with pytest.raises(CodexAgentTurnError, match="invalid"):
        native_runtime._cleanup_anonymous_codex_native_runtime(codex_home)

    assert native_root.is_dir()
    assert all(path.is_file() for path in expected_files)
    assert unsafe_target.stat().st_mode & 0o777 == unsafe_mode


@pytest.mark.parametrize(
    ("session_name", "codex_home_name", "native_session_name"),
    (
        ("run-" + "d" * 32, "codex-home", None),
        ("session-" + "e" * 32, "not-codex-home", None),
        ("session-" + "f" * 32, "codex-home", "session-" + "0" * 32),
    ),
    ids=("invalid-session-name", "invalid-home-name", "different-native-session"),
)
def test_anonymous_native_runtime_cleanup_ignores_wrong_mapping(
    monkeypatch,
    tmp_path,
    session_name,
    codex_home_name,
    native_session_name,
) -> None:
    codex_home, native_root, expected_files = _build_anonymous_native_cleanup_tree(
        monkeypatch,
        tmp_path,
        session_name=session_name,
        codex_home_name=codex_home_name,
        native_session_name=native_session_name,
    )

    native_runtime._cleanup_anonymous_codex_native_runtime(codex_home)

    assert native_root.is_dir()
    assert all(path.is_file() for path in expected_files)


def test_anonymous_native_runtime_rejects_missing_code_mode_host_without_paths(
    monkeypatch,
    tmp_path,
) -> None:
    runtime_root = tmp_path / "codex-agent-runtime"
    native_runtime_root = tmp_path / "codex-agent-native-runtime"
    monkeypatch.setattr(
        native_runtime,
        "site_ai_codex_anonymous_runtime_root",
        lambda: runtime_root,
    )
    monkeypatch.setattr(
        native_runtime,
        "site_ai_codex_anonymous_native_runtime_root",
        lambda: native_runtime_root,
    )
    session_root = runtime_root / ("session-" + "b" * 32)
    workspace = session_root / "workspace"
    codex_home = session_root / "codex-home"
    workspace.mkdir(parents=True)
    codex_home.mkdir()
    source_root = tmp_path / "private-source-native"
    source_helper = source_root / "bin" / "codex"
    source_zsh = source_root / "codex-resources/zsh/bin/zsh"
    source_helper.parent.mkdir(parents=True)
    source_zsh.parent.mkdir(parents=True)
    for source in (source_helper, source_zsh):
        source.write_bytes(b"\x7fELFtest")
        source.chmod(0o755)

    with pytest.raises(CodexAgentTurnError) as caught:
        native_runtime._prepare_anonymous_codex_native_runtime(
            codex_home,
            source_helper,
        )

    assert str(caught.value) == "anonymous Codex native runtime source is invalid"
    assert str(source_root) not in str(caught.value)
    assert not (native_runtime_root / session_root.name).exists()


def test_anonymous_native_runtime_rejects_group_writable_source(tmp_path) -> None:
    source_root = tmp_path / "private-source-native"
    source_helper = source_root / "bin/codex"
    source_code_mode_host = source_root / "bin/codex-code-mode-host"
    source_zsh = source_root / "codex-resources/zsh/bin/zsh"
    source_helper.parent.mkdir(parents=True)
    source_zsh.parent.mkdir(parents=True)
    for source in (source_helper, source_code_mode_host, source_zsh):
        source.write_bytes(b"\x7fELFtest")
        source.chmod(0o755)
    source_code_mode_host.chmod(0o775)

    with pytest.raises(CodexAgentTurnError) as caught:
        native_runtime._materialize_codex_native_runtime(
            tmp_path / "anonymous-native",
            source_helper,
        )

    assert str(caught.value) == "anonymous Codex native runtime source is invalid"
    assert str(source_root) not in str(caught.value)


def test_existing_native_runtime_rejects_same_size_elf_replacement(tmp_path) -> None:
    source_root = tmp_path / "private-source-native"
    source_helper = source_root / "bin/codex"
    source_code_mode_host = source_root / "bin/codex-code-mode-host"
    source_zsh = source_root / "codex-resources/zsh/bin/zsh"
    source_helper.parent.mkdir(parents=True)
    source_zsh.parent.mkdir(parents=True)
    for source in (source_helper, source_code_mode_host, source_zsh):
        source.write_bytes(b"\x7fELFtest")
        source.chmod(0o755)

    target_root = tmp_path / "anonymous-native"
    target_helper = target_root / "bin/codex"
    target_code_mode_host = target_root / "bin/codex-code-mode-host"
    target_zsh = target_root / "codex-resources/zsh/bin/zsh"
    target_helper.parent.mkdir(parents=True)
    target_zsh.parent.mkdir(parents=True)
    for target in (target_helper, target_code_mode_host, target_zsh):
        target.write_bytes(b"\x7fELFtest")
        target.chmod(0o755)
    target_code_mode_host.write_bytes(b"\x7fELFevil")

    with pytest.raises(CodexAgentTurnError) as caught:
        native_runtime._materialize_codex_native_runtime(
            target_root,
            source_helper,
        )

    assert str(caught.value) == "anonymous Codex native runtime copy is invalid"
    assert str(target_root) not in str(caught.value)


def test_native_runtime_materialization_failure_is_path_free(
    monkeypatch,
    tmp_path,
) -> None:
    source_root = tmp_path / "private-source-native"
    source_helper = source_root / "bin/codex"
    source_code_mode_host = source_root / "bin/codex-code-mode-host"
    source_zsh = source_root / "codex-resources/zsh/bin/zsh"
    source_helper.parent.mkdir(parents=True)
    source_zsh.parent.mkdir(parents=True)
    for source in (source_helper, source_code_mode_host, source_zsh):
        source.write_bytes(b"\x7fELFtest")
        source.chmod(0o755)
    target_root = tmp_path / "private-target-runtime"
    monkeypatch.setattr(
        native_runtime.os,
        "link",
        lambda source, target: (_ for _ in ()).throw(
            OSError(f"cannot link {source} to {target}")
        ),
    )
    monkeypatch.setattr(
        native_runtime.shutil,
        "copy2",
        lambda source, target, **_kwargs: (_ for _ in ()).throw(
            OSError(f"cannot copy {source} to {target}")
        ),
    )

    with pytest.raises(CodexAgentTurnError) as caught:
        native_runtime._materialize_codex_native_runtime(
            target_root,
            source_helper,
        )

    assert str(caught.value) == (
        "anonymous Codex native runtime materialization failed"
    )
    assert str(source_root) not in str(caught.value)
    assert str(target_root) not in str(caught.value)
    assert not target_root.exists()
