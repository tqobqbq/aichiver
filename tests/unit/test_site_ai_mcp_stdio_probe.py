import json
import os
from pathlib import Path
from types import SimpleNamespace

from webarchiver.site_ai import mcp_stdio_probe


def test_stdio_probe_matches_autonomous_build_without_exposing_environment() -> None:
    calls: list[dict[str, object]] = []

    def runner(argv, **kwargs):
        names = mcp_stdio_probe._expected_tool_names()
        calls.append(
            {
                "argv": argv,
                "input": kwargs["input"],
                "cwd": kwargs["cwd"],
                "pythonpath": kwargs["env"]["PYTHONPATH"],
            }
        )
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
    assert result["surface"]["exact_surface"] is True
    assert "PRIVATE_VALUE" not in json.dumps(result)
    assert len(calls) == 1
    call = calls[0]
    assert call["argv"][-1] == "webarchiver.site_ai.mcp_server"
    assert '"method":"tools/list"' in call["input"]
    assert Path(str(call["cwd"])).is_absolute()
    assert all(
        Path(item).is_absolute()
        for item in str(call["pythonpath"]).split(os.pathsep)
    )


def test_stdio_probe_fails_closed_on_build_surface_mismatch() -> None:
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

    result = mcp_stdio_probe.probe_mcp_stdio(runner=runner, env={})

    assert result["status"] == "failed"
    assert result["surface"] == {
        "status": "failed",
        "returncode": 0,
        "tool_count": 1,
        "tool_names": ["unexpected"],
        "expected_tool_names": list(mcp_stdio_probe._expected_tool_names()),
        "exact_surface": False,
    }


def test_stdio_probe_fails_closed_when_tools_list_is_missing() -> None:
    result = mcp_stdio_probe.probe_mcp_stdio(
        runner=lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0,
            stdout='{"jsonrpc":"2.0","id":1,"result":{}}\n',
            stderr="",
        ),
        env={},
    )

    assert result["status"] == "failed"
    assert result["surface"] == {"status": "failed", "error": "ValueError"}
