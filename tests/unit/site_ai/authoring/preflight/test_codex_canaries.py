from __future__ import annotations

from types import SimpleNamespace

from aichiver.site_ai.authoring.preflight.codex import (
    _codex_apps_launch_config_canary,
    _codex_apps_tool_guard_canary,
    _codex_code_mode_host_canary,
    _codex_strict_exec_config_canary,
)


def test_codex_apps_tool_guard_canary_denies_annotated_public_reads() -> None:
    assert _codex_apps_tool_guard_canary() is True


def test_codex_apps_launch_config_canary_requires_both_disable_layers() -> None:
    safe = [
        "codex",
        "--disable",
        "apps",
        "-c",
        "apps._default.enabled=false",
        "-c",
        "apps._default.destructive_enabled=false",
        "-c",
        "apps._default.open_world_enabled=false",
    ]
    assert _codex_apps_launch_config_canary(safe, list(safe)) is True

    for unsafe in (
        [item for item in safe if item != "apps"],
        [*safe, "--enable", "apps"],
        [*safe, "-c", "apps._default.enabled=true"],
        [*safe, "-c", "apps._default.open_world_enabled=true"],
    ):
        assert _codex_apps_launch_config_canary(unsafe) is False


def test_code_mode_host_canary_does_not_return_native_error_paths(tmp_path) -> None:
    host = tmp_path / "anonymous/native-runtime/bin/codex-code-mode-host"
    secret_path = "/host/private/npm/vendor/bin/codex-code-mode-host"

    def runner(_argv, **_kwargs):
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr=f"failed to load {secret_path}",
        )

    result = _codex_code_mode_host_canary(
        code_mode_host=host,
        run_env={},
        runner=runner,
    )

    assert result == {
        "profile": "aichiver-site-ai-code-mode-host-canary-v1",
        "status": "not_ready",
        "uses_real_llm": False,
        "reason": "code_mode_host_startup_failed",
    }
    assert secret_path not in str(result)


def test_codex_strict_exec_canary_rejects_unknown_configuration_field() -> None:
    observed: dict[str, object] = {}

    def runner(argv, **kwargs):
        observed["argv"] = argv
        observed["kwargs"] = kwargs
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="Error loading config.toml: unknown configuration field `apps`",
        )

    result = _codex_strict_exec_config_canary(
        argv=["/usr/bin/codex", "exec", "--strict-config", "probe"],
        run_env={"CODEX_HOME": "/isolated/codex-home"},
        runner=runner,
    )

    assert result == {
        "profile": "aichiver-site-ai-codex-strict-exec-canary-v1",
        "status": "not_ready",
        "uses_real_llm": False,
        "strict_config": True,
        "expected_failure": "invalid_output_schema",
        "observed_failure": "unknown_configuration_field",
        "returncode_nonzero": True,
        "reason": "codex_strict_exec_unknown_config",
    }
    assert observed["kwargs"]["input"] == ""


def test_codex_strict_exec_canary_sanitizes_code_mode_host_startup_path() -> None:
    anonymous_path = (
        "/tmp/codex-agent-runtime/session-"
        + "f" * 32
        + "/native-runtime/bin/codex-code-mode-host"
    )

    def runner(_argv, **_kwargs):
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr=(
                f"failed to spawn code-mode host {anonymous_path}: "
                "No such file or directory"
            ),
        )

    result = _codex_strict_exec_config_canary(
        argv=["/anonymous/native-runtime/bin/codex", "exec"],
        run_env={"CODEX_HOME": "/anonymous/codex-home"},
        runner=runner,
    )

    assert result == {
        "profile": "aichiver-site-ai-codex-strict-exec-canary-v1",
        "status": "not_ready",
        "uses_real_llm": False,
        "strict_config": True,
        "expected_failure": "invalid_output_schema",
        "observed_failure": "code_mode_host_startup",
        "returncode_nonzero": True,
        "reason": "codex_strict_exec_code_mode_host_failed",
    }
    assert anonymous_path not in str(result)


def test_codex_strict_exec_canary_does_not_claim_no_model_after_turn_start() -> None:
    def runner(_argv, **_kwargs):
        return SimpleNamespace(
            returncode=1,
            stdout='{"type":"turn.started"}\n',
            stderr="Output schema file contains invalid JSON",
        )

    result = _codex_strict_exec_config_canary(
        argv=["/anonymous/native-runtime/bin/codex", "exec"],
        run_env={"CODEX_HOME": "/anonymous/codex-home"},
        runner=runner,
    )

    assert result["status"] == "not_ready"
    assert result["uses_real_llm"] is True
    assert result["observed_failure"] == "model_activity"
    assert result["reason"] == "codex_strict_exec_model_activity"
