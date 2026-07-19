import json
from types import SimpleNamespace

import pytest

from webarchiver.site_ai import mcp_stdio_probe


def test_stdio_probe_matches_every_phase_without_exposing_environment() -> None:
    calls: list[dict[str, object]] = []

    def runner(argv, **kwargs):
        phase = kwargs["env"]["WEBARCHIVER_SITE_AI_MCP_PHASE"]
        names = mcp_stdio_probe._expected_tool_names(phase)
        calls.append({"argv": argv, "phase": phase, "input": kwargs["input"]})
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "result": {"tools": [{"name": name} for name in names]},
                }
            )
            + "\n",
            stderr="",
        )

    result = mcp_stdio_probe.probe_mcp_stdio(
        runner=runner,
        env={"PRIVATE_VALUE": "must-not-leak"},
    )

    assert result["status"] == "ok"
    assert [row["phase"] for row in result["phases"]] == [
        "select",
        "write",
        "author",
        "repair",
    ]
    assert all(row["exact_surface"] is True for row in result["phases"])
    assert all("PRIVATE_VALUE" not in json.dumps(row) for row in result["phases"])
    assert len(calls) == 4
    assert all(call["argv"][-1] == "webarchiver.site_ai.mcp_server" for call in calls)
    assert all('"method":"tools/list"' in call["input"] for call in calls)


def test_stdio_probe_fails_closed_on_surface_mismatch() -> None:
    def runner(_argv, **_kwargs):
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "result": {"tools": [{"name": "unexpected"}]},
                }
            )
            + "\n",
            stderr="",
        )

    result = mcp_stdio_probe.probe_mcp_stdio(
        phases=("repair",),
        runner=runner,
        env={},
    )

    assert result["status"] == "failed"
    assert result["phases"] == [
        {
            "phase": "repair",
            "status": "failed",
            "returncode": 0,
            "tool_count": 1,
            "tool_names": ["unexpected"],
            "expected_tool_names": [],
            "exact_surface": False,
        }
    ]


def test_stdio_probe_rejects_unknown_phase() -> None:
    with pytest.raises(ValueError, match="unsupported MCP probe phase"):
        mcp_stdio_probe.probe_mcp_stdio(phases=("unknown",), runner=lambda *_a, **_k: None)
