from __future__ import annotations
from tests.helpers.crawl import HeldLeadership
from tests.helpers.routing import route, state

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from sqlalchemy import select, text

from aichiver.authoring.generation.terminal import ControlEnvelope, RuntimeRepairEnvelope
from aichiver.authoring.jobs import WorkflowService
from aichiver.authoring.runtime_failures import runtime_failure_handler
from aichiver.authoring.runtime_failure_batches import enqueue_due_package_zero_failures
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.crawl.periodic.runner import PeriodicTaskRunner
from aichiver.db.enums import ApexDomainStatus
from aichiver.db.models import ApexDomain, CrawlPlan, AuthoringWorkflow, RuntimeFailureEvent, SiteAiPackage
from aichiver.packages.contracts import PackageCallFailed
from aichiver.packages.factory import build_host_resources, production_environment_factory
from aichiver.packages.frontend.storage import FrontendReleaseStorage
from aichiver.packages.layout import PackageLayout
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.routing import RouteReader
from aichiver.packages.contracts import CallDeferred
from aichiver.packages.source.current import CurrentReleaseReader
from aichiver.packages.source.exports import CommitExportStore
from aichiver.packages.source.repository import PackageRepository
from aichiver.packages.source.workspaces import CandidateWorkspaceStore
from site_package_sdk import ProcessUrlRequest


ROUTER = """
from site_package_sdk import ProcessUrlResult, db, packages

def select(url, function_name, kwargs):
    if function_name == 'can_admit_url':
        assert False, 'nested admission evidence'
    db.execute("INSERT INTO runtime_test_effects VALUES ('item')")
    if kwargs.get('nested'):
        # Hold the dependency's row to catch premature diagnosis transactions.
        db.execute('SELECT id FROM site_ai_packages WHERE id=2 FOR UPDATE')
        packages.can_admit_url('https://dependency.example/item')
    observed = db.scalar('SELECT value FROM runtime_test_observation')
    assert observed == 1, f'expected state 1; observed {observed}'
    return ProcessUrlResult.completed()
"""
LIFECYCLE = """
from site_package_sdk import db
from . import router

def prepare():
    db.execute("INSERT INTO runtime_test_effects VALUES ('prepare')")

def trial():
    router.select('https://example.com/item', 'process_url', {})
"""
PERIODIC = """
from . import router

def refresh(apex_id):
    router.select('https://example.com/item', 'process_url', {})
"""


