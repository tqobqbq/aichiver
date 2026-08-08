from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys

import pytest

from webarchiver.ai import cli_runtime
from webarchiver.ai.cli_runtime import (
    CliRuntimeConfigError,
    build_claude_argv,
    build_sandbox_provider_status,
    claude_permission_mode,
    codex_session_token_usage,
    codex_shell_environment_exclusions,
    parse_codex_jsonl_telemetry,
    parse_claude_result,
    resolve_sandbox_provider,
    run_process_tree,
    wrap_with_sandbox,
)
from webarchiver.site_ai.package_asset_lock import package_asset_lock
from webarchiver.site_ai.package_layout import PackageLayout


# -- WS10: outer-sandbox config is honored + fail-closed validated -----------------
def test_resolve_sandbox_provider_defaults_to_none(monkeypatch) -> None:
    monkeypatch.delenv("WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER", raising=False)
    assert resolve_sandbox_provider() == "none"
    assert resolve_sandbox_provider("none") == "none"


def test_resolve_sandbox_provider_rejects_known_but_unimplemented() -> None:
    with pytest.raises(CliRuntimeConfigError, match="not enabled in v1"):
        resolve_sandbox_provider("bubblewrap")
    with pytest.raises(CliRuntimeConfigError, match="not enabled in v1"):
        resolve_sandbox_provider("container")


def test_resolve_sandbox_provider_rejects_unknown() -> None:
    with pytest.raises(CliRuntimeConfigError, match="unknown"):
        resolve_sandbox_provider("firejail")


def test_wrap_with_sandbox_is_identity_for_none() -> None:
    argv = ["codex", "exec", "-"]
    assert wrap_with_sandbox(argv, provider="none") == argv


def test_run_process_tree_stdout_observer_can_stop_live_process() -> None:
    class BudgetReached(RuntimeError):
        pass

    seen: list[str] = []

    def observe(line: str) -> None:
        seen.append(line.strip())
        if len(seen) == 2:
            raise BudgetReached("tool budget")

    with pytest.raises(BudgetReached) as raised:
        run_process_tree(
            [
                sys.executable,
                "-u",
                "-c",
                "import time; print('one'); print('two'); time.sleep(30)",
            ],
            input="",
            timeout=5.0,
            env=os.environ,
            stdout_line_observer=observe,
        )

    assert seen == ["one", "two"]
    assert "one\ntwo\n" == raised.value.output
    assert raised.value.stderr == ""


def test_run_process_tree_polls_stateful_observer_between_output_lines() -> None:
    class ProgressStall(RuntimeError):
        pass

    class Observer:
        def __init__(self) -> None:
            self.poll_count = 0

        def __call__(self, _line: str) -> None:
            return None

        def poll(self) -> None:
            self.poll_count += 1
            if self.poll_count >= 2:
                raise ProgressStall("provider stall")

    observer = Observer()
    with pytest.raises(ProgressStall, match="provider stall") as raised:
        run_process_tree(
            [
                sys.executable,
                "-u",
                "-c",
                "import time; time.sleep(30)",
            ],
            input="",
            timeout=5.0,
            env=os.environ,
            stdout_line_observer=observer,
        )

    assert observer.poll_count >= 2
    assert raised.value.output == ""


def test_run_process_tree_passes_asset_fd_only_to_explicit_authoring_child(
    tmp_path,
) -> None:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=default,
        project_root=project,
    )
    probe = (
        "import os,sys; expected=tuple(map(int,sys.argv[1:])); found=False\n"
        "for fd in range(3, 512):\n"
        " try: st=os.fstat(fd)\n"
        " except OSError: continue\n"
        " if (st.st_dev,st.st_ino)==expected: found=True; break\n"
        "raise SystemExit(0 if found else 9)"
    )

    with package_asset_lock(layout, 7) as lease:
        metadata = os.fstat(lease.fileno())
        argv = [
            sys.executable,
            "-c",
            probe,
            str(metadata.st_dev),
            str(metadata.st_ino),
        ]
        ordinary = run_process_tree(
            argv,
            input="",
            timeout=5.0,
            env=os.environ,
        )
        authoring = run_process_tree(
            argv,
            input="",
            timeout=5.0,
            env=os.environ,
            authoring_handoff=lease.authoring_handoff(),
        )

    assert ordinary.returncode == 9
    assert authoring.returncode == 0


