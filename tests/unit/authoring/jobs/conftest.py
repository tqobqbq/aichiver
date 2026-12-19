from __future__ import annotations
from tests.helpers.routing import state
from contextlib import contextmanager
from types import SimpleNamespace
from threading import Lock
import pytest
from tests.helpers.llm import workflow_executor
from sqlalchemy import JSON, create_engine, text
from sqlalchemy.orm import sessionmaker
from aichiver.db.models import (
    Base,
    ApexDomain,
    ApexBlacklistEntry,
    CrawlPlan,
    AuthoringWorkflow, LlmJob,
    LlmConversation,
    LlmConversationMessage,
    SiteAiPackage,
    SiteAiAuthoringPolicy,
)
from aichiver.packages.layout import PackageLayout
from aichiver.packages.frontend.storage import FrontendReleaseStorage
from aichiver.packages.source.exports import CommitExportStore
from aichiver.packages.source.repository import PackageRepository
from aichiver.packages.source.workspaces import CandidateWorkspaceStore
from aichiver.packages.contracts import PackageCallFailed, PackageDraining, ValidationReport
from aichiver.authoring.generation.terminal import ControlEnvelope, DiscoveryEnvelope
from aichiver.authoring.jobs import WorkflowService
from aichiver.authoring.store import AuthoringJobRepository

ROUTER = "def select(url, function_name, kwargs): return None\n"
LIFECYCLE = "def prepare(): pass\ndef trial(): pass\n"


class Runtime:
    """The PackageRuntime surface the workflow uses: drains and lifecycle calls."""

    def __init__(self, session_factory):
        self.session_factory = session_factory
        self.blocked = set()
        self.events = []
        self.validations = []
        self.prepares = []
        self.validation_failures = 0
        self.acknowledgement_lost = False
        self.prepare_failure = False
        self._lock = Lock()

    @contextmanager
    def drain(self, package_id, *, on_wait=None):
        with self._lock:
            if package_id in self.blocked:
                raise PackageDraining("package is already draining")
            self.blocked.add(package_id)
        try:
            with self.session_factory() as db:
                package = db.get(SiteAiPackage, package_id)
                self.events.append(
                    ("drain", package_id, None if package is None else state(package))
                )
            yield
        finally:
            with self._lock:
                self.blocked.remove(package_id)
                self.events.append(("release", package_id))

    def validate(self, snapshot, *, deadline_monotonic=None, cancellation=None):
        self.validations.append(snapshot)
        if self.validation_failures:
            self.validation_failures -= 1
            raise PackageCallFailed("ValueError", "candidate trial needs repair")
        return ValidationReport(0.01, {"db.execute": 1})

    def prepare(self, snapshot, *, before_commit=None, deadline_monotonic=None):
        self.prepares.append(snapshot)
        with self.session_factory() as db:
            db.execute(
                text("INSERT INTO lifecycle_effects (value) VALUES ('prepared')")
            )
            if self.prepare_failure:
                raise PackageCallFailed("ValueError", "prepare failed")
            if before_commit is not None:
                before_commit(db)
            db.commit()
        if self.acknowledgement_lost:
            raise ConnectionError("commit acknowledgement lost")


class Generator:
    @staticmethod
    def design_principles():
        return "test design principles"

    def __init__(self, session_factory, runtime):
        self.session_factory = session_factory
        self.runtime = runtime
        self.target = DiscoveryEnvelope(action="reuse", package_id=1, apex_id=None, reason="same site")
        self.requests = []
        self.discovery = []
        self.validations = []
        self.bind_apexes = ()
        self.submissions = []
        self.stop = False

    @contextmanager
    def generation_conversation(self, job, *, cancel_event=None):
        yield

    def select_target(self, job, *, deadline_monotonic=None, cancel_event=None, run_id=None):
        del run_id
        self.discovery.append((job.job_id, deadline_monotonic))
        return self.target

    def cancel(self, job_id):
        pass

    def record_validation(self, commit_oid, outcome, *, run_id=None):
        del run_id
        self.validations.append((commit_oid, outcome))

    def record_submission(self, commit_oid, submission):
        self.submissions.append((commit_oid, submission))

    def generate(self, request):
        with self.session_factory() as db:
            package = db.get(SiteAiPackage, request.job.target_package_id)
            assert state(package) == "modifying"
        if request.job.operation != "create":
            assert request.job.target_package_id in self.runtime.blocked
        self.requests.append(request)
        if self.stop:
            return ControlEnvelope(action="refuse", reason="No verifiable source is available.", bind_apexes=[])
        (request.workspace / "router.py").write_text(
            ROUTER + f"revision = {len(self.requests)}\n"
        )
        (request.workspace / "lifecycle.py").write_text(LIFECYCLE)
        (request.workspace / "SITE_NOTES.md").write_text("# Site notes\n")
        return ControlEnvelope(action="submit", reason="candidate is ready", bind_apexes=list(self.bind_apexes))


