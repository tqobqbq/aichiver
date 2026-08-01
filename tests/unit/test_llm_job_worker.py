from __future__ import annotations

import asyncio

from webarchiver.application.llm_job_worker import LlmJobWorker, LlmJobWorkerConfig


class _Session:
    def __init__(self) -> None:
        self.closed = False
        self.rolled_back = False

    def close(self) -> None:
        self.closed = True

    def rollback(self) -> None:
        self.rolled_back = True


class _Jobs:
    def __init__(self) -> None:
        self.calls = 0

    def run(self, _db):
        self.calls += 1
        return {"id": 17} if self.calls == 1 else None


def test_worker_background_loop_consumes_jobs_and_closes_sessions() -> None:
    sessions: list[_Session] = []
    jobs = _Jobs()
    worker = LlmJobWorker(
        session_factory=lambda: sessions.append(_Session()) or sessions[-1],
        jobs=jobs,
        config=LlmJobWorkerConfig(poll_interval_seconds=0.01),
    )

    async def exercise() -> None:
        await worker.start()
        for _ in range(50):
            if worker.status_snapshot()["processed"] == 1:
                break
            await asyncio.sleep(0.002)
        await worker.stop()

    asyncio.run(exercise())

    assert jobs.calls >= 1
    assert sessions and all(session.closed for session in sessions)
    assert worker.status_snapshot()["processed"] == 1
    assert worker.status_snapshot()["last_job_id"] == 17


def test_worker_rolls_back_and_closes_on_unexpected_service_error() -> None:
    session = _Session()

    class FailingJobs:
        def run(self, _db):
            raise RuntimeError("boom")

    worker = LlmJobWorker(session_factory=lambda: session, jobs=FailingJobs())

    try:
        worker.run_once()
    except RuntimeError as exc:
        assert str(exc) == "boom"
    else:  # pragma: no cover
        raise AssertionError("worker error was not propagated")
    assert session.rolled_back is True
    assert session.closed is True