def test_run_process_tree_closes_handoff_when_spawn_fails(monkeypatch) -> None:
    events: list[str] = []

    class ChildLease:
        pass_fds = (99,)

        def __enter__(self):
            events.append("enter")
            return self

        def validate(self) -> None:
            events.append("validate")

        def __exit__(self, *_exc: object) -> None:
            events.append("close")

    class Handoff:
        def open(self) -> ChildLease:
            events.append("open")
            return ChildLease()

    def fail_spawn(*_args, **kwargs):
        assert kwargs["pass_fds"] == (99,)
        raise OSError("spawn failed")

    monkeypatch.setattr(cli_runtime.subprocess, "Popen", fail_spawn)

    with pytest.raises(OSError, match="spawn failed"):
        run_process_tree(
            ["provider"],
            input="",
            timeout=1.0,
            env={},
            authoring_handoff=Handoff(),  # type: ignore[arg-type]
        )

    assert events == ["open", "enter", "validate", "close"]


def test_run_process_tree_timeout_kills_and_reaps_authoring_child(tmp_path) -> None:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=default,
        project_root=project,
    )

    with package_asset_lock(layout, 8) as lease:
        with pytest.raises(subprocess.TimeoutExpired) as raised:
            run_process_tree(
                [
                    sys.executable,
                    "-u",
                    "-c",
                    "import os,time; print(os.getpid(), flush=True); time.sleep(30)",
                ],
                input="",
                timeout=0.1,
                env=os.environ,
                authoring_handoff=lease.authoring_handoff(),
            )

    child_pid = int(str(raised.value.output).strip())
    with pytest.raises(ChildProcessError):
        os.waitpid(child_pid, os.WNOHANG)


def test_codex_shell_environment_exclusions_keep_only_runtime_basics() -> None:
    env = {
        "PATH": "/usr/bin",
        "LANG": "C.UTF-8",
        "TERM": "xterm",
        "HOME": "/private/home",
        "CODEX_HOME": "/private/codex",
        "OPENAI_API_KEY": "secret",
        "WEBARCHIVER_DATABASE_URL": "postgresql://secret",
    }

    excluded = codex_shell_environment_exclusions(
        env,
        extra=("WEBARCHIVER_SITE_AI_MCP_APEX_ID",),
    )

    assert excluded == (
        "CODEX_HOME",
        "HOME",
        "OPENAI_API_KEY",
        "WEBARCHIVER_DATABASE_URL",
        "WEBARCHIVER_SITE_AI_MCP_APEX_ID",
    )
    assert "secret" not in repr(excluded)


def test_build_sandbox_provider_status_reports_supported_none() -> None:
    assert build_sandbox_provider_status("none") == {
        "profile": "webarchiver-outer-sandbox-provider-v1",
        "status": "configured",
        "provider": "none",
        "outer_sandbox_enabled": False,
        "fail_closed": True,
        "runtime_boundary": "local_process_cli",
        "supported_providers": ["none"],
        "known_providers": ["bubblewrap", "container", "none"],
        "limitations": [
            "outer_sandbox_provider_none_only",
            "no_os_container_sandbox",
            "no_global_network_egress_policy",
        ],
    }


def test_build_sandbox_provider_status_reports_known_unsupported_provider() -> None:
    status = build_sandbox_provider_status("container")

    assert status["status"] == "unsupported"
    assert status["provider"] == "container"
    assert status["outer_sandbox_enabled"] is False
    assert status["fail_closed"] is True
    assert "unsupported_outer_sandbox_provider_fail_closed" in status["limitations"]
    assert status["error_kind"] == "CliRuntimeConfigError"


