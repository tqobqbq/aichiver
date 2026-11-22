"""Bounded LLM candidates: priority buckets, oldest-lowest eviction and low-water sweeps."""

from __future__ import annotations

from collections import OrderedDict

from aichiver.authoring.execution_jobs import QueuedJob


class LlmQueue:
    def __init__(self, capacity: int, low_watermark: int):
        if not 0 <= low_watermark < capacity:
            raise ValueError("LLM queue low watermark must be below its positive capacity")
        self.capacity = capacity
        self.low_watermark = low_watermark
        self._buckets: dict[int, OrderedDict[int, QueuedJob]] = {}
        self._priorities: dict[int, int] = {}

    def __len__(self) -> int:
        return len(self._priorities)

    def __contains__(self, identity: int) -> bool:
        return identity in self._priorities

    def discard(self, identity: int) -> None:
        priority = self._priorities.pop(identity, None)
        if priority is not None:
            bucket = self._buckets[priority]
            del bucket[identity]
            if not bucket:
                del self._buckets[priority]

    def offer(self, job: QueuedJob, *, fast: bool = False) -> bool:
        old = self._priorities.get(job.job_id)
        if old is not None:
            if old == job.priority:
                self._buckets[old][job.job_id] = job
                return True
            self.discard(job.job_id)
        # Live arrivals must beat a queued priority even when a slot is free:
        # a lower-priority newcomer must not bypass previously skipped jobs.
        if fast and (not self._buckets or job.priority >= max(self._buckets)):
            return False
        if len(self) >= self.capacity:
            worst = max(self._buckets)
            if job.priority >= worst:
                return False
            victim = next(iter(self._buckets[worst]))
            self.discard(victim)
        self._buckets.setdefault(job.priority, OrderedDict())[job.job_id] = job
        self._priorities[job.job_id] = job.priority
        return True

    def pop(self) -> QueuedJob | None:
        if not self._buckets:
            return None
        bucket = self._buckets[min(self._buckets)]
        job = next(iter(bucket.values()))
        self.discard(job.job_id)
        return job

