from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
import sys
import time
from typing import Protocol

from sqlalchemy import text as sa_text
from sqlalchemy.orm import Session

from webarchiver.cli.output import _close_session
from webarchiver.route_packages.execution_context import bind_execution_scope
from webarchiver.route_packages.routing import GlobalExecutionScope
from webarchiver.settings import get_settings

SessionFactory = Callable[[], Session]


class _ExecutionBoundary(Protocol):
    def execution_scope(self) -> AbstractContextManager[GlobalExecutionScope]: ...


class _PlanRunner(Protocol):
    def run_next_due(
        self,
        db: Session,
        *,
        exclude_ids: set[int] | frozenset[int] = frozenset(),
        global_scope: GlobalExecutionScope,
    ) -> object | None: ...

    def run_plan_id(
        self,
        db: Session,
        plan_id: int,
        *,
        global_scope: GlobalExecutionScope,
    ) -> object: ...


class _FrontierRunner(Protocol):
    def flush(
        self,
        db: Session,
        *,
        global_scope: GlobalExecutionScope,
    ) -> object: ...


class _ArchiveService(Protocol):
    frontier_runner: _FrontierRunner

    def bootstrap(self, db: Session) -> dict[str, object]: ...

    def capture_url(
        self,
        db: Session,
        url: str,
        *,
        proxy_url: str | None = None,
        execution_scope: GlobalExecutionScope,
    ) -> dict[str, object]: ...

    def render_capture(
        self,
        db: Session,
        *,
        capture_kind: str,
        capture_id: int,
    ) -> str: ...

    def run_next_frontier(
        self,
        db: Session,
        *,
        global_scope: GlobalExecutionScope,
    ) -> dict[str, object] | None: ...


class _ProjectCommandRuntime(Protocol):
    execution: _ExecutionBoundary
    archive_service: _ArchiveService


class WorkflowCommandRuntime(_ProjectCommandRuntime, Protocol):
    """The single production composition consumed by routed CLI workflows."""

    plan_runner: _PlanRunner


class WorkflowExecutionUnavailable(RuntimeError):
    """The global project-DB boundary did not authorize this operation."""


@dataclass(frozen=True, slots=True)
class _ProjectDbFrame:
    db: Session
    global_scope: GlobalExecutionScope


def _assert_scope_active(scope: GlobalExecutionScope) -> None:
    try:
        scope.assert_active()
    except BaseException as failure:
        scope.quarantine(failure)
        raise


@contextmanager
def _project_db(
    runtime: _ProjectCommandRuntime,
    session_factory: SessionFactory,
) -> Iterator[_ProjectDbFrame]:
    """Open one project Session only after acquiring the global shared gate."""

    with runtime.execution.execution_scope() as scope:
        with _project_db_for_active_scope(scope, session_factory) as frame:
            yield frame


@contextmanager
def _project_db_for_active_scope(
    scope: GlobalExecutionScope,
    session_factory: SessionFactory,
) -> Iterator[_ProjectDbFrame]:
    """Open a Session beneath one already-acquired shared or maintenance scope."""

    if not scope.can_execute:
        decision_value = getattr(scope, "decision", None)
        reason_value = getattr(scope, "reason", None)
        decision = getattr(decision_value, "value", decision_value)
        reason = getattr(reason_value, "value", reason_value)
        raise WorkflowExecutionUnavailable(
            f"project database execution unavailable: {decision or 'unknown'}"
            f" ({reason or 'unknown'})"
        )
    _assert_scope_active(scope)
    with bind_execution_scope(scope):
        db = session_factory()
        try:
            yield _ProjectDbFrame(db=db, global_scope=scope)
            _assert_scope_active(scope)
        finally:
            _close_session(db)


def _commit(frame: _ProjectDbFrame) -> None:
    """Revalidate the global lease immediately before a CLI-owned commit."""

    _assert_scope_active(frame.global_scope)
    frame.db.commit()


