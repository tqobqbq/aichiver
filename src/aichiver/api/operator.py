"""Bounded product operations on the serving application's resident resources."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
import time
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import delete, text, update

from aichiver.api.origin import same_origin
from aichiver.db.models import GetUrlState, SweepState
from aichiver.learning.topic.profile import TopicProfile, load_topic_profile
from aichiver.config import get_settings
from aichiver.packages.contracts import PackageRuntimeError
from aichiver.authoring.state import (
    STATE_DRAINING,
    STATE_GENERATING,
    STATE_QUEUED,
    STATE_VALIDATING,
)
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.url_identity import canonical_wire_url

if TYPE_CHECKING:
    from aichiver.app import AppResources


async def _operator_request(request: Request) -> None:
    if not same_origin(request.headers.get("origin", ""), get_settings().app_origin):
        raise HTTPException(status_code=403, detail="operator request origin mismatch")
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip()
    if content_type.casefold() != "application/json":
        raise HTTPException(status_code=415, detail="operator request requires JSON")


router = APIRouter(
    prefix="/api/operator",
    tags=["operator"],
    dependencies=[Depends(_operator_request)],
)


class _BoundedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    max_seconds: float = Field(default=600.0, gt=0, allow_inf_nan=False)


class SeedTopicRequest(_BoundedRequest):
    reset: bool = False


class PeriodicRunRequest(_BoundedRequest):
    max_seconds: float = Field(default=300.0, gt=0, allow_inf_nan=False)
    max_tasks: int = Field(default=1, gt=0)


class RunTopicRequest(SeedTopicRequest):
    seed: bool = True
    max_iterations: int = Field(default=100, gt=0)

    @model_validator(mode="after")
    def reset_requires_seeding(self) -> RunTopicRequest:
        if self.reset and not self.seed:
            raise ValueError("reset requires seeding")
        return self


@router.post("/scripts/{run_id}/cancel")
async def cancel_script(run_id: str, request: Request) -> dict[str, object]:
    """Stop a script independently of the coordinator's operation lock."""
    resources = getattr(request.app.state, "resources", None)
    if resources is None:
        raise HTTPException(status_code=503, detail="application is not running")
    stopped = await asyncio.to_thread(resources.package_runtime.cancel, run_id)
    return {"run_id": run_id, "stopped": stopped}


@contextmanager
def _controlled(
    request: Request, max_seconds: float
) -> Iterator[tuple[AppResources, float]]:
    resources = getattr(request.app.state, "resources", None)
    if resources is None or not resources.coordinator.accepting:
        raise HTTPException(status_code=503, detail="application is not accepting operations")
    deadline = time.monotonic() + max_seconds
    lock = resources.coordinator.control_lock
    if not lock.acquire(timeout=max_seconds):
        raise HTTPException(status_code=409, detail="operator deadline expired waiting for coordinator")
    try:
        if not resources.coordinator.accepting:
            raise HTTPException(status_code=503, detail="application is stopping")
        _remaining(deadline)
        resources.coordinator.pool.wait_idle(deadline_monotonic=deadline)
        if not resources.coordinator.accepting:
            raise HTTPException(status_code=503, detail="application is stopping")
        _remaining(deadline)
        yield resources, deadline
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail="operator operation deadline expired") from exc
    except PackageRuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    finally:
        lock.release()


@router.post("/topic/seed")
def seed_topic(payload: SeedTopicRequest, request: Request) -> dict[str, object]:
    with _controlled(request, payload.max_seconds) as (resources, deadline):
        profile = load_topic_profile(get_settings())
        return _seed(resources, profile, reset=payload.reset, deadline=deadline)


@router.post("/periodic/run")
def run_periodic(payload: PeriodicRunRequest, request: Request) -> dict[str, object]:
    with _controlled(request, payload.max_seconds) as (resources, deadline):
        outcomes = []
        excluded: set[int] = set()
        stop_reason = "max_tasks"
        for _ in range(payload.max_tasks):
            if time.monotonic() >= deadline:
                stop_reason = "max_seconds"
                break
            with resources.session_factory() as db:
                outcome = resources.periodic_runner.run_next_due(
                    db, exclude_ids=excluded, deadline_monotonic=deadline
                )
            if outcome is None:
                stop_reason = "queue_exhausted"
                break
            outcomes.append(asdict(outcome))
            excluded.add(outcome.plan_id)
        return {"ran": len(outcomes), "stop_reason": stop_reason, "outcomes": outcomes}


@router.post("/topic/run")
def run_topic(payload: RunTopicRequest, request: Request) -> dict[str, object]:
    started = time.monotonic()
    with _controlled(request, payload.max_seconds) as (resources, deadline):
        profile = load_topic_profile(get_settings())
        phases: dict[str, object] = {}
        jobs: set[int] = set()
        if payload.seed:
            phases["seed"] = _seed(
                resources, profile, reset=payload.reset, deadline=deadline
            )
            jobs.update(int(item["result"]["automatic_authoring_job_id"])
                        for item in phases["seed"]["seeds"]
                        if item["result"].get("automatic_authoring_job_id") is not None)
        phases["crawl"] = _crawl(
            resources, deadline=deadline, max_iterations=payload.max_iterations,
            automatic_jobs=jobs,
        )
        phases["authoring"] = _authoring(resources, jobs, deadline=deadline)
        with resources.session_factory() as db:
            totals = db.execute(text(
                "SELECT (SELECT count(*) FROM get_urls), "
                "(SELECT count(*) FROM get_url_states "
                "WHERE last_processing_success_at IS NOT NULL), "
                "(SELECT count(*) FROM get_captures)"
            )).one()
        return {
            "topic": profile.canonical_name,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "phases": phases,
            "totals": {
                "urls": int(totals[0]), "processed_urls": int(totals[1]),
                "get_captures": int(totals[2]),
            },
        }