@pytest.fixture
def runtime_workflow(postgres_session_factory, tmp_path):
    sessions = postgres_session_factory
    source = tmp_path / 'default'
    source.mkdir()
    for name, content in [('router.py', ROUTER), ('lifecycle.py', LIFECYCLE), ('periodic.py', PERIODIC)]:
        (source / name).write_text(content)
    layout = PackageLayout(tmp_path / 'state', source)
    layout.ensure_directories()
    repository = PackageRepository(layout)
    repository.ensure()
    workspaces = CandidateWorkspaceStore(layout)
    workspaces.prepare(job_id=0, source=source)
    initial = repository.commit_candidate(job_id=0, claim_epoch=1, base_commit=None)
    repository.retain_revision(1, initial)
    with sessions.begin() as db:
        db.add_all([
            SiteAiPackage(id=0),
            SiteAiPackage(id=1, current_commit_oid=initial),
            SiteAiPackage(id=2, current_commit_oid=initial),
        ])
        db.flush()
        db.add_all([
            ApexDomain(id=1, apex_hostname='example.com', site_ai_package_id=1),
            ApexDomain(id=2, apex_hostname='dependency.example', site_ai_package_id=2),
        ])
        db.execute(text('CREATE TABLE runtime_test_effects (value text NOT NULL)'))
        db.execute(text('CREATE TABLE runtime_test_observation (value integer NOT NULL)'))
        db.execute(text('INSERT INTO runtime_test_observation VALUES (2)'))
    exports = CommitExportStore(layout, repository)
    resources = build_host_resources(
        session_factory=sessions, layout=layout,
        settings=SimpleNamespace(
            local_artifact_root=tmp_path / 'artifacts', local_artifact_packfile_max_bytes=4096,
            default_request_timeout_seconds=5.0, site_ai_authoring_proxy_pool_json=SecretStr('{"routes":[]}'),
        ),
    )
    runtime = PackageRuntime(
        CurrentReleaseReader(layout, exports, sessions).current,
        environment_factory=production_environment_factory(resources),
        failure_handler=runtime_failure_handler(sessions), default_timeout=10,
        route_reader=RouteReader(sessions),
    )
    from tests.helpers.llm import workflow_executor

    generator = SimpleNamespace(executor=workflow_executor(tmp_path / "runs"), design_principles=lambda: "test principles",
                                generation_conversation=lambda *a, **kw: nullcontext(), requests=[],
                                record_submission=lambda commit, submission: None,
                                record_validation=lambda commit, outcome: None)

    def repair(request):
        generator.requests.append(request)
        (request.workspace / 'router.py').write_text(ROUTER.replace('observed == 1', 'observed in (1, 2)'))
        (request.workspace / 'SITE_NOTES.md').write_text('# Notes\n')
        return ControlEnvelope(action="submit", reason="accept both observed values", bind_apexes=[])

    generator.generate = repair
    service = WorkflowService(
        session_scope=sessions, package_runtime=runtime, repository=repository, exports=exports,
        candidate_validator=lambda job, snapshot, **options: runtime.validate(snapshot, **options),
        workspaces=workspaces, frontend_storage=FrontendReleaseStorage(layout.frontend_releases),
        generator=generator,
    )

    def job():
        with sessions() as db:
            return AuthoringJobRepository(db).get_job(db.scalar(select(AuthoringWorkflow.id)))

    def effects():
        with sessions() as db:
            return list(db.scalars(text('SELECT value FROM runtime_test_effects')))

    def call(package_id=1, **kwargs):
        request = ProcessUrlRequest(url='https://example.com/item', url_id=7,
                                    apex_domain_id=1, apex_hostname='example.com')
        return runtime.call(package_id, 'router', 'process_url', {'request': request, **kwargs}, url=request.url)

    try:
        yield SimpleNamespace(sessions=sessions, runtime=runtime, service=service, generator=generator,
                              initial=initial, call=call, job=job, effects=effects)
    finally:
        service.close()
        runtime.close()
        resources.close()


@pytest.mark.parametrize('resolution', ['resume', 'repair'])
def test_real_call_preserves_committed_stages_and_resumes_only_after_resolution(runtime_workflow, resolution):
    flow = runtime_workflow
    with pytest.raises(PackageCallFailed, match='observed 2'):
        flow.call()
    assert flow.effects() == ['item']
    job = flow.job()
    evidence = json.loads(job.runtime_error)
    assert (evidence['entry'], evidence['type'], evidence['url_id']) == ('router', 'AssertionError', 7)
    assert 'expected state 1' in evidence['traceback']
    assert flow.call() == CallDeferred("waiting")

    if resolution == 'resume':
        with flow.sessions.begin() as db:
            db.execute(text('UPDATE runtime_test_observation SET value=1'))
        flow.generator.generate = lambda request: RuntimeRepairEnvelope(action='resume', reason='Transient evidence cleared; source unchanged.', bind_apexes=[])

    flow.service.run_once(job.job_id)
    if resolution == 'repair':
        candidate = flow.job()
        assert candidate.state == 'awaiting_review'
        assert json.loads(flow.generator.requests[0].job.runtime_error) == evidence
        assert flow.effects() == ['item']  # validation rolled back; live stage retained
        assert flow.call() == CallDeferred("modifying")
        flow.service.accept(job.job_id, expected_commit_oid=candidate.candidate_commit_oid,
                            expected_review_epoch=candidate.claim_epoch)
        flow.service.run_once(job.job_id)
        assert flow.effects() == ['item', 'prepare']

    assert flow.job().state == 'succeeded'
    with flow.sessions() as db:
        package = db.get(SiteAiPackage, 1)
        assert (state(package) == "ready") and not package.runtime_paused
        assert (package.current_commit_oid == flow.initial) == (resolution == 'resume')
    assert flow.call().outcome == 'completed'
    assert flow.effects()[-1] == 'item'


