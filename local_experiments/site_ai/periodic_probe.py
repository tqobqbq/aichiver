#!/usr/bin/env python3
"""Run one active package plan twice through the ordinary operator HTTP API."""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

from aichiver.cli.http_client import OperatorHttpClient, OperatorHttpError


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _write(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def _plans(client: OperatorHttpClient) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    cursor = None
    while True:
        query = '/api/crawl-plans?limit=200'
        if cursor is not None:
            query += f'&after_id={cursor}'
        page = client.request('GET', query)
        if not isinstance(page, dict) or not isinstance(page.get('items'), list):
            raise ValueError('invalid crawl-plans response')
        rows.extend(page['items'])
        if not page.get('has_more'):
            return rows
        next_cursor = page.get('next_cursor')
        if type(next_cursor) is not int or (cursor is not None and next_cursor <= cursor):
            raise ValueError('invalid crawl-plans cursor')
        cursor = next_cursor


def _plan(rows: list[dict[str, Any]], package_id: int, plan_id: int | None) -> dict[str, Any]:
    eligible = [
        row for row in rows
        if row.get('site_ai_package_id') == package_id
        and row.get('enabled') is True
        and (plan_id is None or row.get('id') == plan_id)
    ]
    if len(eligible) != 1:
        choices = [(row.get('id'), row.get('task_name')) for row in eligible]
        raise ValueError(f'select one enabled package plan with --plan-id; matching plans: {choices}')
    return eligible[0]


def _active_package(client: OperatorHttpClient, package_id: int) -> dict[str, Any]:
    package = client.request('GET', f'/api/site-ai/packages/{package_id}')
    if not isinstance(package, dict) or package.get('id') != package_id:
        raise ValueError('invalid package response')
    if package.get('status') != 'active' or not package.get('current_commit_oid'):
        raise ValueError('the package must have an active accepted revision')
    return package


def probe(
    client: OperatorHttpClient,
    *,
    package_id: int,
    plan_id: int | None,
    counts: Callable[[], dict[str, int]],
    report: dict[str, Any],
    save: Callable[[], None],
) -> None:
    package = _active_package(client, package_id)
    report['package_before'] = package
    report['runs'] = []
    for index in range(2):
        plans_before = _plans(client)
        selected = _plan(plans_before, package_id, plan_id)
        plan_id = selected['id']
        run: dict[str, Any] = {
            'iteration': index + 1,
            'started_at': _now(),
            'selected_plan': selected,
            'plans_before': plans_before,
            'table_counts_before': counts(),
        }
        report['runs'].append(run)
        save()
        # The operator endpoint chooses a global due plan by ascending ID.
        # Do not change other schedules to force our selection.
        now_seconds = datetime.now(UTC).timestamp()
        competing = [
            row['id'] for row in plans_before
            if row.get('enabled') is True and row['id'] < plan_id
            and row.get('next_run_at') is not None
            and row['next_run_at'] <= now_seconds + 120
        ]
        if competing:
            raise ValueError(f'earlier due plans could run instead: {competing}')
        active = _active_package(client, package_id)
        if active['current_commit_oid'] != package['current_commit_oid']:
            raise ValueError('package revision changed during periodic probe')
        run['run_now_receipt'] = client.request(
            'PATCH', f'/api/crawl-plans/{plan_id}',
            payload={'expected_schedule_version': selected['schedule_version'], 'run_now': True},
        )
        save()
        try:
            run['operator_result'] = client.request(
                'POST', '/api/operator/periodic/run',
                payload={'max_tasks': 1, 'max_seconds': 120.0},
                operation_seconds=120.0,
            )
        finally:
            # Retain readback even when the write response is lost. Never retry
            # an uncertain run or count its schedule alone as an execution.
            run['plans_after'] = _plans(client)
            run['table_counts_after'] = counts()
            run['finished_at'] = _now()
            run['row_count_delta'] = {
                name: value - run['table_counts_before'][name]
                for name, value in run['table_counts_after'].items()
            }
            save()
        result = run['operator_result']
        outcomes = result.get('outcomes', []) if isinstance(result, dict) else []
        exact_success = (
            len(outcomes) == 1
            and outcomes[0].get('plan_id') == plan_id
            and outcomes[0].get('site_ai_package_id') == package_id
            and outcomes[0].get('status') in {'committed', 'deferred'}
            and outcomes[0].get('error') is None
        )
        run['selected_plan_executed_successfully'] = exact_success
        save()
        if not exact_success:
            report['status'] = 'execution_not_confirmed'
            return
    report['package_after'] = _active_package(client, package_id)
    report['second_run_row_count_delta'] = report['runs'][1]['row_count_delta']
    report['status'] = 'two_executions_confirmed'
    report['interpretation'] = (
        'A normal deferral confirms execution and progress commit, not completion of the scan. '
        'Row counts are observations, not a deduplication verdict. Review source identities, '
        'content changes and task cursors; an unchanged count can also mean no work was due.'
    )


def _table_names(args: argparse.Namespace) -> list[str]:
    names = {'public.get_urls', 'public.get_captures', 'public.post_captures', 'public.artifacts'}
    names.update(args.table)
    if args.activation_report is not None:
        value = json.loads(args.activation_report.read_text(encoding='utf-8'))
        names.update(value.get('candidate_tables', {}))
    return sorted(names)


def _counts(engine, names: list[str]) -> dict[str, int]:
    quote = engine.dialect.identifier_preparer.quote_identifier
    with engine.connect() as connection:
        connection.execute(text('SET TRANSACTION READ ONLY'))
        result = {}
        for name in names:
            parts = name.split('.')
            if len(parts) not in {1, 2} or not all(parts):
                raise ValueError(f'invalid schema.table name: {name!r}')
            qualified = '.'.join(quote(part) for part in parts)
            result[name] = int(connection.scalar(text(f'SELECT count(*) FROM {qualified}')))
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package-id', type=int, required=True)
    parser.add_argument('--plan-id', type=int)
    parser.add_argument('--table', action='append', default=[], help='Actual schema.table to count; repeatable')
    parser.add_argument('--activation-report', type=Path, help='Use its actual candidate_tables inventory')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report: dict[str, Any] = {
        'profile': 'aichiver-periodic-probe-v1', 'status': 'running',
        'package_id': args.package_id, 'started_at': _now(),
        'max_tasks_per_run': 1, 'max_seconds_per_run': 120,
    }
    save = lambda: _write(args.output, report)
    save()
    engine = None
    try:
        names = _table_names(args)
        engine = create_engine(os.environ['AICHIVER_DATABASE_URL'])
        with OperatorHttpClient.from_environment() as client:
            report['app_origin'] = client.origin
            probe(client, package_id=args.package_id, plan_id=args.plan_id,
                  counts=lambda: _counts(engine, names), report=report, save=save)
    except OperatorHttpError as exc:
        report.update(status='operator_error', error=exc.payload)
    except Exception as exc:
        report.update(status='error', error={'type': type(exc).__name__, 'message': str(exc)[:1500]})
    finally:
        if engine is not None:
            engine.dispose()
        report['finished_at'] = _now()
        save()
    print(json.dumps({'status': report['status'], 'output': str(args.output)}, ensure_ascii=False))
    return 0 if report['status'] == 'two_executions_confirmed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