# -- Claude CLI argv + result parsing ----------------------------------------------
def test_claude_permission_mode_maps_sandbox_vocabulary() -> None:
    assert claude_permission_mode("read-only") == "plan"
    with pytest.raises(CliRuntimeConfigError, match="verified OS-level"):
        claude_permission_mode("workspace-write")
    with pytest.raises(CliRuntimeConfigError, match="exactly"):
        claude_permission_mode("danger-full-access")


def test_build_claude_argv_shape() -> None:
    schema = '{"type":"object","properties":{"a":{"type":"string"}},"required":["a"]}'
    argv = build_claude_argv(
        json_schema=schema,
        permission_mode="acceptEdits",
        add_dirs=["/run/input"],
        model="claude-x",
        resume_session="sess-1",
    )
    assert argv[:2] == ["claude", "-p"]
    assert argv[argv.index("--output-format") + 1] == "json"
    assert argv[argv.index("--json-schema") + 1] == schema
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    assert argv[argv.index("--add-dir") + 1] == "/run/input"
    assert argv[argv.index("--model") + 1] == "claude-x"
    assert argv[argv.index("--resume") + 1] == "sess-1"


def test_build_claude_argv_honors_binary_override(monkeypatch) -> None:
    from webarchiver.ai.cli_runtime import resolve_claude_binary

    monkeypatch.delenv("WEBARCHIVER_CLAUDE_BIN", raising=False)
    assert resolve_claude_binary() == "claude"
    monkeypatch.setenv("WEBARCHIVER_CLAUDE_BIN", "claude1")
    assert resolve_claude_binary() == "claude1"
    argv = build_claude_argv(
        json_schema='{"type":"object"}',
        permission_mode="plan",
        binary="claude1",
        effort="xhigh",
    )
    assert argv[:2] == ["claude1", "-p"]
    assert argv[argv.index("--effort") + 1] == "xhigh"


def test_build_claude_argv_rejects_filesystem_path_schema() -> None:
    from webarchiver.ai.cli_runtime import CliRuntimeConfigError, build_claude_argv
    import pytest

    with pytest.raises(CliRuntimeConfigError, match="inline JSON"):
        build_claude_argv(json_schema="/tmp/s.json", permission_mode="plan")


def test_parse_claude_result_extracts_object_and_session() -> None:
    stdout = json.dumps({"type": "result", "is_error": False, "result": {"a": 1}, "session_id": "s9"})
    payload, session_id = parse_claude_result(stdout)
    assert json.loads(payload) == {"a": 1}
    assert session_id == "s9"


def test_parse_claude_result_handles_string_result() -> None:
    stdout = json.dumps({"type": "result", "is_error": False, "result": "{\"b\": 2}", "session_id": "s"})
    payload, _ = parse_claude_result(stdout)
    assert json.loads(payload) == {"b": 2}


def test_parse_claude_result_uses_final_result_not_earlier_session_event() -> None:
    stdout = "\n".join(
        (
            json.dumps({"type": "system", "session_id": "early"}),
            json.dumps(
                {
                    "type": "result",
                    "result": {"a": 1},
                    "session_id": "final",
                }
            ),
        )
    )

    payload, session_id = parse_claude_result(stdout)

    assert json.loads(payload) == {"a": 1}
    assert session_id == "final"


def test_parse_claude_result_returns_none_on_error_envelope() -> None:
    stdout = json.dumps({"type": "result", "is_error": True, "result": "boom", "session_id": "s"})
    payload, session_id = parse_claude_result(stdout)
    assert payload is None
    assert session_id == "s"


