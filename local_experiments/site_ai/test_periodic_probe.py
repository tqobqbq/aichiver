from __future__ import annotations

import json

import httpx
import pytest

from aichiver.cli.http_client import OperatorHttpClient, OperatorHttpError
from local_experiments.site_ai.periodic_probe import _plans, probe


def _scenario(*, fail_run=False, wrong_plan=False, stale_patch=False, outcome='committed'):
    plan = {
        'id': -7, 'site_ai_package_id': -2, 'enabled': True,
        'task_name': 'discover', 'schedule_version': 0,
        'next_run_at': 0, 'last_run_at': None, 'last_error': None,
    }
    requests = []
    state = {'runs': 0, 'plan': plan}

    def respond(request):
        requests.append(request)
        if request.url.path == '/api/site-ai/packages/-2':
            return httpx.Response(200, json={'id': -2, 'status': 'active', 'current_commit_oid': 'a' * 40})
        if request.method == 'GET':
            return httpx.Response(200, json={'items': [dict(plan)], 'has_more': False, 'next_cursor': None})
        if request.method == 'PATCH':
            if stale_patch:
                return httpx.Response(409, json={'detail': 'crawl_plan_version_changed'})
            payload = json.loads(request.content)
            assert payload == {'expected_schedule_version': plan['schedule_version'], 'run_now': True}
            plan['schedule_version'] += 1
            return httpx.Response(200, json=dict(plan))
        assert request.url.path == '/api/operator/periodic/run'
        assert json.loads(request.content) == {'max_tasks': 1, 'max_seconds': 120.0}
        state['runs'] += 1
        plan['schedule_version'] += 1
        plan['last_run_at'] = 100 + state['runs']
        if fail_run:
            raise httpx.ReadTimeout('reply lost', request=request)
        return httpx.Response(200, json={
            'ran': 1, 'stop_reason': 'max_tasks', 'outcomes': [{
                'plan_id': -8 if wrong_plan else -7,
                'site_ai_package_id': -2,
                'status': outcome, 'error': None,
            }],
        })

    return respond, requests, state


@pytest.mark.parametrize('outcome', ['committed', 'deferred'])
def test_probe_runs_same_plan_twice_with_fresh_cas_and_records_deltas(outcome):
    respond, requests, state = _scenario(outcome=outcome)
    report = {'status': 'running'}
    saved = []
    with OperatorHttpClient('http://test.example', transport=httpx.MockTransport(respond)) as client:
        probe(client, package_id=-2, plan_id=None,
              counts=lambda: {'public.entities': min(state['runs'], 1)}, report=report,
              save=lambda: saved.append(json.loads(json.dumps(report))))
    assert report['status'] == 'two_executions_confirmed'
    assert report['runs'][0]['row_count_delta'] == {'public.entities': 1}
    assert report['second_run_row_count_delta'] == {'public.entities': 0}
    assert [run['selected_plan']['schedule_version'] for run in report['runs']] == [0, 2]
    assert all(run['selected_plan_executed_successfully'] for run in report['runs'])
    assert state['plan']['schedule_version'] == 4
    assert len([r for r in requests if r.method == 'POST']) == 2
    assert saved


def test_probe_preserves_readback_after_lost_response_without_retrying_run():
    respond, requests, state = _scenario(fail_run=True)
    report = {'status': 'running'}
    with OperatorHttpClient('http://test.example', transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(OperatorHttpError):
            probe(client, package_id=-2, plan_id=-7,
                  counts=lambda: {'entities': state['runs']}, report=report, save=lambda: None)
    assert len([r for r in requests if r.method == 'POST']) == 1
    assert report['runs'][0]['plans_after'][0]['last_run_at'] == 101
    assert report['runs'][0]['table_counts_after'] == {'entities': 1}
    assert 'selected_plan_executed_successfully' not in report['runs'][0]


def test_probe_does_not_mistake_another_plan_for_selected_execution():
    respond, requests, state = _scenario(wrong_plan=True)
    report = {'status': 'running'}
    with OperatorHttpClient('http://test.example', transport=httpx.MockTransport(respond)) as client:
        probe(client, package_id=-2, plan_id=-7,
              counts=lambda: {'entities': state['runs']}, report=report, save=lambda: None)
    assert report['status'] == 'execution_not_confirmed'
    assert len([r for r in requests if r.method == 'POST']) == 1


def test_stale_schedule_version_never_dispatches_task():
    respond, requests, state = _scenario(stale_patch=True)
    with OperatorHttpClient('http://test.example', transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(OperatorHttpError):
            probe(client, package_id=-2, plan_id=-7, counts=lambda: {},
                  report={}, save=lambda: None)
    assert state['runs'] == 0
    assert not any(r.method == 'POST' for r in requests)


def test_plan_listing_follows_signed_id_cursor():
    seen = []

    def respond(request):
        seen.append(str(request.url))
        more = 'after_id' not in request.url.params
        return httpx.Response(200, json={
            'items': [{'id': -7 if more else -6}],
            'has_more': more, 'next_cursor': -7 if more else None,
        })

    with OperatorHttpClient('http://test.example', transport=httpx.MockTransport(respond)) as client:
        assert _plans(client) == [{'id': -7}, {'id': -6}]
    assert seen[-1].endswith('limit=200&after_id=-7')