def test_nested_failure_is_reported_after_outer_transaction_releases_locks(runtime_workflow):
    flow = runtime_workflow
    with pytest.raises(PackageCallFailed, match='nested admission evidence'):
        flow.call(nested=True)
    assert flow.effects() == ['item']
    assert 'nested admission evidence' in flow.job().runtime_error
    with flow.sessions() as db:
        assert db.get(SiteAiPackage, 1).runtime_paused
        assert (state(db.get(SiteAiPackage, 2)) == "ready")
        assert len(db.scalars(select(AuthoringWorkflow)).all()) == 1


def test_package_zero_periodic_failure_batches_then_repairs_and_publishes_in_place(runtime_workflow):
    flow = runtime_workflow
    with flow.sessions.begin() as db:
        db.get(ApexDomain, 1).site_ai_package_id = 0
        db.add(CrawlPlan(site_ai_package_id=0, apex_domain_id=1, task_name='refresh', interval_seconds=60,
                         next_run_at=datetime(2026, 1, 1, tzinfo=UTC)))
    runner = PeriodicTaskRunner(package_runtime=flow.runtime, leadership=HeldLeadership())
    with flow.sessions() as db:
        assert runner.run_next_due(db).status == 'failed'
    assert flow.effects() == ['item']
    with flow.sessions() as db:
        assert db.scalar(select(AuthoringWorkflow.id)) is None
        event = db.scalar(select(RuntimeFailureEvent))
        assert event.context['entry'] == 'periodic'
        assert db.get(ApexDomain, 1).status == ApexDomainStatus.ACTIVE
        assert db.get(ApexDomain, 2).status == ApexDomainStatus.ACTIVE
        assert (state(db.get(SiteAiPackage, 0)) == "ready")
    # Calls remain admitted while unknown failures accumulate.
    with pytest.raises(PackageCallFailed, match='observed 2'):
        flow.call(0)
    job = enqueue_due_package_zero_failures(flow.sessions, now=datetime.now(UTC) + timedelta(hours=1))
    assert job.target_package_id == 0 and job.operation == 'repair'
    assert json.loads(job.runtime_error)['event_count'] == 2
    flow.service.run_once(job.job_id)
    candidate = flow.job()
    assert candidate.state == 'awaiting_review'
    assert flow.effects() == ['item', 'item']
    assert flow.call(0) == CallDeferred("modifying")
    flow.service.accept(job.job_id, expected_commit_oid=candidate.candidate_commit_oid,
                        expected_review_epoch=candidate.claim_epoch)
    flow.service.run_once(job.job_id)
    assert flow.job().state == 'succeeded'
    assert flow.effects() == ['item', 'item', 'prepare']
    with flow.sessions() as db:
        package = db.get(SiteAiPackage, 0)
        assert (state(package) == "ready") and not package.runtime_paused
        assert package.current_commit_oid == candidate.candidate_commit_oid
        assert db.get(ApexDomain, 1).site_ai_package_id == 0
        assert len(db.scalars(select(SiteAiPackage)).all()) == 3
    assert flow.call(0).outcome == 'completed'


def test_refusal_keeps_diagnosis_visible_without_unpausing_failed_release(runtime_workflow):
    flow = runtime_workflow
    with pytest.raises(PackageCallFailed, match='observed 2'):
        flow.call()
    flow.generator.generate = lambda request: ControlEnvelope(action='refuse', reason='No verifiable repair is available.', bind_apexes=[])
    flow.service.run_once(flow.job().job_id)
    result = flow.job()
    assert result.state == 'failed'
    assert result.resolution == '模型拒绝生成：No verifiable repair is available.'
    assert flow.effects() == ['item']
    with flow.sessions() as db:
        package = db.get(SiteAiPackage, 1)
        assert package.runtime_paused and not (state(package) == "ready")
        assert not route(db.get(ApexDomain, 1)).binding_pending