def run_bootstrap(
    *,
    runtime: _ProjectCommandRuntime,
    session_factory: SessionFactory,
    execution_scope: GlobalExecutionScope | None = None,
) -> None:
    boundary = (
        _project_db(runtime, session_factory)
        if execution_scope is None
        else _project_db_for_active_scope(execution_scope, session_factory)
    )
    with boundary as frame:
        result = runtime.archive_service.bootstrap(frame.db)
    print(json.dumps(result, indent=2, sort_keys=True))


def run_archive_url(
    args: object,
    *,
    runtime: _ProjectCommandRuntime,
    session_factory: SessionFactory,
) -> None:
    with _project_db(runtime, session_factory) as frame:
        result = runtime.archive_service.capture_url(
            frame.db,
            getattr(args, "url"),
            proxy_url=getattr(args, "proxy_url"),
            execution_scope=frame.global_scope,
        )
    print(json.dumps(result, indent=2, sort_keys=True, default=str))
    if getattr(args, "save_render") and result.get("capture_id") is not None:
        kind = str(result.get("capture_kind", "get"))
        capture_id = int(result["capture_id"])
        with _project_db(runtime, session_factory) as frame:
            rendered = runtime.archive_service.render_capture(
                frame.db,
                capture_kind=kind,
                capture_id=capture_id,
            )
        output_path = Path(getattr(args, "save_render"))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(rendered)
        print(
            f"# render_view[{kind}/{capture_id}] -> {output_path} ({len(rendered)} bytes)"
        )


def run_replay_capture(
    args: object,
    *,
    runtime: _ProjectCommandRuntime,
    session_factory: SessionFactory,
) -> None:
    with _project_db(runtime, session_factory) as frame:
        rendered = runtime.archive_service.render_capture(
            frame.db,
            capture_kind=getattr(args, "kind"),
            capture_id=getattr(args, "capture_id"),
        )
    if getattr(args, "output"):
        output_path = Path(getattr(args, "output"))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(rendered)
        print(
            f"# render_view[{getattr(args, 'kind')}/{getattr(args, 'capture_id')}] -> {output_path} ({len(rendered)} bytes)"
        )
    else:
        sys.stdout.write(rendered)


_RESET_URLS_SQL = (
    "UPDATE get_url_states SET score=0, topic_score=0, uncertainty=100, "
    "suppression_reason=NULL, last_attempted_at=NULL, "
    "last_success_at=NULL, last_capture_id=NULL, last_http_status=NULL, "
    "last_error_kind=NULL, consecutive_failures=0"
)


def run_seed_topic(
    args: object,
    *,
    runtime: _ProjectCommandRuntime,
    session_factory: SessionFactory,
) -> None:
    from webarchiver.scoring.topic_profile import load_topic_profile

    profile = load_topic_profile(get_settings())
    if getattr(args, "reset"):
        with _project_db(runtime, session_factory) as frame:
            frame.db.execute(sa_text(_RESET_URLS_SQL))
            _commit(frame)
        print(f"# reset get_url_states before seeding topic={profile.canonical_name!r}")
    seeded: list[dict[str, object]] = []
    for seed in profile.seed_urls:
        with _project_db(runtime, session_factory) as frame:
            result = runtime.archive_service.capture_url(
                frame.db,
                seed.url,
                execution_scope=frame.global_scope,
            )
        seeded.append({**seed.metadata(), "result": result})
    print(
        json.dumps(
            {
                "topic": profile.canonical_name,
                "seed_count": len(seeded),
                "seeds": seeded,
            },
            indent=2,
            sort_keys=True,
            default=str,
        )
    )


def run_frontier_loop(
    args: object,
    *,
    runtime: WorkflowCommandRuntime,
    session_factory: SessionFactory,
) -> None:
    from webarchiver.ai.online_model import save_model

    workers_arg = getattr(args, "workers", None)
    workers = get_settings().crawl_workers if workers_arg is None else int(workers_arg)
    if workers > 0:
        _run_frontier_pool(
            args,
            runtime=runtime,
            session_factory=session_factory,
            workers=workers,
        )
        return

    summary = _frontier_loop(
        runtime,
        session_factory=session_factory,
        max_iterations=getattr(args, "max_iterations"),
        idle_sleep_seconds=getattr(args, "idle_sleep_seconds"),
        progress_every=getattr(args, "progress_every"),
    )
    _flush_frontier(runtime, session_factory=session_factory)
    save_model()
    print(json.dumps(summary, indent=2, sort_keys=True))


