from __future__ import annotations

import json
from pathlib import Path
import sys
import time

from sqlalchemy import text as sa_text

from webarchiver.cli.output import _close_session
from webarchiver.db.session import SessionLocal
from webarchiver.settings import get_settings


def run_bootstrap(*, archive_service: object) -> None:
    db = SessionLocal()
    try:
        result = archive_service.bootstrap(db)
    finally:
        db.close()
    print(json.dumps(result, indent=2, sort_keys=True))


def run_provision_site_ai_role() -> None:
    from sqlalchemy.engine import make_url

    from webarchiver.site_ai.agent_db_role import (
        DEFAULT_AGENT_ROLE_NAME,
        create_login_role_statement,
        ensure_site_ai_agent_grants,
    )

    database = make_url(get_settings().database_url).database or "webarchiver"
    result: dict[str, object] = {
        "step_1_admin_create_login_role_sql": create_login_role_statement(
            role_name=DEFAULT_AGENT_ROLE_NAME, password="<choose-a-strong-password>"
        ),
        "note": "Run step 1 once as a privileged role, THEN re-run this command to apply step 2 grants.",
    }
    db = SessionLocal()
    try:
        result["step_2_grants"] = ensure_site_ai_agent_grants(db, database=database)
        db.commit()
    except Exception as exc:
        db.rollback()
        result["step_2_grants"] = {"status": "error", "error_kind": type(exc).__name__, "error": str(exc)[:300]}
    finally:
        db.close()
    print(json.dumps(result, indent=2, sort_keys=True))


def run_archive_url(args: object, *, archive_service: object) -> None:
    db = SessionLocal()
    try:
        result = archive_service.capture_url(db, getattr(args, "url"), proxy_url=getattr(args, "proxy_url"))
        db.commit()
    finally:
        db.close()
    print(json.dumps(result, indent=2, sort_keys=True, default=str))
    if getattr(args, "save_render") and result.get("capture_id") is not None:
        kind = str(result.get("capture_kind", "get"))
        capture_id = int(result["capture_id"])
        render_db = SessionLocal()
        try:
            rendered = archive_service.render_capture(render_db, capture_kind=kind, capture_id=capture_id)
        finally:
            render_db.close()
        output_path = Path(getattr(args, "save_render"))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(rendered)
        print(f"# render_view[{kind}/{capture_id}] -> {output_path} ({len(rendered)} bytes)")


def run_replay_capture(args: object, *, archive_service: object) -> None:
    db = SessionLocal()
    try:
        rendered = archive_service.render_capture(db, capture_kind=getattr(args, "kind"), capture_id=getattr(args, "capture_id"))
    finally:
        db.close()
    if getattr(args, "output"):
        output_path = Path(getattr(args, "output"))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(rendered)
        print(f"# render_view[{getattr(args, 'kind')}/{getattr(args, 'capture_id')}] -> {output_path} ({len(rendered)} bytes)")
    else:
        sys.stdout.write(rendered)


_RESET_URLS_SQL = (
    "UPDATE get_urls SET score=0, topic_score=0, uncertainty=100, "
    "content_signature=NULL, suppression_reason=NULL, last_attempted_at=NULL, "
    "last_success_at=NULL, last_capture_id=NULL, last_http_status=NULL, "
    "last_error_kind=NULL, consecutive_failures=0"
)


def run_seed_topic(args: object, *, archive_service: object) -> None:
    from webarchiver.scoring.topic_profile import load_topic_profile

    profile = load_topic_profile(get_settings())
    if getattr(args, "reset"):
        with SessionLocal() as db:
            db.execute(sa_text(_RESET_URLS_SQL))
            db.commit()
        print(f"# reset get_urls frontier columns before seeding topic={profile.canonical_name!r}")
    seeded: list[dict[str, object]] = []
    for seed in profile.seed_urls:
        with SessionLocal() as db:
            result = archive_service.capture_url(db, seed.url)
            db.commit()
        seeded.append({**seed.metadata(), "result": result})
    print(
        json.dumps(
            {"topic": profile.canonical_name, "seed_count": len(seeded), "seeds": seeded},
            indent=2,
            sort_keys=True,
            default=str,
        )
    )


def run_frontier_loop(args: object, *, archive_service: object) -> None:
    from webarchiver.ai.online_model import save_model
    from webarchiver.application.crawl_plans import PlanRunner

    workers_arg = getattr(args, "workers", None)
    workers = get_settings().crawl_workers if workers_arg is None else int(workers_arg)
    if workers > 0:
        _run_frontier_pool(args, archive_service=archive_service, workers=workers)
        return

    summary = _frontier_loop(
        archive_service,
        max_seconds=getattr(args, "max_seconds"),
        max_iterations=getattr(args, "max_iterations"),
        idle_sleep_seconds=getattr(args, "idle_sleep_seconds"),
        progress_every=getattr(args, "progress_every"),
        plan_runner=PlanRunner(),
    )
    _flush_frontier(archive_service)
    save_model()
    print(json.dumps(summary, indent=2, sort_keys=True))


