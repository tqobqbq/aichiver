#!/usr/bin/env python3
"""Accept one reviewed experiment candidate and run a bounded live readback.

Candidate review and publication use the running server at
``AICHIVER_APP_ORIGIN`` through the production operator HTTP client. The live
probe stays in ``local_experiments``: it knows the evaluation site and may
inspect candidate-created tables, while core authoring remains site-generic.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
import os
import subprocess
import sys
import time
import traceback
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from local_experiments.site_ai.pixiv import run_round as generation  # noqa: E402
from aichiver.cli.http_client import OperatorHttpClient, OperatorHttpError  # noqa: E402
from aichiver.db.enums import LlmState  # noqa: E402


_PROFILE = "aichiver-site-ai-pixiv-live-probe-v1"
_MAX_SAMPLE_TABLES = 32
_MAX_SAMPLE_ROWS = 20
_MAX_TEXT_CHARS = 2_000
_JOB_STATES = frozenset(state.value for state in LlmState)
_TERMINAL_JOB_STATES = frozenset({"succeeded", "failed", "cancelled", "rejected"})


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--round-id", required=True)
    parser.add_argument("--external-root", type=Path, default=generation.DEFAULT_EXTERNAL_ROOT)
    parser.add_argument("--proxy-url", default="http://127.0.0.1:20171")
    parser.add_argument("--accept-candidate", action="store_true")
    parser.add_argument("--accept-unqualified", action="store_true")
    parser.add_argument("--allow-noncomparable", action="store_true")
    parser.add_argument("--skip-live-fetch", action="store_true")
    parser.add_argument("--max-publication-seconds", type=float, default=300.0)
    parser.add_argument("--poll-seconds", type=float, default=1.0)
    parser.add_argument("--max-frontier-seconds", type=float, default=120.0)
    parser.add_argument("--max-frontier-iterations", type=int, default=20)
    return parser.parse_args()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _jsonable(value: Any) -> Any:
    if dataclasses.is_dataclass(value):
        return _jsonable(dataclasses.asdict(value))
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, bytes):
        return {
            "kind": "bytes",
            "bytes": len(value),
        }
    if isinstance(value, str):
        if len(value) <= _MAX_TEXT_CHARS:
            return value
        encoded = value.encode("utf-8")
        return {
            "kind": "truncated-text",
            "chars": len(value),
            "bytes": len(encoded),
            "prefix": value[:_MAX_TEXT_CHARS],
        }
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(item) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(_jsonable(value), ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )


def _append_progress(path: Path, event: str, **fields: Any) -> None:
    payload = {"at": _now(), "event": event, **_jsonable(fields)}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _load_object(path: Path, *, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"{label} is unavailable or malformed: {path}") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"{label} must be a JSON object")
    return value


def _require_activation_gate(
    args: argparse.Namespace,
    round_report: dict[str, Any],
    evaluation: dict[str, Any],
) -> tuple[int, str, int]:
    if args.accept_candidate is not True:
        raise RuntimeError("activation requires the explicit --accept-candidate flag")
    if round_report.get("status") != "completed" and not args.allow_noncomparable:
        raise RuntimeError("authoring round did not complete")
    final_job = round_report.get("final_job")
    candidate = round_report.get("candidate")
    if not isinstance(final_job, dict) or not isinstance(candidate, dict):
        raise RuntimeError("round has no reviewable candidate")
    if final_job.get("state") != "awaiting_review":
        raise RuntimeError("candidate is not awaiting review")
    if evaluation.get("status") != "qualified" and not args.accept_unqualified:
        raise RuntimeError(
            "static evaluation is not qualified; pass --accept-unqualified only for a disposable diagnostic"
        )
    changed = round_report.get("formal_inputs_changed_during_round")
    if changed is not False and not args.allow_noncomparable:
        raise RuntimeError(
            "round does not prove stable formal inputs; pass --allow-noncomparable only for diagnostics"
        )
    commit = candidate.get("commit_oid")
    if not isinstance(commit, str) or not commit:
        raise RuntimeError("candidate commit is unavailable")
    if final_job.get("candidate_commit_oid") != commit:
        raise RuntimeError("candidate commit does not match the reviewed job")
    return int(final_job["job_id"]), commit, int(final_job["claim_epoch"])


def _require_job_response(value: object, *, job_id: int) -> dict[str, Any]:
    if (
        not isinstance(value, dict)
        or value.get("job_id") != job_id
        or not isinstance(value.get("state"), str)
        or value.get("state") not in _JOB_STATES
    ):
        raise RuntimeError("server returned an invalid Site-AI job response")
    return value


def _quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _quote_qualified_table(value: str) -> str:
    schema, separator, table = value.partition(".")
    if not separator or not schema or not table or "." in table:
        return _quote_identifier(value)
    return f"{_quote_identifier(schema)}.{_quote_identifier(table)}"


def _table_inventory() -> dict[str, dict[str, Any]]:
    from sqlalchemy import text

    from aichiver.db.session import SessionLocal

    with SessionLocal() as db:
        rows = db.execute(
            text(
                "SELECT table_schema, table_name, column_name, data_type, "
                "udt_name, is_nullable "
                "FROM information_schema.columns "
                "WHERE table_schema NOT IN "
                "('pg_catalog', 'information_schema', 'pg_toast') "
                "AND table_schema NOT LIKE 'pg_temp_%' "
                "AND table_schema NOT LIKE 'pg_toast_temp_%' "
                "ORDER BY table_schema, table_name, ordinal_position"
            )
        ).all()
    result: dict[str, dict[str, Any]] = {}
    for (
        table_schema,
        table_name,
        column_name,
        data_type,
        udt_name,
        nullable,
    ) in rows:
        qualified = f"{table_schema}.{table_name}"
        entry = result.setdefault(qualified, {"columns": []})
        entry["columns"].append(
            {
                "name": str(column_name),
                "data_type": str(data_type),
                "udt_name": str(udt_name),
                "nullable": str(nullable),
            }
        )
    return result


def _candidate_table_names(
    round_report: dict[str, Any],
    evaluation: dict[str, Any],
    inventory: dict[str, dict[str, Any]],
) -> list[str]:
    before = round_report.get("schema_before_generation")
    baseline = (
        set(before.get("tables", {}))
        if isinstance(before, dict) and isinstance(before.get("tables"), dict)
        else set()
    )
    names = {
        name
        for name in inventory
        if name not in baseline and name.rsplit(".", 1)[-1] not in baseline
    }
    facts = evaluation.get("static_facts")
    if isinstance(facts, dict) and isinstance(facts.get("table_names"), list):
        static_names = {
            str(value)
            for value in facts["table_names"]
            if isinstance(value, str)
        }
        names.update(
            name
            for name in inventory
            if name in static_names or name.rsplit(".", 1)[-1] in static_names
        )
    return sorted(names)[:_MAX_SAMPLE_TABLES]


def _sample_tables(
    names: list[str],
    inventory: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    from sqlalchemy import text

    from aichiver.db.session import SessionLocal

    sampled: dict[str, dict[str, Any]] = {}
    with SessionLocal() as db:
        for name in names:
            quoted = _quote_qualified_table(name)
            entry: dict[str, Any] = {
                "columns": inventory[name]["columns"],
            }
            try:
                entry["row_count"] = int(
                    db.execute(text(f"SELECT count(*) FROM {quoted}")).scalar_one()
                )
                rows = db.execute(
                    text(f"SELECT * FROM {quoted} LIMIT {_MAX_SAMPLE_ROWS}")
                ).mappings()
                entry["sample_rows"] = [
                    {str(key): _jsonable(value) for key, value in row.items()}
                    for row in rows
                ]
            except BaseException as exc:
                db.rollback()
                entry["read_error"] = type(exc).__name__
            sampled[name] = entry
    return sampled


def _platform_counts() -> dict[str, int | None]:
    from sqlalchemy import text

    from aichiver.db.session import SessionLocal

    queries = {
        "urls": "SELECT count(*) FROM get_urls",
        "captures": "SELECT count(*) FROM get_captures",
        "processed_urls": (
            "SELECT count(*) FROM get_url_states "
            "WHERE last_processing_success_at IS NOT NULL"
        ),
        "failed_urls": (
            "SELECT count(*) FROM get_url_states "
            "WHERE last_processing_error_kind IS NOT NULL"
        ),
        "periodic_plans": "SELECT count(*) FROM crawl_plans",
    }
    result: dict[str, int | None] = {}
    with SessionLocal() as db:
        for key, query in queries.items():
            try:
                result[key] = int(db.execute(text(query)).scalar_one())
            except BaseException:
                db.rollback()
                result[key] = None
    return result


def _active_binding(apex_hostname: str) -> dict[str, Any] | None:
    from sqlalchemy import select

    from aichiver.db.models.site_ai import ApexDomain, SiteAiPackage
    from aichiver.db.session import SessionLocal

    with SessionLocal() as db:
        row = db.execute(
            select(
                ApexDomain.id,
                ApexDomain.site_ai_package_id,
                ApexDomain.pending_site_ai_package_id,
                SiteAiPackage.is_active,
                SiteAiPackage.current_commit_oid,
            )
            .join(SiteAiPackage, SiteAiPackage.id == ApexDomain.site_ai_package_id)
            .where(ApexDomain.apex_hostname == apex_hostname)
        ).one_or_none()
    if row is None:
        return None
    return {
        "apex_domain_id": int(row[0]),
        "package_id": int(row[1]),
        "pending_package_id": None if row[2] is None else int(row[2]),
        "package_active": bool(row[3]),
        "current_commit_oid": row[4],
    }


def _run_probe_command(
    *,
    name: str,
    argv: list[str],
    output_root: Path,
    progress_path: Path,
    timeout: float,
) -> dict[str, Any]:
    _append_progress(progress_path, "probe_command_started", name=name, argv=argv)
    started = datetime.now(UTC)
    try:
        completed = subprocess.run(
            argv,
            cwd=REPO_ROOT,
            env=dict(os.environ),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
            timeout=timeout,
        )
        output = completed.stdout
        returncode: int | None = completed.returncode
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        output = str(exc.stdout or "")
        returncode = None
        timed_out = True
    log_path = output_root / "live-commands" / f"{name}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(output, encoding="utf-8")
    result = {
        "name": name,
        "argv": argv,
        "returncode": returncode,
        "timed_out": timed_out,
        "elapsed_seconds": round((datetime.now(UTC) - started).total_seconds(), 3),
        "log": str(log_path),
        "output_bytes": len(output.encode("utf-8")),
    }
    _append_progress(progress_path, "probe_command_finished", **result)
    return result


def _run_live_fetches(
    args: argparse.Namespace,
    *,
    output_root: Path,
    progress_path: Path,
) -> list[dict[str, Any]]:
    commands: list[dict[str, Any]] = []
    for index, url in enumerate(generation.SEED_URLS, start=1):
        commands.append(
            _run_probe_command(
                name=f"activated-capture-{index}",
                argv=[
                    sys.executable,
                    "-m",
                    "aichiver.main",
                    "archive-url",
                    url,
                    "--proxy-url",
                    args.proxy_url,
                ],
                output_root=output_root,
                progress_path=progress_path,
                timeout=180,
            )
        )
    commands.append(
        _run_probe_command(
            name="activated-frontier",
            argv=[
                sys.executable,
                "-m",
                "aichiver.main",
                "run-topic",
                "--no-seed",
                "--max-seconds",
                str(args.max_frontier_seconds),
                "--max-iterations",
                str(args.max_frontier_iterations),
            ],
            output_root=output_root,
            progress_path=progress_path,
            timeout=max(30.0, args.max_frontier_seconds + 90.0),
        )
    )
    return commands


def _activate(args: argparse.Namespace) -> dict[str, Any]:
    if not math.isfinite(args.max_publication_seconds) or args.max_publication_seconds <= 0:
        raise ValueError("max-publication-seconds must be positive and finite")
    if not math.isfinite(args.poll_seconds) or args.poll_seconds <= 0:
        raise ValueError("poll-seconds must be positive and finite")
    if (
        not math.isfinite(args.max_frontier_seconds)
        or args.max_frontier_seconds <= 0
        or args.max_frontier_iterations <= 0
    ):
        raise ValueError("frontier bounds must be positive")
    output_root = generation.ROUNDS_ROOT / args.round_id
    report_path = output_root / "round-report.json"
    evaluation_path = output_root / "evaluation.json"
    round_report = _load_object(report_path, label="round report")
    evaluation = _load_object(evaluation_path, label="static evaluation")
    job_id, commit, review_epoch = _require_activation_gate(
        args,
        round_report,
        evaluation,
    )
    external_round = args.external_root.expanduser().resolve() / args.round_id
    expected_external = round_report.get("external_state")
    if isinstance(expected_external, str) and Path(expected_external).resolve() != external_round:
        raise RuntimeError("round external state does not match --external-root")

    progress_path = output_root / "activation-progress.jsonl"
    _append_progress(
        progress_path,
        "activation_started",
        round_id=args.round_id,
        job_id=job_id,
        candidate_commit_oid=commit,
        review_epoch=review_epoch,
    )
    result: dict[str, Any] = {
        "profile": _PROFILE,
        "status": "running",
        "round_id": args.round_id,
        "started_at": _now(),
        "job_id": job_id,
        "candidate_commit_oid": commit,
        "review_epoch": review_epoch,
        "static_evaluation_status": evaluation.get("status"),
        # Package review does not approve the separate GLOBAL_NOTES baseline.
        "knowledge_promoted": False,
        "formal_inputs_changed_during_round": round_report.get(
            "formal_inputs_changed_during_round"
        ),
        "platform_counts_before": _platform_counts(),
        "binding_before": _active_binding(generation.APEX_HOSTNAME),
    }
    _write_json(output_root / "activation-report.partial.json", result)

    with OperatorHttpClient.from_environment() as client:
        result["app_origin"] = client.origin
        job_path = f"/api/site-ai/jobs/{job_id}"
        result["job_before_accept"] = _require_job_response(
            client.request("GET", job_path), job_id=job_id,
        )
        _write_json(output_root / "activation-report.partial.json", result)
        receipt = _require_job_response(
            client.request(
                "POST",
                f"{job_path}/review",
                payload={
                    "action": "accept",
                    "expected_candidate_commit_oid": commit,
                    "expected_review_epoch": review_epoch,
                },
            ),
            job_id=job_id,
        )
        result["accept_receipt"] = receipt
        timeline: list[dict[str, Any]] = []
        result["publication_timeline"] = timeline
        final = receipt
        result["final_job"] = final
        _write_json(output_root / "activation-report.partial.json", result)
        deadline = time.monotonic() + args.max_publication_seconds
        while (remaining := deadline - time.monotonic()) > 0:
            final = _require_job_response(
                client.request(
                    "GET", job_path, operation_seconds=min(30.0, remaining),
                ),
                job_id=job_id,
            )
            timeline.append({"at": _now(), "job": final})
            result["final_job"] = final
            _append_progress(progress_path, "publication_observed", state=final["state"])
            _write_json(output_root / "activation-report.partial.json", result)
            if final["state"] in _TERMINAL_JOB_STATES:
                break
            time.sleep(min(args.poll_seconds, max(0.0, deadline - time.monotonic())))
        result["final_job"] = final
        result["publication_timed_out"] = final["state"] not in _TERMINAL_JOB_STATES

    result["binding_after_activation"] = _active_binding(generation.APEX_HOSTNAME)
    if result["publication_timed_out"]:
        result["status"] = "activation_pending"
    elif result["final_job"]["state"] != "succeeded":
        result["status"] = "activation_failed"
    else:
        if args.skip_live_fetch:
            result["live_commands"] = []
        else:
            result["live_commands"] = _run_live_fetches(
                args,
                output_root=output_root,
                progress_path=progress_path,
            )
        inventory = _table_inventory()
        table_names = _candidate_table_names(round_report, evaluation, inventory)
        result["candidate_tables"] = _sample_tables(table_names, inventory)
        result["platform_counts_after"] = _platform_counts()
        result["binding_after_probe"] = _active_binding(generation.APEX_HOSTNAME)
        command_failures = [
            command["name"]
            for command in result["live_commands"]
            if command.get("returncode") != 0 or command.get("timed_out") is True
        ]
        result["live_command_failures"] = command_failures
        result["quality_verdict"] = "not_assessed_by_activation"
        result["status"] = (
            "activated_without_probe" if args.skip_live_fetch
            else "activated_commands_completed" if not command_failures
            else "activated_probe_partial"
        )
    result["completed_at"] = _now()
    _write_json(output_root / "activation-report.json", result)
    (output_root / "activation-report.partial.json").unlink(missing_ok=True)
    _append_progress(progress_path, "activation_finished", status=result["status"])
    return result


def main() -> int:
    args = _arguments()
    output_root = generation.ROUNDS_ROOT / args.round_id
    try:
        result = _activate(args)
    except BaseException as exc:
        output_root.mkdir(parents=True, exist_ok=True)
        (output_root / "activation-failure.txt").write_text(
            traceback.format_exc(),
            encoding="utf-8",
        )
        result = {
            "profile": _PROFILE,
            "status": "failed",
            "round_id": args.round_id,
            "failure": {
                "kind": type(exc).__name__,
                **({"operator_error": exc.payload} if isinstance(exc, OperatorHttpError) else {}),
            },
            "completed_at": _now(),
        }
        _write_json(output_root / "activation-report.json", result)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return exc.exit_code if isinstance(exc, OperatorHttpError) else 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["status"] in {"activated_without_probe", "activated_commands_completed"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