def _frontier_loop(
    runtime: WorkflowCommandRuntime,
    *,
    session_factory: SessionFactory,
    max_iterations: int | None,
    idle_sleep_seconds: float,
    progress_every: int,
    label: str = "iter",
    max_seconds: float | None = None,
) -> dict[str, object]:
    """Single-threaded run_next loop shared by frontier-loop and run-topic.

    Frontier and plan checks alternate so a busy sweep cannot starve due
    active-crawl plans. The standalone ``frontier-loop`` passes no wall-clock
    bound and is resident by default. ``run-topic`` keeps its explicit bounded
    phase by passing ``max_seconds``.
    """

    started = time.monotonic()
    iter_count = 0
    status_counts: dict[str, int] = {}
    plan_status_counts: dict[str, int] = {}
    dispatched_plan_ids: set[int] = set()
    plan_turn = False
    idle_streak = 0
    last_log = started
    while True:
        elapsed = time.monotonic() - started
        if max_seconds is not None and elapsed >= max_seconds:
            stop_reason = "max_seconds"
            break
        if max_iterations is not None and iter_count >= max_iterations:
            stop_reason = "max_iterations"
            break
        if plan_turn:
            plan_turn = False
            outcome = _run_one_due_plan(
                runtime,
                plan_status_counts,
                session_factory=session_factory,
                exclude_ids=dispatched_plan_ids,
            )
            if outcome is not None:
                dispatched_plan_ids.add(int(outcome.plan_id))
                iter_count += 1
                idle_streak = 0
                continue
            if dispatched_plan_ids:
                # One ascending-id round is complete. Clear the exclusions so
                # continued/periodic plans can participate in the next round
                # during a resident single-threaded run.
                dispatched_plan_ids.clear()
        try:
            with _project_db(runtime, session_factory) as frame:
                try:
                    result = runtime.archive_service.run_next_frontier(
                        frame.db,
                        global_scope=frame.global_scope,
                    )
                except BaseException:
                    frame.db.rollback()
                    raise
        except WorkflowExecutionUnavailable:
            raise
        except Exception as exc:
            status_counts["exception"] = status_counts.get("exception", 0) + 1
            print(
                f"# {label} {iter_count}: {type(exc).__name__}: {str(exc)[:200]}",
                flush=True,
            )
            plan_turn = True
            time.sleep(idle_sleep_seconds)
            continue
        plan_turn = True
        if result is None:
            idle_streak += 1
            status_counts["no_candidates"] = status_counts.get("no_candidates", 0) + 1
            bounded_run = max_iterations is not None or max_seconds is not None
            if idle_streak >= 3 and bounded_run:
                stop_reason = "queue_exhausted"
                break
            time.sleep(idle_sleep_seconds)
            continue
        iter_count += 1
        idle_streak = 0
        outcome = str(result.get("status") or result.get("outcome") or "ran")
        status_counts[outcome] = status_counts.get(outcome, 0) + 1
        if iter_count % progress_every == 0 or (time.monotonic() - last_log) > 15:
            last_log = time.monotonic()
            print(
                f"# {label} {iter_count} elapsed={int(elapsed)}s status_counts={dict(sorted(status_counts.items()))}",
                flush=True,
            )
    summary = {
        "stop_reason": stop_reason,
        "iterations": iter_count,
        "elapsed_seconds": round(time.monotonic() - started, 1),
        "status_counts": status_counts,
    }
    if plan_status_counts:
        summary["plan_status_counts"] = plan_status_counts
    return summary


def _run_one_due_plan(
    runtime: WorkflowCommandRuntime,
    plan_status_counts: dict[str, int],
    *,
    session_factory: SessionFactory,
    exclude_ids: set[int] | frozenset[int] = frozenset(),
) -> object | None:
    with _project_db(runtime, session_factory) as frame:
        outcome = runtime.plan_runner.run_next_due(
            frame.db,
            exclude_ids=exclude_ids,
            global_scope=frame.global_scope,
        )
    if outcome is None:
        return None
    plan_status_counts[outcome.status] = plan_status_counts.get(outcome.status, 0) + 1
    return outcome