@pytest.fixture
def workflow(tmp_path, monkeypatch):
    # Workflow units use SQLite; PostgreSQL array storage is covered by the
    # fresh-schema/bootstrap integration tests.
    monkeypatch.setattr(SiteAiAuthoringPolicy.__table__.c.thresholds, "type", JSON())
    engine = create_engine(f"sqlite:///{tmp_path / 'database.sqlite'}")
    tables = [
        SiteAiPackage,
        ApexDomain,
    ApexBlacklistEntry,
        AuthoringWorkflow, LlmJob,
        LlmConversation,
        LlmConversationMessage,
        CrawlPlan,
        SiteAiAuthoringPolicy,
    ]
    Base.metadata.create_all(engine, tables=[model.__table__ for model in tables])
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE lifecycle_effects (value TEXT)"))
    sessions = sessionmaker(engine, expire_on_commit=False)
    default = tmp_path / "default"
    default.mkdir()
    (default / "router.py").write_text(ROUTER)
    (default / "lifecycle.py").write_text(LIFECYCLE)
    layout = PackageLayout(state_root=tmp_path / "state", default_package_root=default)
    layout.ensure_directories()
    repository = PackageRepository(layout)
    repository.ensure()
    workspaces = CandidateWorkspaceStore(layout)
    workspaces.prepare(job_id=0, source=default)
    initial = repository.commit_candidate(job_id=0, claim_epoch=1, base_commit=None)
    workspaces.discard_job(0)
    repository.delete_refs(ref for ref, _ in repository.job_claim_refs(0))
    repository.retain_revision(1, initial)
    with sessions() as db:
        db.add_all(
            [
                SiteAiPackage(id=0),
                SiteAiPackage(id=1, current_commit_oid=initial),
            ]
        )
        db.flush()
        db.add(ApexDomain(id=1, apex_hostname="example.com", site_ai_package_id=1))
        db.add(
            SiteAiAuthoringPolicy(
                id=1,
                success_weight=1,
                failure_weight=1,
                thresholds=[2, 4],
                global_notes_auto=False,
            )
        )
        db.commit()
    runtime = Runtime(sessions)
    generator = Generator(sessions, runtime)
    generator.executor = workflow_executor(tmp_path / "runs")
    generator.audit_root = tmp_path / "audit"
    service = WorkflowService(
        session_scope=sessions,
        package_runtime=runtime,
        candidate_validator=lambda job, snapshot, **options: runtime.validate(snapshot, **options),
        repository=repository,
        exports=CommitExportStore(layout, repository),
        workspaces=workspaces,
        frontend_storage=FrontendReleaseStorage(layout.frontend_releases),
        generator=generator,
    )

    def begin(repair=False):
        with sessions() as db:
            jobs = AuthoringJobRepository(db)
            job = jobs.begin_repair(1, 1) if repair else jobs.begin_apex_workflow(1)
            db.commit()
            return job

    def job(job_id):
        with sessions() as db:
            return AuthoringJobRepository(db).get_job(job_id)

    def wait_for_workers(timeout=5):
        with service._running_lock:
            threads = tuple(service._threads)
        for thread in threads:
            thread.join(timeout=timeout)
            assert not thread.is_alive(), "authoring worker did not finish"

    def reconcile():
        service.reconcile()
        wait_for_workers()

    yield SimpleNamespace(
        service=service,
        sessions=sessions,
        runtime=runtime,
        generator=generator,
        lifecycle=runtime,
        repository=repository,
        workspaces=workspaces,
        initial=initial,
        begin=begin,
        job=job,
        reconcile=reconcile,
        wait_for_workers=wait_for_workers,
    )
    service.close()
    engine.dispose()