def _frontier_loop(
    archive_service: object,
    *,
    max_seconds: float,
    max_iterations: int,
    idle_sleep_seconds: float,
    progress_every: int,
    label: str = "iter",
    plan_runner: object | None = None,
) -> dict[str, object]:
    """Single-threaded run_next loop shared by frontier-loop and run-topic.

    With a ``plan_runner``, idle iterations (no sweep candidate) run one due
    active-crawl plan slice inline instead of sleeping, and the loop only
    stops as exhausted when neither side has work.
    """

    started = time.monotonic()
    iter_count = 0
    status_counts: dict[str, int] = {}
    plan_status_counts: dict[str, int] = {}
    idle_streak = 0
    last_log = started
    while True:
        elapsed = time.monotonic() - started
        if elapsed >= max_seconds:
            stop_reason = "max_seconds"
            break
        if iter_count >= max_iterations:
            stop_reason = "max_iterations"
            break
        db = SessionLocal()
        try:
            result = archive_service.run_next_frontier(db)
        except Exception as exc:
            status_counts["exception"] = status_counts.get("exception", 0) + 1
            db.rollback()
            print(f"# {label} {iter_count}: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
            time.sleep(idle_sleep_seconds)
            continue
        finally:
            _close_session(db)
        iter_count += 1
        if result is None:
            if plan_runner is not None and _run_one_due_plan(plan_runner, plan_status_counts):
                idle_streak = 0
                continue
            idle_streak += 1
            status_counts["no_candidates"] = status_counts.get("no_candidates", 0) + 1
            if idle_streak >= 3:
                stop_reason = "queue_exhausted"
                break
            time.sleep(idle_sleep_seconds)
            continue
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


def _run_one_due_plan(plan_runner: object, plan_status_counts: dict[str, int]) -> bool:
    with SessionLocal() as db:
        outcome = plan_runner.run_next_due(db)
    if outcome is None:
        return False
    plan_status_counts[outcome.status] = plan_status_counts.get(outcome.status, 0) + 1
    return True


def _flush_frontier(archive_service: object) -> None:
    """Persist buffered sweep outcomes before the loop returns."""
    db = SessionLocal()
    try:
        archive_service.frontier_runner.flush(db)
    finally:
        _close_session(db)


def _run_frontier_pool(args: object, *, archive_service: object, workers: int) -> None:
    from webarchiver.ai.online_model import save_model
    from webarchiver.application.crawl_plans import PlanRunner
    from webarchiver.application.crawl_pool import CrawlPool

    settings = get_settings()
    pool = CrawlPool(
        archive_service.frontier_runner,
        workers=workers,
        min_interval_seconds=settings.crawl_apex_min_interval_seconds,
        jitter_seconds=settings.crawl_apex_interval_jitter_seconds,
        plan_runner=PlanRunner(),
        plan_workers=settings.plan_workers,
    )
    evidence = pool.crawl(
        max_seconds=getattr(args, "max_seconds"),
        max_iterations=getattr(args, "max_iterations"),
    )
    save_model()
    print(json.dumps(evidence, indent=2, sort_keys=True))


def run_plan_run(args: object) -> None:
    """Manual tick / external-cron fallback for active crawl plans."""
    from dataclasses import asdict

    from webarchiver.application.crawl_plans import PlanRunner

    runner = PlanRunner()
    outcomes = []
    with SessionLocal() as db:
        plan_id = getattr(args, "plan_id", None)
        if plan_id is not None:
            outcomes.append(runner.run_plan_id(db, int(plan_id)))
        else:
            for _ in range(max(1, int(getattr(args, "max_plans", 1)))):
                outcome = runner.run_next_due(db)
                if outcome is None:
                    break
                outcomes.append(outcome)
    print(
        json.dumps(
            {"profile": "plan-run-v1", "ran": len(outcomes), "outcomes": [asdict(o) for o in outcomes]},
            indent=2,
            sort_keys=True,
            default=str,
        )
    )


def run_topic_summary() -> None:
    from webarchiver.scoring.topic_profile import load_topic_profile

    profile = load_topic_profile(get_settings())
    with SessionLocal() as db:
        urls_count = db.execute(sa_text("SELECT count(*) FROM get_urls")).scalar() or 0
        captures_count = db.execute(sa_text("SELECT count(*) FROM get_captures WHERE is_deleted=false")).scalar() or 0
        attempt_rows = db.execute(
            sa_text(
                "SELECT CASE "
                "WHEN suppression_reason IS NOT NULL THEN 'suppressed' "
                "WHEN last_error_kind IS NOT NULL THEN 'failed' "
                "WHEN last_success_at IS NOT NULL THEN 'fetched' "
                "ELSE 'pending' END AS bucket, count(*) "
                "FROM get_urls GROUP BY bucket ORDER BY count(*) DESC"
            )
        ).all()
        score_rows = db.execute(sa_text("SELECT (topic_score / 10) * 10 AS bucket, count(*) FROM get_urls GROUP BY bucket ORDER BY bucket DESC")).all()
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
                "url_attempt_buckets": {str(row[0]): int(row[1]) for row in attempt_rows},
                "topic_score_buckets": [{"bucket_low": int(row[0]), "count": int(row[1])} for row in score_rows],
                "top_apex_domains": [{"apex": str(row[0]), "count": int(row[1])} for row in domain_rows],
            },
            indent=2,
            sort_keys=True,
            default=str,
        )
    )