def _flush_frontier(
    runtime: _ProjectCommandRuntime,
    *,
    session_factory: SessionFactory,
) -> None:
    """Persist buffered sweep outcomes before the loop returns."""
    with _project_db(runtime, session_factory) as frame:
        runtime.archive_service.frontier_runner.flush(
            frame.db,
            global_scope=frame.global_scope,
        )


def _run_frontier_pool(
    args: object,
    *,
    runtime: WorkflowCommandRuntime,
    session_factory: SessionFactory,
    workers: int,
) -> None:
    from webarchiver.ai.online_model import save_model
    from webarchiver.application.crawl_pool import CrawlPool

    settings = get_settings()
    pool = CrawlPool(
        runtime.archive_service.frontier_runner,
        workers=workers,
        session_factory=session_factory,
        # Routed-package admission is authoritative; CrawlPool rotates a
        # worker-side RateLimitDeferred item to the process-local FIFO tail.
        plan_runner=runtime.plan_runner,
        plan_workers=settings.plan_workers,
    )
    evidence = pool.crawl(
        max_iterations=getattr(args, "max_iterations"),
    )
    save_model()
    print(json.dumps(evidence, indent=2, sort_keys=True))


def run_plan_run(
    args: object,
    *,
    runtime: WorkflowCommandRuntime,
    session_factory: SessionFactory,
) -> None:
    """Manual tick / diagnostic entrypoint for active crawl plans."""
    from dataclasses import asdict

    plan_id = getattr(args, "plan_id", None)
    outcomes = []
    with _project_db(runtime, session_factory) as frame:
        if plan_id is not None:
            outcomes.append(
                runtime.plan_runner.run_plan_id(
                    frame.db,
                    int(plan_id),
                    global_scope=frame.global_scope,
                )
            )
        else:
            excluded: set[int] = set()
            for _ in range(max(1, int(getattr(args, "max_plans", 1)))):
                outcome = runtime.plan_runner.run_next_due(
                    frame.db,
                    exclude_ids=excluded,
                    global_scope=frame.global_scope,
                )
                if outcome is None:
                    break
                outcomes.append(outcome)
                excluded.add(int(outcome.plan_id))
    print(
        json.dumps(
            {
                "profile": "plan-run-v1",
                "ran": len(outcomes),
                "outcomes": [asdict(o) for o in outcomes],
            },
            indent=2,
            sort_keys=True,
            default=str,
        )
    )


def run_topic_summary(
    *,
    runtime: _ProjectCommandRuntime,
    session_factory: SessionFactory,
) -> None:
    from webarchiver.scoring.topic_profile import load_topic_profile

    profile = load_topic_profile(get_settings())
    with _project_db(runtime, session_factory) as frame:
        db = frame.db
        urls_count = db.execute(sa_text("SELECT count(*) FROM get_urls")).scalar() or 0
        captures_count = (
            db.execute(sa_text("SELECT count(*) FROM get_captures")).scalar() or 0
        )
        attempt_rows = db.execute(
            sa_text(
                "SELECT CASE "
                "WHEN suppression_reason IS NOT NULL THEN 'suppressed' "
                "WHEN last_error_kind IS NOT NULL THEN 'failed' "
                "WHEN last_success_at IS NOT NULL THEN 'fetched' "
                "ELSE 'pending' END AS bucket, count(*) "
                "FROM get_url_states GROUP BY bucket ORDER BY count(*) DESC"
            )
        ).all()
        score_rows = db.execute(
            sa_text(
                "SELECT (topic_score / 10) * 10 AS bucket, count(*) "
                "FROM get_url_states GROUP BY bucket ORDER BY bucket DESC"
            )
        ).all()
        domain_rows = db.execute(
            sa_text(
                "SELECT ad.apex_hostname, count(*) "
                "FROM get_urls u "
                "JOIN full_domains fd ON fd.id = u.full_domain_id "
                "JOIN apex_domains ad ON ad.id = fd.apex_domain_id "
                "GROUP BY ad.apex_hostname ORDER BY count(*) DESC LIMIT 10"
            )
        ).all()
    print(
        json.dumps(
            {
                "topic": profile.canonical_name,
                "seed_urls": [seed.metadata() for seed in profile.seed_urls],
                "totals": {
                    "urls": int(urls_count),
                    "get_captures": int(captures_count),
                },
                "url_attempt_buckets": {
                    str(row[0]): int(row[1]) for row in attempt_rows
                },
                "topic_score_buckets": [
                    {"bucket_low": int(row[0]), "count": int(row[1])}
                    for row in score_rows
                ],
                "top_apex_domains": [
                    {"apex": str(row[0]), "count": int(row[1])} for row in domain_rows
                ],
            },
            indent=2,
            sort_keys=True,
            default=str,
        )
    )


