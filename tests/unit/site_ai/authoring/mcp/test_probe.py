import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from aichiver.site_ai.authoring.mcp import probe as mcp_stdio_probe
from aichiver.site_ai.authoring.generation.reference import (
    build_agent_reference_tree,
    validate_agent_reference_tree,
)
from aichiver.site_ai.authoring.mcp.runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from aichiver.site_ai.authoring.mcp.protocol import PROTOCOL_VERSION, SERVER_INFO


def _stdio_responses(names: tuple[str, ...]) -> str:
    return "\n".join(
        (
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {"tools": {}},
                        "serverInfo": dict(SERVER_INFO),
                    },
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "result": {"tools": [{"name": name} for name in names]},
                }
            ),
            "",
        )
    )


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
                "dont_write_bytecode": kwargs["env"]["PYTHONDONTWRITEBYTECODE"],
                "pycache_prefix": kwargs["env"].get("PYTHONPYCACHEPREFIX"),
            }
        )
        return SimpleNamespace(
            returncode=0,
            stdout=_stdio_responses(names),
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
    assert call["argv"] == [
        sys.executable,
        "-B",
        "-m",
        "aichiver.site_ai.authoring.mcp.server",
    ]
    assert '"method":"tools/list"' in call["input"]
    assert Path(str(call["cwd"])).is_absolute()
    assert call["dont_write_bytecode"] == "1"
    assert call["pycache_prefix"] is None
    assert all(
        Path(item).is_absolute()
        for item in str(call["pythonpath"]).split(os.pathsep)
    )


def test_stdio_probe_fails_closed_on_build_surface_mismatch() -> None:
    def runner(_argv, **_kwargs):
        return SimpleNamespace(
            returncode=0,
            stdout=_stdio_responses(("unexpected",)),
            stderr="",
        )

    result = mcp_stdio_probe.probe_mcp_stdio(runner=runner, env={})

    assert result["status"] == "failed"
    assert result["surface"] == {
        "status": "failed",
        "returncode": 0,
        "initialized": True,
        "tool_count": 1,
        "tool_names": ["unexpected"],
        "expected_tool_names": list(mcp_stdio_probe._expected_tool_names()),
        "exact_surface": False,
    }


def test_stdio_probe_fails_closed_when_tools_list_is_missing() -> None:
    initialize_only = _stdio_responses(()).splitlines()[0] + "\n"
    result = mcp_stdio_probe.probe_mcp_stdio(
        runner=lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0,
            stdout=initialize_only,
            stderr="",
        ),
        env={},
    )

    assert result["status"] == "failed"
    assert result["surface"] == {"status": "failed", "error": "ValueError"}


def test_stdio_probe_fails_closed_when_initialize_does_not_match() -> None:
    lines = _stdio_responses(mcp_stdio_probe._expected_tool_names()).splitlines()
    initialize = json.loads(lines[0])
    initialize["result"]["protocolVersion"] = "unexpected"
    stdout = "\n".join((json.dumps(initialize), lines[1], ""))

    result = mcp_stdio_probe.probe_mcp_stdio(
        runner=lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0,
            stdout=stdout,
            stderr="",
        ),
        env={},
    )

    assert result["status"] == "failed"
    assert result["surface"] == {"status": "failed", "error": "ValueError"}


def test_pinned_stdio_probe_validates_digest_before_and_after_child(
    monkeypatch,
    tmp_path: Path,
) -> None:
    snapshot = tmp_path / "snapshot"
    (snapshot / "src/aichiver").mkdir(parents=True)
    digest = "a" * 64
    validations: list[tuple[Path, str]] = []
    calls: list[dict[str, object]] = []

    def validate(root, *, runtime_source_sha256):
        resolved = Path(root).resolve(strict=True)
        validations.append((resolved, runtime_source_sha256))
        return resolved

    monkeypatch.setattr(
        mcp_stdio_probe,
        "validated_site_ai_mcp_runtime_root",
        validate,
    )

    def runner(argv, **kwargs):
        calls.append({"argv": argv, "env": dict(kwargs["env"])})
        return SimpleNamespace(
            returncode=0,
            stdout=_stdio_responses(mcp_stdio_probe._expected_tool_names()),
            stderr="",
        )

    result = mcp_stdio_probe.probe_mcp_stdio(
        runner=runner,
        env={"PYTHONPYCACHEPREFIX": "/private/cache"},
        runtime_source_root=snapshot,
        runtime_source_sha256=digest,
    )

    assert result["status"] == "ok"
    assert result["runtime_source"] == {"pinned": True, "sha256": digest}
    assert validations == [(snapshot.resolve(), digest), (snapshot.resolve(), digest)]
    assert len(calls) == 1
    call = calls[0]
    assert call["argv"] == [
        sys.executable,
        "-B",
        "-m",
        "aichiver.site_ai.authoring.mcp.server",
    ]
    child_env = call["env"]
    assert child_env["PYTHONPATH"] == str(snapshot / "src")
    assert child_env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert "PYTHONPYCACHEPREFIX" not in child_env


def test_pinned_stdio_probe_restarts_two_fresh_real_processes_without_bytecode(
    tmp_path: Path,
) -> None:
    source_root = Path(__file__).resolve().parents[5]
    snapshot = tmp_path / "runtime-snapshot"
    manifest = build_agent_reference_tree(source_root, snapshot)
    digest = str(manifest["sha256"])
    child_calls: list[dict[str, object]] = []

    def real_runner(argv, **kwargs):
        child_env = kwargs["env"]
        child_calls.append(
            {
                "argv": list(argv),
                "socket": child_env[BROKER_SOCKET_ENV],
                "token_sha256": hashlib.sha256(
                    child_env[BROKER_TOKEN_ENV].encode("utf-8")
                ).hexdigest(),
                "pythonpath": child_env["PYTHONPATH"],
            }
        )
        return subprocess.run(argv, **kwargs)

    results = [
        mcp_stdio_probe.probe_mcp_stdio(
            runner=real_runner,
            env={},
            runtime_source_root=snapshot,
            runtime_source_sha256=digest,
        )
        for _attempt in range(2)
    ]

    assert all(result["status"] == "ok" for result in results)
    assert all(result["surface"]["initialized"] is True for result in results)
    assert all(result["surface"]["exact_surface"] is True for result in results)
    assert len(child_calls) == 2
    assert child_calls[0]["socket"] != child_calls[1]["socket"]
    assert child_calls[0]["token_sha256"] != child_calls[1]["token_sha256"]
    assert all(
        call["argv"]
        == [sys.executable, "-B", "-m", "aichiver.site_ai.authoring.mcp.server"]
        for call in child_calls
    )
    assert all(
        call["pythonpath"] == str(snapshot / "src") for call in child_calls
    )
    assert not any(path.name == "__pycache__" for path in snapshot.rglob("*"))
    assert not any(path.suffix == ".pyc" for path in snapshot.rglob("*"))
    validated = validate_agent_reference_tree(snapshot, expected_sha256=digest)
    assert validated["sha256"] == digest
