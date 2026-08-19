from __future__ import annotations

import json
import shlex

import pytest

from aichiver.site_ai.authoring.agents.codex.telemetry import (
    codex_session_token_usage,
    parse_codex_jsonl_telemetry,
)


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


def test_parse_codex_jsonl_telemetry_counts_web_search_as_a_tool() -> None:
    stdout = "\n".join(
        [
            '{"type":"item.completed","item":{"id":"search-1",'
            '"type":"web_search","query":"secret query"}}',
            '{"type":"item.completed","item":{"id":"search-1",'
            '"type":"web_search","query":"secret query"}}',
            '{"type":"item.completed","item":{"id":"message-1",'
            '"type":"agent_message","text":"secret answer"}}',
        ]
    )

    telemetry = parse_codex_jsonl_telemetry(stdout)

    assert telemetry["tool_call_count"] == 1
    assert telemetry["tool_name_counts"] == {"web_search": 1}
    assert telemetry["completed_item_type_counts"] == {
        "agent_message": 1,
        "web_search": 1,
    }
    assert "secret" not in json.dumps(telemetry)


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
    (second / f"rollout-second-{session_id}.jsonl").write_text(
        payload, encoding="utf-8"
    )

    assert codex_session_token_usage("../unsafe", codex_home=tmp_path) is None
    assert codex_session_token_usage(session_id, codex_home=tmp_path) is None


def test_parse_codex_jsonl_telemetry_counts_simulated_tool_text_without_retaining_it() -> (
    None
):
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
                        "command": "cat ../.artifacts/site-ai-real-generation/prior.json",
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
    assert (
        telemetry["filesystem_boundary_violation_reasons"]["evaluation_artifact_path"]
        == 1
    )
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
