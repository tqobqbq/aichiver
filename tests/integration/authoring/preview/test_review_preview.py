"""Small real PostgreSQL/worker/browser check; no external requests or load test."""
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
import time

import httpx
from playwright.sync_api import expect, sync_playwright
import pytest
import uvicorn

from aichiver.api.app import create_app
from aichiver.api.packages.dependencies import console_service
from aichiver.authoring.review_preview import CandidatePreviewManager, preview_base
from aichiver.authoring.testing import sandbox, _free_port
from aichiver.config import Settings
from aichiver.db.enums import LlmJobPhase, LlmJobState, LlmOperation, LlmState
from aichiver.db.models import AuthoringWorkflow, LlmJob, LlmSchedulerState
from aichiver.packages.source.repository import PackageRepository
from aichiver.packages.source.workspaces import CandidateWorkspaceStore
from tests.helpers.preview_candidate import candidate
from aichiver.authoring.state import job_snapshot
from aichiver.packages.contracts import HostProcessingError, PackageCallFailed, PackageCallTimedOut, PackageCallCancelled


@contextmanager
def server(app):
    port = _free_port()
    instance = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, log_level='warning'))
    thread = Thread(target=instance.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not instance.started:
            assert thread.is_alive() and time.monotonic() < deadline
            time.sleep(.02)
        yield f'http://127.0.0.1:{port}'
    finally:
        instance.should_exit = True
        thread.join(timeout=10)


def test_review_retains_trial_and_frontend_writes_only_in_the_copy(tmp_path, snapshot_source):
    cgroup = Path(Settings(_env_file='.env.local').site_ai_authoring_cgroup_root)
    if not cgroup.exists():
        pytest.skip('review worker requires the configured delegated cgroup')
    root = candidate(tmp_path / 'candidate')
    (root / 'lifecycle.py').write_text('''from site_package_sdk import db, archive
def prepare():
    db.execute("CREATE TABLE IF NOT EXISTS sample_state(id integer PRIMARY KEY, stage integer, setting integer, artifact bigint)")
    db.execute("CREATE TABLE IF NOT EXISTS lifecycle_calls(phase text)")
    db.execute("INSERT INTO lifecycle_calls VALUES ('prepare')")
def trial():
    db.execute("INSERT INTO lifecycle_calls VALUES ('trial')")
    identity = db.scalar("SELECT artifact FROM sample_state WHERE id=1")
    assert archive.read_artifact(identity) == b"snapshot evidence"
    db.execute("UPDATE sample_state SET stage=2,setting=3 WHERE id=1")
''')
    with (root / 'frontend.py').open('a') as stream:
        stream.write('''
def seed(*, payload):
    from site_package_sdk import archive
    identity = archive.store_artifact(b"snapshot evidence")
    db.execute("INSERT INTO sample_state VALUES(1,1,0,:id)", {"id":identity})
    return {"seeded":True}
''')
    frontend = root / 'frontend.py'
    frontend.write_text(frontend.read_text().replace(
        'SELECT stage,setting FROM sample_state WHERE id=1',
        "SELECT stage,setting,(SELECT current_commit_oid FROM site_ai_packages WHERE id=1) AS revision,"
        "(SELECT count(*) FROM llm_jobs WHERE id=2) AS llm_history,"
        "(SELECT registered_tail FROM llm_scheduler_state WHERE id=1) AS tail,"
        "(SELECT count(*) FROM authoring_workflows WHERE id=2) AS workflow_history,"
        "(SELECT count(*) FROM lifecycle_calls WHERE phase='prepare') AS prepares,"
        "(SELECT count(*) FROM lifecycle_calls WHERE phase='trial') AS trials FROM sample_state WHERE id=1"))
    with sandbox(candidate=root, package_id=1, apexes={1: 'example.com'}, data_root=snapshot_source) as source:
        repository = PackageRepository(source.layout)
        # A repair on top of a real release. The snapshot also contains candidates/0/work.
        (source.layout.candidate_workspace(0) / "SITE_NOTES.md").write_text("updated repair notes")
        commit = repository.commit_candidate(job_id=0, claim_epoch=3, base_commit=source.snapshot.revision)
        assert commit != source.snapshot.revision
        snapshot = source.reader._exports.materialize(package_id=1, commit_oid=commit)
        source.call('frontend', 'seed', {'payload': {}})
        source.sql('DELETE FROM lifecycle_calls')
        with source.sessions() as db:
            db.add(AuthoringWorkflow(id=0, conversation_id=1, state=LlmState.VALIDATING,
                          operation=LlmOperation.REPAIR, target_package_id=1,
                          candidate_commit_oid=commit, claim_epoch=3))
            db.add(AuthoringWorkflow(id=2, conversation_id=1, state=LlmState.SUCCEEDED,
                                     operation=LlmOperation.REPAIR, target_package_id=1))
            db.add(LlmJob(id=2, workflow_id=2, phase=LlmJobPhase.AUTHORING, state=LlmJobState.SUCCEEDED))
            db.get(LlmSchedulerState, 1).registered_tail = 2
            db.commit()
        settings = source.settings.model_copy(update={'site_ai_authoring_cgroup_root': str(cgroup),
                                                      'site_ai_snapshot_root': str(snapshot_source)})
        manager = CandidatePreviewManager(root=tmp_path / 'previews', settings=settings, sessions=source.sessions)
        app = create_app(settings=Settings(_env_file=None, enforce_write_origin=False))
        app.state.resources = SimpleNamespace(candidate_previews=manager, session_factory=source.sessions)
        service = SimpleNamespace(_require_candidate=lambda db, *_: db.get(AuthoringWorkflow, 0),
                                  _candidate_source=lambda *_: root)
        app.dependency_overrides[console_service] = lambda: service
        try:
            with source.sessions() as db:
                job = job_snapshot(db.get(AuthoringWorkflow, 0))
            report = manager.validate(job, snapshot, deadline_monotonic=time.monotonic() + 60)
            entry = manager._entries[0]
            assert report.error is None and report.snapshot_id == entry.snapshot_path.name
            assert report.validation_scope == 'snapshot_lifecycle_commit'
            assert entry.process is None and entry.resources is None
            assert entry.snapshot_path.exists()
            # A workflow retry after durable validation also reuses the completed result.
            assert manager.validate(job, snapshot).snapshot_id == report.snapshot_id
            manager._sweep()  # Validation is a current state, too.
            assert entry.retained
            with source.sessions() as db:
                db.get(AuthoringWorkflow, 0).state = LlmState.AWAITING_REVIEW
                db.commit()
            with server(app) as address, httpx.Client(base_url=address, trust_env=False, timeout=20) as client:
                api = '/api/site-ai/jobs/0/candidate/preview'
                assert client.post(api, json={'candidate_commit_oid': commit, 'expected_review_epoch': 3}).status_code == 202
                deadline = time.monotonic() + 60
                while True:
                    status = client.get(api, params={'candidate_commit_oid': commit}).json()
                    if status['state'] not in {'validating', 'opening'}:
                        break
                    assert time.monotonic() < deadline, status
                    time.sleep(.2)
                assert status['state'] == 'ready', status
                assert status['trial']['status'] == 'ok'
                assert status['trial']['snapshot_id'] == report.snapshot_id
                assert status['trial']['stages']['trial']['archive.read_artifact'] == 1
                assert status['snapshot']['backend'] == 'btrfs'
                assert status['snapshot']['exclusive_bytes'] < status['snapshot']['referenced_bytes']
                assert 'upstream' not in status
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(headless=True, args=['--no-sandbox'])
                    page = browser.new_page()
                    errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    response = page.goto(address + preview_base(0, commit))
                    assert 'sandbox allow-scripts' in response.headers['content-security-policy']
                    expect(page.locator('#setting')).to_have_text('3')
                    page.locator('#save').click()
                    expect(page.locator('#setting')).to_have_text('7')
                    page.reload()
                    expect(page.locator('#setting')).to_have_text('7')
                    assert errors == []
                    browser.close()
                assert source.sql('SELECT stage,setting FROM sample_state') == [{'stage': 1, 'setting': 0}]
                def readback():
                    state = client.get(preview_base(0, commit) + '_read/state')
                    assert state.status_code == 200, state.text
                    return state.json()

                def reopen():
                    result = client.post(api, json={'candidate_commit_oid': commit, 'expected_review_epoch': 3})
                    assert result.status_code == 202, result.text
                    until = time.monotonic() + 60
                    while True:
                        value = client.get(api, params={'candidate_commit_oid': commit}).json()
                        if value['state'] != 'opening':
                            assert value['state'] == 'ready', value
                            return value
                        assert time.monotonic() < until
                        time.sleep(.1)

                expected = {'stage': 2, 'setting': 7, 'prepares': 1, 'trials': 1,
                            'revision': commit, 'llm_history': 1, 'tail': 2, 'workflow_history': 1}
                assert readback() == expected
                stopped = client.delete(api, params={'candidate_commit_oid': commit})
                assert stopped.status_code == 200 and stopped.json()['state'] == 'validated'
                assert client.get(preview_base(0, commit)).status_code == 409
                assert entry.resources is None and entry.process is None
                assert entry.snapshot_path.exists()
                assert reopen()['snapshot_id'] == report.snapshot_id
                assert readback() == expected

                # Idle only retires processes; it preserves interactive writes as well as trial.
                entry.touched = time.monotonic() - 3600
                manager._sweep()
                assert entry.process is None and entry.retained
                reopen()
                assert readback() == expected

                # Kill the worker and its children, then simulate a service restart.
                entry.process.kill()
                entry.process.wait(timeout=5)
                manager._closed.set()
                manager._janitor.join()
                recovered = CandidatePreviewManager(root=manager.root, settings=settings, sessions=source.sessions)
                manager = recovered
                app.state.resources.candidate_previews = recovered
                assert recovered.status(0, commit)['state'] == 'validated'
                assert entry.snapshot_path.exists()
                assert reopen()['snapshot_id'] == report.snapshot_id
                assert readback() == expected

                # Explicit revalidation alone gets a fresh branch, discarding interactive changes.
                result = client.post(api, json={'candidate_commit_oid': commit, 'expected_review_epoch': 3,
                                               'revalidate': True})
                assert result.status_code == 202
                until = time.monotonic() + 60
                while True:
                    value = client.get(api, params={'candidate_commit_oid': commit}).json()
                    if value['state'] not in {'opening', 'validating', 'validated'}:
                        assert value['state'] == 'ready', value
                        break
                    assert time.monotonic() < until
                    time.sleep(.1)
                assert value['snapshot_id'] != report.snapshot_id
                assert value['validation_origin'] == 'revalidation'
                assert not entry.snapshot_path.exists()
                assert readback() == {**expected, 'setting': 3}
                branch = recovered._entries[0].snapshot_path
                with source.sessions() as db:
                    db.get(AuthoringWorkflow, 0).state = LlmState.REJECTED
                    db.commit()
                recovered._sweep()
                assert not branch.exists()
                status_path = entry.root / 'status.json'
                discarded_at = status_path.stat().st_mtime_ns
                recovered._recover()
                assert status_path.stat().st_mtime_ns == discarded_at
                assert client.get(preview_base(0, commit)).status_code == 409
                assert source.sql('SELECT stage,setting FROM sample_state') == [{'stage': 1, 'setting': 0}]
        finally:
            manager.close()
            with source.sessions() as db:
                db.get(AuthoringWorkflow, 0).state = LlmState.REJECTED
                db.commit()
            manager._sweep()


@pytest.mark.parametrize('failure_kind', ['structure', 'imports', 'trial', 'timeout', 'cancelled', 'host'])
def test_failed_validation_preserves_diagnostics_without_a_resumable_branch(tmp_path, snapshot_source, failure_kind):
    cgroup = Path(Settings(_env_file='.env.local').site_ai_authoring_cgroup_root)
    if not cgroup.exists():
        pytest.skip('requires the configured delegated cgroup')
    root = candidate(tmp_path / 'candidate')
    with sandbox(candidate=root, package_id=1, apexes={1: 'example.com'}, data_root=snapshot_source) as source:
        root = CandidateWorkspaceStore(source.layout).prepare(job_id=8, source=source.snapshot.source)
        (root / 'lifecycle.py').write_text('def prepare(): pass\ndef trial(): pass\n')
        if failure_kind == 'structure':
            (root / 'router.py').unlink()
        elif failure_kind == 'imports':
            (root / 'periodic.py').write_text('raise ValueError("broken optional import")\n')
        elif failure_kind == 'trial':
            (root / 'lifecycle.py').write_text('def prepare(): pass\ndef trial(): raise ValueError("trial fault")\n')
        elif failure_kind in {'timeout', 'cancelled'}:
            (root / 'lifecycle.py').write_text('import time\ndef prepare(): pass\ndef trial(): time.sleep(60)\n')
        revision = PackageRepository(source.layout).commit_candidate(job_id=8, claim_epoch=1,
                                                                   base_commit=source.snapshot.revision)
        snapshot = source.reader._exports.materialize(package_id=1, commit_oid=revision)
        with source.sessions() as db:
            db.add(AuthoringWorkflow(id=8, conversation_id=1, state=LlmState.VALIDATING,
                operation=LlmOperation.REPAIR, target_package_id=1, candidate_commit_oid=revision, claim_epoch=1))
            db.commit()
            job = job_snapshot(db.get(AuthoringWorkflow, 8))
        settings = source.settings.model_copy(update={'site_ai_authoring_cgroup_root': str(cgroup),
            'site_ai_snapshot_root': '' if failure_kind == 'host' else str(snapshot_source)})
        manager = CandidatePreviewManager(root=tmp_path / 'previews', settings=settings, sessions=source.sessions)
        event = Event()
        if failure_kind == 'cancelled':
            def cancel():
                time.sleep(2)
                event.set()
            Thread(target=cancel, daemon=True).start()
        expected = {'timeout': PackageCallTimedOut, 'cancelled': PackageCallCancelled,
                    'host': HostProcessingError}.get(failure_kind, PackageCallFailed)
        try:
            with pytest.raises(expected) as failed:
                manager.validate(job, snapshot, cancellation=event,
                    deadline_monotonic=time.monotonic() + (2 if failure_kind == 'timeout' else 30))
            if failure_kind in {'structure', 'imports', 'trial'}:
                assert failed.value.validation_report.phase == failure_kind
                assert failed.value.validation_report.error is not None
            entry = manager._entries.get(8)
            if entry is not None:
                manager.status(8, revision)
                assert not entry.retained
                assert not entry.snapshot_path.exists()
                assert manager.status(8, revision)['state'] == 'failed'
                with pytest.raises(Exception, match='explicitly revalidate'):
                    manager.start(job_id=8, commit=revision, epoch=1, package_id=1, apexes={})
            assert source.sql('SELECT 1 AS alive') == [{'alive': 1}]
        finally:
            manager.close()