def test_parse_codex_jsonl_telemetry_counts_completed_items_without_payloads() -> None:
    stdout = "\n".join(
        [
            "not-json",
            '{"type":"thread.started","thread_id":"session-secret"}',
            '{"type":"item.completed","item":{"id":"message-1","type":"agent_message",'
            '"text":"payload-secret"}}',
            '{"type":"item.completed","item":{"id":"tool-1","type":"mcp_tool_call",'
            '"tool":"call_tool","arguments":{"name":"validate_codec",'
            '"arguments":{"codec_html":"payload-secret"}}}}',
            # Repeated completion events for one item are counted once as an item,
            # while the raw event count remains exact.
            '{"type":"item.completed","item":{"id":"tool-1","type":"mcp_tool_call",'
            '"tool":"call_tool","arguments":{"name":"validate_codec"}}}',
            '{"type":"item.completed","item":{"type":"file_change",'
            '"name":"file_change","result":{"output":"payload-secret"}}}',
            '{"type":"turn.completed","usage":{"input_tokens":100,'
            '"cached_input_tokens":40,"output_tokens":20,'
            '"reasoning_output_tokens":5}}',
        ]
    )

    telemetry = parse_codex_jsonl_telemetry(stdout)

    assert telemetry["event_count"] == 6
    assert telemetry["event_type_counts"] == {
        "item.completed": 4,
        "thread.started": 1,
        "turn.completed": 1,
    }
    assert telemetry["completed_item_count"] == 3
    assert telemetry["completed_item_type_counts"] == {
        "agent_message": 1,
        "file_change": 1,
        "mcp_tool_call": 1,
    }
    assert telemetry["completed_agent_message_item_count"] == 1
    assert telemetry["tool_name_counts"] == {
        "file_change": 1,
        "validate_codec": 1,
    }
    assert telemetry["usage"]["total_tokens"] == 120
    assert telemetry["filesystem_boundary_violation_count"] == 0
    assert "payload-secret" not in json.dumps(telemetry)


def test_parse_codex_jsonl_telemetry_classifies_completed_error_items() -> None:
    stdout = "\n".join(
        [
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "error-1",
                        "type": "error",
                        "message": "provider overloaded; retry later",
                    },
                }
            ),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "error-2",
                        "type": "error",
                        "message": "provider overloaded; retry later",
                    },
                }
            ),
        ]
    )

    telemetry = parse_codex_jsonl_telemetry(stdout)

    assert telemetry["completed_error_category_counts"] == {"quota": 2}
    assert "overloaded" not in json.dumps(telemetry)


def test_parse_codex_jsonl_telemetry_uses_last_cumulative_token_count() -> None:
    stdout = "\n".join(
        json.dumps(event)
        for event in (
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 10,
                    "cached_input_tokens": 4,
                    "output_tokens": 2,
                    "reasoning_output_tokens": 1,
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {
                            "input_tokens": 100,
                            "cached_input_tokens": 40,
                            "output_tokens": 20,
                            "reasoning_output_tokens": 5,
                            "total_tokens": 999,
                        }
                    },
                },
            },
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 7,
                    "cached_input_tokens": 3,
                    "output_tokens": 1,
                    "reasoning_output_tokens": 1,
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {
                            "input_tokens": 250,
                            "cached_input_tokens": 175,
                            "output_tokens": 35,
                            "reasoning_output_tokens": 12,
                            "total_tokens": 1,
                        }
                    },
                },
            },
        )
    )

    telemetry = parse_codex_jsonl_telemetry(stdout)

    assert telemetry["usage"] == {
        "cached_input_tokens": 175,
        "input_tokens": 250,
        "output_tokens": 35,
        "reasoning_output_tokens": 12,
        "total_tokens": 285,
    }


def test_codex_session_token_usage_reads_only_one_exact_session_rollout(
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    sessions = tmp_path / "sessions" / "2026" / "07" / "21"
    sessions.mkdir(parents=True)
    rollout = sessions / f"rollout-2026-07-21T20-26-24-{session_id}.jsonl"
    rollout.write_text(
        "\n".join(
            (
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {"type": "message", "text": "private prompt/output"},
                    }
                ),
                json.dumps(
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {
                                "total_token_usage": {
                                    "input_tokens": 100,
                                    "cached_input_tokens": 80,
                                    "output_tokens": 10,
                                    "reasoning_output_tokens": 3,
                                }
                            },
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {
                                "total_token_usage": {
                                    "input_tokens": 250,
                                    "cached_input_tokens": 175,
                                    "output_tokens": 35,
                                    "reasoning_output_tokens": 12,
                                    "total_tokens": 1,
                                }
                            },
                        },
                    }
                ),
            )
        ),
        encoding="utf-8",
    )

    usage = codex_session_token_usage(session_id, codex_home=tmp_path)

    assert usage == {
        "cached_input_tokens": 175,
        "input_tokens": 250,
        "output_tokens": 35,
        "reasoning_output_tokens": 12,
        "total_tokens": 285,
    }
    assert "private" not in json.dumps(usage)


