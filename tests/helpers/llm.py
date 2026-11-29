"""Permissive typed output for tests of transport-independent execution."""
from functools import partial
from time import monotonic, time
from types import SimpleNamespace

from pydantic import BaseModel, ConfigDict


class ObjectOutput(BaseModel):
    model_config = ConfigDict(extra="allow")


def workflow_executor(root):
    from migagent import FileRunStore, Runner

    from aichiver.authoring.execution_policy import default_execution_policy

    return SimpleNamespace(runner=Runner(lambda: default_execution_policy().configuration, run_store=FileRunStore(root)))


def fake_retry_clock(monkeypatch, on_wait=None, *, executor=None):
    """Advance migagent's retry and upstream cooldown clocks without sleeping."""
    from migagent import CapacityPool, Runner

    from aichiver.authoring import execution

    start = monotonic()
    now, waits, epoch = [start], [], time()

    def fake_time():
        return epoch + (now[0] - start)

    def wait(cancel_event, seconds):
        waits.append(seconds)
        if on_wait is not None:
            on_wait(cancel_event, seconds)
        now[0] += seconds

    zero_rng = SimpleNamespace(uniform=lambda _a, _b: 0.0)
    monkeypatch.setattr(execution, "Runner", partial(Runner, sleep=wait, clock=fake_time, rng=zero_rng))
    monkeypatch.setattr(execution, "CapacityPool", partial(CapacityPool, clock=fake_time, rng=zero_rng))
    if executor is not None:
        monkeypatch.setattr(executor.runner, "wait_retry", wait)
        monkeypatch.setattr(executor.runner, "clock", fake_time)
        monkeypatch.setattr(executor.runner, "rng", zero_rng)
        monkeypatch.setattr(executor.capacity, "_clock", fake_time)
        monkeypatch.setattr(executor.capacity, "_rng", zero_rng)
    return now, waits
