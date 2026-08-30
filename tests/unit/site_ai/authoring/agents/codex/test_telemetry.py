from __future__ import annotations

import json

from aichiver.site_ai.authoring.agents.codex.telemetry import (
    parse_codex_jsonl_telemetry,
)


def test_telemetry_counts_closed_shapes_without_retaining_values() -> None:
    secret = "never-retain-command-or-output"
    stdout = "\n".join(
        (
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "1",
                        "type": "command_execution",
                        "tool": "exec_command",
                        "command": secret,
                        "output": secret,
                        "status": "failed",
                    },
                }
            ),
            json.dumps(
                {
                    "type": "turn.completed",
                    "usage": {"input_tokens": 7, "output_tokens": 3},
                }
            ),
        )
    )

    metrics = parse_codex_jsonl_telemetry(stdout)

    assert metrics["tool_call_count"] == 1
    assert metrics["tool_name_counts"] == {"exec_command": 1}
    assert metrics["tool_error_name_counts"] == {"exec_command": 1}
    assert metrics["usage"]["total_tokens"] == 10
    assert secret not in repr(metrics)