def run_mine_topic_terms_content(
    args: object,
    *,
    runtime: _ProjectCommandRuntime,
    session_factory: SessionFactory,
) -> None:
    from webarchiver.application.topic_term_mining import mine_topic_terms_from_content
    from webarchiver.scoring.term_mining import TermMiningParameters

    params = TermMiningParameters(top_k=int(getattr(args, "top_k", 100) or 100))
    with _project_db(runtime, session_factory) as frame:
        evidence = mine_topic_terms_from_content(
            frame.db,
            parameters=params,
            per_corpus_limit=int(getattr(args, "per_corpus_limit", 2000) or 2000),
        )
    print(json.dumps(evidence, indent=2, sort_keys=True, default=str))


def run_topic(
    args: object,
    *,
    runtime: WorkflowCommandRuntime,
    session_factory: SessionFactory,
) -> None:
    from webarchiver.ai.online_model import save_model
    from webarchiver.scoring.topic_profile import load_topic_profile

    topic = load_topic_profile(get_settings())
    run_started = time.monotonic()
    phases: dict[str, object] = {}

    if not getattr(args, "no_seed"):
        if getattr(args, "reset"):
            with _project_db(runtime, session_factory) as frame:
                frame.db.execute(sa_text(_RESET_URLS_SQL))
                _commit(frame)
        seeded: list[dict[str, object]] = []
        for seed in topic.seed_urls:
            with _project_db(runtime, session_factory) as frame:
                result = runtime.archive_service.capture_url(
                    frame.db,
                    seed.url,
                    execution_scope=frame.global_scope,
                )
            seeded.append(
                {
                    **seed.metadata(),
                    "capture_id": result.get("capture_id"),
                    "discovered": (result.get("result") or {}).get("discovered_count"),
                }
            )
        phases["seed"] = {
            "reset": getattr(args, "reset"),
            "count": len(seeded),
            "seeds": seeded,
        }

    phases["frontier_loop"] = _frontier_loop(
        runtime,
        session_factory=session_factory,
        max_seconds=getattr(args, "max_seconds"),
        max_iterations=getattr(args, "max_iterations"),
        idle_sleep_seconds=1.0,
        progress_every=10,
        label="run-topic loop iter",
    )
    _flush_frontier(runtime, session_factory=session_factory)
    save_model()

    with _project_db(runtime, session_factory) as frame:
        totals = frame.db.execute(
            sa_text(
                "SELECT (SELECT count(*) FROM get_urls) urls, "
                "(SELECT count(*) FROM get_url_states "
                "WHERE last_success_at IS NOT NULL) fetched_urls, "
                "(SELECT count(*) FROM get_captures) captures"
            )
        ).one()
    print(
        json.dumps(
            {
                "topic": topic.canonical_name,
                "elapsed_total_seconds": round(time.monotonic() - run_started, 1),
                "phases": phases,
                "totals": {
                    "urls": int(totals[0]),
                    "fetched_urls": int(totals[1]),
                    "get_captures": int(totals[2]),
                },
            },
            indent=2,
            sort_keys=True,
            default=str,
        )
    )
