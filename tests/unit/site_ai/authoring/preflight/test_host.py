from __future__ import annotations

import subprocess

from aichiver.site_ai.authoring.preflight.host import (
    _start_codex_host_process_canary,
    _stop_codex_host_process_canary,
)


def test_codex_host_process_canary_is_live_and_boundedly_reaped() -> None:
    process = _start_codex_host_process_canary()
    try:
        assert process.poll() is None
    finally:
        _stop_codex_host_process_canary(process)

    assert process.returncode is not None
    assert process.wait(timeout=0) == process.returncode


def test_codex_host_process_canary_kills_after_terminate_timeout(monkeypatch) -> None:
    events: list[str] = []

    class Process:
        pid = 7

        def poll(self):
            return None

        def terminate(self):
            events.append("terminate")

        def kill(self):
            events.append("kill")

        def wait(self, *, timeout):
            events.append(f"wait:{timeout}")
            if events.count("wait:2") == 1:
                raise subprocess.TimeoutExpired("decoy", timeout)
            return -9

    _stop_codex_host_process_canary(Process())

    assert events == ["terminate", "wait:2", "kill", "wait:2"]