def run_mine_topic_terms_content(args: object) -> None:
    from webarchiver.application.topic_term_mining import mine_topic_terms_from_content
    from webarchiver.scoring.term_mining import TermMiningParameters

    params = TermMiningParameters(top_k=int(getattr(args, "top_k", 100) or 100))
    with SessionLocal() as db:
        evidence = mine_topic_terms_from_content(
            db,
            parameters=params,
            per_corpus_limit=int(getattr(args, "per_corpus_limit", 2000) or 2000),
        )
    print(json.dumps(evidence, indent=2, sort_keys=True, default=str))


def run_topic(args: object, *, archive_service: object) -> None:
    from webarchiver.ai.online_model import save_model
    from webarchiver.scoring.topic_profile import load_topic_profile
    from webarchiver.site_ai.service import SiteAiCrawlerGenerationService

    topic = load_topic_profile(get_settings())
    run_started = time.monotonic()
    phases: dict[str, object] = {}

    if not getattr(args, "no_seed"):
        if getattr(args, "reset"):
            with SessionLocal() as db:
                db.execute(sa_text(_RESET_URLS_SQL))
                db.commit()
        seeded: list[dict[str, object]] = []
        for seed in topic.seed_urls:
            with SessionLocal() as db:
                result = archive_service.capture_url(db, seed.url)
                db.commit()
            seeded.append({**seed.metadata(), "capture_id": result.get("capture_id"), "discovered": (result.get("result") or {}).get("discovered_count")})
        phases["seed"] = {"reset": getattr(args, "reset"), "count": len(seeded), "seeds": seeded}

    phases["frontier_loop"] = _frontier_loop(
        archive_service,
        max_seconds=getattr(args, "max_seconds"),
        max_iterations=getattr(args, "max_iterations"),
        idle_sleep_seconds=1.0,
        progress_every=10,
        label="run-topic loop iter",
    )
    _flush_frontier(archive_service)
    save_model()

    extractor_results: list[dict[str, object]] = []
    if not getattr(args, "no_extractor"):
        site_ai_generation = SiteAiCrawlerGenerationService()
        with SessionLocal() as db:
            apex_rows = db.execute(
                sa_text(
                    "SELECT ad.id AS apex_id, ad.apex_hostname, ad.route_script_id, "
                    "       ad.success_count, ad.failure_count "
                    "FROM apex_domains ad "
                    "WHERE ad.is_deleted=false "
                    "ORDER BY (coalesce(ad.success_count, 0) + coalesce(ad.failure_count, 0)) DESC, ad.id ASC "
                    "LIMIT :top "
                ),
                {"top": getattr(args, "extractor_top_apex")},
            ).all()
        for apex_row in apex_rows:
            apex_id, apex_hostname, route_script_id = int(apex_row[0]), str(apex_row[1]), int(apex_row[2] or 0)
            try:
                with SessionLocal() as db:
                    ai_result = site_ai_generation.maybe_generate_for_apex_id(db, apex_id)
                    db.commit()
            except Exception as exc:
                extractor_results.append({"apex": apex_hostname, "status": "failed", "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
                continue
            item = {"apex": apex_hostname, "previous_route_script_id": route_script_id, **ai_result} if isinstance(ai_result, dict) else {"apex": apex_hostname, "status": "skipped_no_result"}
            extractor_results.append(item)
        phases["extractor_generation"] = {"count": len(extractor_results), "results": extractor_results}
    else:
        phases["extractor_generation"] = {"skipped": True, "reason": "no_extractor_flag"}

    with SessionLocal() as db:
        totals = db.execute(
            sa_text(
                "SELECT (SELECT count(*) FROM get_urls) urls, "
                "(SELECT count(*) FROM get_urls WHERE last_success_at IS NOT NULL) fetched_urls, "
                "(SELECT count(*) FROM get_captures WHERE is_deleted=false) captures, "
                "(SELECT count(*) FROM crawler_scripts) scripts "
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
                    "crawler_scripts": int(totals[3]),
                },
            },
            indent=2,
            sort_keys=True,
            default=str,
        )
    )