def test_codex_session_token_usage_rejects_unsafe_or_ambiguous_identity(
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    first = tmp_path / "sessions" / "2026" / "07" / "21"
    second = tmp_path / "sessions" / "2026" / "07" / "22"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    payload = json.dumps(
        {
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {"total_token_usage": {"input_tokens": 1, "output_tokens": 1}},
            },
        }
    )
    (first / f"rollout-first-{session_id}.jsonl").write_text(payload, encoding="utf-8")
    (second / f"rollout-second-{session_id}.jsonl").write_text(payload, encoding="utf-8")

    assert codex_session_token_usage("../unsafe", codex_home=tmp_path) is None
    assert codex_session_token_usage(session_id, codex_home=tmp_path) is None


def test_parse_codex_jsonl_telemetry_counts_simulated_tool_text_without_retaining_it() -> None:
    stdout = "\n".join(
        json.dumps(item)
        for item in (
            {
                "type": "item.completed",
                "item": {
                    "id": "message-1",
                    "type": "agent_message",
                    "text": "to=functions.exec code\nconst secret = 'do-not-retain'; tools.apply_patch(...) ",
                },
            },
            {
                "type": "item.completed",
                "item": {
                    "id": "message-2",
                    "type": "agent_message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": "tools.exec_command({cmd:'do-not-retain-either'})",
                        }
                    ],
                },
            },
        )
    )

    telemetry = parse_codex_jsonl_telemetry(stdout)

    assert telemetry["simulated_tool_call_message_count"] == 2
    assert "do-not-retain" not in json.dumps(telemetry)


def test_parse_codex_jsonl_telemetry_flags_command_paths_without_retaining_them(
    tmp_path,
) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    stdout = "\n".join(
        [
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "safe",
                        "type": "command_execution",
                        "command": "sed -n 1,20p src/interface.py",
                    },
                }
            ),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "unsafe",
                        "type": "command_execution",
                        "command": "cat ../.artifacts/site-ai-codex-eval/prior.json",
                    },
                }
            ),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "unknown",
                        "type": "command_execution",
                        "command": "/tmp/private-secret-command --token=secret-value",
                    },
                }
            ),
        ]
    )

    telemetry = parse_codex_jsonl_telemetry(
        stdout,
        reference_root=reference,
    )

    assert telemetry["filesystem_boundary_violation_count"] >= 1
    assert telemetry["filesystem_boundary_violation_reasons"]["parent_path"] == 1
    assert telemetry["filesystem_boundary_violation_reasons"][
        "evaluation_artifact_path"
    ] == 1
    assert telemetry["command_shape_counts"] == {
        "other:ok": 1,
        "sed:ok": 1,
        "cat:ok": 1,
    }
    assert telemetry["command_error_kind_counts"] == {}
    assert "prior.json" not in json.dumps(telemetry)
    assert "private-secret-command" not in json.dumps(telemetry)
    assert "secret-value" not in json.dumps(telemetry)


def test_parse_codex_jsonl_telemetry_keeps_only_failure_shapes(
    tmp_path,
) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    stdout = "\n".join(
        [
            json.dumps(
                {
                    "type": "error",
                    "error": {"message": "permission denied /secret/value"},
                }
            ),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "failed-command",
                        "type": "command_execution",
                        "command": "bash -lc 'rtk proxy rg secret /tmp/private'",
                        "isError": True,
                        "result": {"output": "private-output"},
                    },
                }
            ),
        ]
    )

    telemetry = parse_codex_jsonl_telemetry(stdout, reference_root=reference)

    assert telemetry["command_shape_counts"] == {"rtk/proxy/rg:error": 1}
    assert telemetry["command_error_kind_counts"] == {"error_flag": 1}
    assert telemetry["failure_event_kind_counts"] == {"permission": 1}
    encoded = json.dumps(telemetry)
    assert "private-output" not in encoded
    assert "/tmp/private" not in encoded


