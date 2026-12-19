"""Small real PostgreSQL/worker check; no external requests or load test."""
from pathlib import Path
from threading import Event, Thread
import time

import pytest

from aichiver.authoring.submission_validation import CandidateValidationManager
from aichiver.authoring.testing import sandbox
from aichiver.config import Settings
from aichiver.db.enums import LlmJobPhase, LlmJobState, LlmOperation, LlmState
from aichiver.db.models import AuthoringWorkflow, LlmJob
from aichiver.packages.source.repository import PackageRepository
from aichiver.packages.source.workspaces import CandidateWorkspaceStore
from tests.helpers.preview_candidate import candidate
from aichiver.authoring.state import job_snapshot
from aichiver.packages.contracts import HostProcessingError, PackageCallFailed, PackageCallTimedOut, PackageCallCancelled


def test_validation_reuses_the_trial_snapshot_only_until_publication(tmp_path, snapshot_source):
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
            db.commit()
        settings = source.settings.model_copy(update={'site_ai_authoring_cgroup_root': str(cgroup),
                                                      'site_ai_snapshot_root': str(snapshot_source)})
        manager = CandidateValidationManager(root=tmp_path / 'previews', settings=settings, sessions=source.sessions)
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
            manager.close()
            manager = CandidateValidationManager(root=manager.root, settings=settings, sessions=source.sessions)
            assert manager.validate(job, snapshot).snapshot_id == report.snapshot_id
            assert source.sql('SELECT stage,setting FROM sample_state') == [{'stage': 1, 'setting': 0}]
            with source.sessions() as db:
                db.get(AuthoringWorkflow, 0).state = LlmState.PUBLISHING
                db.commit()
            manager._sweep()
            assert not entry.snapshot_path.exists()
            assert not manager._entries
        finally:
            manager.close()
            with source.sessions() as db:
                db.get(AuthoringWorkflow, 0).state = LlmState.CANCELLED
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
        manager = CandidateValidationManager(root=tmp_path / 'previews', settings=settings, sessions=source.sessions)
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
                assert not entry.retained
                assert not entry.snapshot_path.exists()
                assert manager._status(8, revision, epoch=1)['state'] == 'failed'
            assert source.sql('SELECT 1 AS alive') == [{'alive': 1}]
        finally:
            manager.close()