def _seed(
    resources: AppResources, profile: TopicProfile, *, reset: bool, deadline: float
) -> dict[str, object]:
    _remaining(deadline)
    if reset:
        _reset_topic(resources)
    results = []
    for seed in profile.seed_urls:
        if time.monotonic() >= deadline:
            break
        url = canonical_wire_url(seed.url)
        with resources.session_factory() as db:
            identity = resources.capture_requests.submit(db, url=url, max_seconds=_remaining(deadline))
            result = resources.capture_requests.execute(db, identity, deadline_monotonic=deadline)
        results.append({
            **seed.metadata(),
            "result": jsonable_encoder(result),
        })
    return {
        "topic": profile.canonical_name, "reset": reset,
        "seed_count": len(results), "seeds": results,
        "stop_reason": "completed" if len(results) == len(profile.seed_urls) else "max_seconds",
    }


def _crawl(
    resources: AppResources, *, deadline: float, max_iterations: int,
    automatic_jobs: set[int],
) -> dict[str, object]:
    iterations = 0
    status_counts: dict[str, int] = {}
    periodic_counts: dict[str, int] = {}
    outcomes: list[dict[str, object]] = []
    periodic_outcomes: list[dict[str, object]] = []
    periodic_ids: set[int] = set()
    periodic_turn = False
    idle_streak = 0
    stop_reason = "max_iterations"
    try:
        while iterations < max_iterations:
            if time.monotonic() >= deadline:
                stop_reason = "max_seconds"
                break
            if periodic_turn:
                periodic_turn = False
                with resources.session_factory() as db:
                    task = resources.periodic_runner.run_next_due(
                        db, exclude_ids=periodic_ids, deadline_monotonic=deadline
                    )
                if task is not None:
                    periodic_outcomes.append(asdict(task))
                    periodic_ids.add(task.plan_id)
                    periodic_counts[task.status] = periodic_counts.get(task.status, 0) + 1
                    iterations += 1
                    idle_streak = 0
                    continue
            if time.monotonic() >= deadline:
                stop_reason = "max_seconds"
                break
            with resources.session_factory() as db:
                result = resources.frontier_runner.run_next(db, deadline_monotonic=deadline)
            periodic_turn = True
            if result is None:
                idle_streak += 1
                if idle_streak >= 3:
                    stop_reason = "queue_exhausted"
                    break
                time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
                continue
            iterations += 1
            idle_streak = 0
            outcomes.append(result)
            status = str(result.get("status", "ran"))
            status_counts[status] = status_counts.get(status, 0) + 1
            job_id = result.get("automatic_authoring_job_id")
            if job_id is not None:
                automatic_jobs.add(int(job_id))
    finally:
        with resources.session_factory() as db:
            resources.frontier_runner.flush(db)
    return {
        "iterations": iterations, "stop_reason": stop_reason,
        "status_counts": status_counts, "periodic_status_counts": periodic_counts,
        "outcomes": outcomes, "periodic_outcomes": periodic_outcomes,
    }


def _authoring(
    resources: AppResources, job_ids: set[int], *, deadline: float
) -> list[dict[str, object]]:
    results = []
    for job_id in sorted(job_ids):
        while True:
            with resources.session_factory() as db:
                job = AuthoringJobRepository(db).get_job(job_id)
            if job.state not in {STATE_QUEUED, STATE_DRAINING, STATE_GENERATING, STATE_VALIDATING}:
                break
            if time.monotonic() >= deadline:
                break
            if not resources.workflow.run_once(job_id, deadline_monotonic=deadline):
                break
        results.append({"job_id": job_id, "state": job.state.value})
    return results


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("operation deadline expired")
    return remaining


_RESET_URL_STATE_VALUES = {
    "score": 0,
    "topic_score": 0,
    "discovery_score": None,
    "uncertainty": 100,
    "suppression_reason": None,
    "last_processing_attempted_at": None,
    "last_processing_success_at": None,
    "last_processing_error_kind": None,
    "processing_consecutive_failures": 0,
}


def _reset_topic(resources: AppResources) -> None:
    with resources.session_factory() as db:
        db.execute(text("LOCK TABLE get_url_states IN SHARE ROW EXCLUSIVE MODE"))
        db.execute(update(GetUrlState).values(
            score_version=GetUrlState.score_version + 1, **_RESET_URL_STATE_VALUES
        ))
        db.execute(delete(SweepState))
        db.commit()
    resources.frontier_runner.reset()


__all__ = ["router"]
