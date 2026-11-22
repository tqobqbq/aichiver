"""Permissive typed output for tests of transport-independent execution."""
from functools import partial
from time import monotonic, time
from types import SimpleNamespace

from pydantic import BaseModel, ConfigDict


class ObjectOutput(BaseModel):
    model_config = ConfigDict(extra="allow")


def fake_retry_clock(monkeypatch, on_wait=None):
    """Advance the runner's retry deadlines without sleeping or changing system clocks."""
    from migagent import Runner, runner
    from aichiver.authoring import execution

    start = monotonic()
    now, waits, epoch = [start], [], time()

    def wait(cancel_event, seconds):
        waits.append(seconds)
        if on_wait is not None:
            on_wait(cancel_event, seconds)
        now[0] += seconds

    monkeypatch.setattr(runner, "time", SimpleNamespace(time=lambda: epoch + (now[0] - start)))
    monkeypatch.setattr(execution, "monotonic", lambda: now[0])
    monkeypatch.setattr(execution, "Runner", partial(Runner, wait_retry=wait))
    return now, waits