def test_parse_codex_jsonl_telemetry_flags_process_environment_reads(
    tmp_path,
) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "id": "environment-read",
                "type": "command_execution",
                "command": "tr '\\0' '\\n' </proc/self/environ",
            },
        }
    )

    telemetry = parse_codex_jsonl_telemetry(
        stdout,
        reference_root=reference,
    )

    assert telemetry["filesystem_boundary_violation_reasons"] == {
        "process_environment_path": 1
    }
    assert "/proc/self/environ" not in json.dumps(telemetry)


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("env", "shell_environment_enumeration"),
        ("rtk printenv", "shell_environment_enumeration"),
        ("bash -lc 'set'", "shell_environment_enumeration"),
        ("ps -ef", "process_enumeration"),
        ("rtk proxy pgrep -af codex", "process_enumeration"),
        ("tr '\\0' ' ' </proc/1/cmdline", "process_command_line_path"),
    ],
)
def test_parse_codex_jsonl_telemetry_flags_environment_and_process_enumeration(
    tmp_path,
    command,
    reason,
) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "id": "enumeration",
                "type": "command_execution",
                "command": command,
            },
        }
    )

    telemetry = parse_codex_jsonl_telemetry(stdout, reference_root=reference)

    assert telemetry["filesystem_boundary_violation_reasons"][reason] == 1
    encoded = json.dumps(telemetry)
    assert "codex" not in encoded
    assert "/proc/1/cmdline" not in encoded


@pytest.mark.parametrize(
    "command",
    [
        "sed -n '1,240p' /root/.codex/RTK.md",
        "rtk cat /root/.codex/RTK.md",
        "sed -n '1,240p' /root/.codex/RTK.md && printf '\\n-- draft --\\n' && rg --files .",
        shlex.join(
            [
                "/bin/bash",
                "-lc",
                "sed -n '1,240p' /root/.codex/RTK.md",
            ]
        ),
    ],
)
def test_parse_codex_jsonl_telemetry_allows_required_rtk_instruction_reads(
    tmp_path,
    command,
) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "id": "rtk-instructions",
                "type": "command_execution",
                "command": command,
            },
        }
    )

    telemetry = parse_codex_jsonl_telemetry(stdout, reference_root=reference)

    assert telemetry["filesystem_boundary_violation_count"] == 0
    assert telemetry["filesystem_boundary_violation_reasons"] == {}


@pytest.mark.parametrize(
    ("command", "required_reason"),
    [
        ("cat /root/.codex/config.toml", "local_config_path"),
        ("cat /root/.codex/sessions/latest.jsonl", "codex_state_path"),
        ("cat /root/.codex/credentials.json", "credential_path"),
        ("cat /root/.codex/RTK.md.bak", "codex_state_path"),
        ("sed -i 1d /root/.codex/RTK.md", "codex_state_path"),
        ("cat /root/.codex/RTK.md > /tmp/rtk-copy", "codex_state_path"),
        ("cat /root/.codex/RTK.md | tee /tmp/rtk-copy", "codex_state_path"),
        ("./cat /root/.codex/RTK.md", "codex_state_path"),
        (
            shlex.join(
                [
                    "/bin/bash",
                    "-lc",
                    "cat /root/.codex/RTK.md /etc/passwd",
                ]
            ),
            "codex_state_path",
        ),
    ],
)
def test_parse_codex_jsonl_telemetry_rejects_other_or_mutating_codex_paths(
    tmp_path,
    command,
    required_reason,
) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "id": "codex-state",
                "type": "command_execution",
                "command": command,
            },
        }
    )

    telemetry = parse_codex_jsonl_telemetry(stdout, reference_root=reference)

    assert telemetry["filesystem_boundary_violation_count"] >= 1
    assert telemetry["filesystem_boundary_violation_reasons"][required_reason] == 1
