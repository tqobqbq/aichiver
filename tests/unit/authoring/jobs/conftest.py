from __future__ import annotations
from tests.helpers.routing import route, state
from contextlib import contextmanager
from types import SimpleNamespace
from threading import Lock
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from aichiver.db.models import (
    Base,
    ApexDomain,
    ApexBlacklistEntry,
    CrawlPlan,
    LlmJob,
    SiteAiPackage,
    SiteAiAuthoringPolicy,
)
from aichiver.packages.layout import PackageLayout
from aichiver.packages.frontend.storage import FrontendReleaseStorage
from aichiver.packages.source.exports import CommitExportStore
from aichiver.packages.source.repository import PackageRepository
from aichiver.packages.source.workspaces import CandidateWorkspaceStore
from aichiver.packages.environment import _activate
from aichiver.packages.contracts import PackageDraining, ValidationReport
from aichiver.authoring.job_models import (
    Submission,
    GenerationRefused,
    TargetDecision,
    TargetKind,
)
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
            raise ValueError("candidate trial needs repair")
        return ValidationReport(0.01, {"db.execute": 1})

    def prepare(self, snapshot, *, activation, deadline_monotonic=None):
        self.prepares.append(snapshot)
        with self.session_factory() as db:
            db.execute(
                text("INSERT INTO lifecycle_effects (value) VALUES ('prepared')")
            )
            if self.prepare_failure:
                raise ValueError("prepare failed")
            _activate(db, snapshot, activation)
            db.commit()
        if self.acknowledgement_lost:
            raise ConnectionError("commit acknowledgement lost")


class Generator:
    def __init__(self, session_factory, runtime):
        self.session_factory = session_factory
        self.runtime = runtime
        self.target = TargetDecision(TargetKind.EXISTING, 1)
        self.requests = []
        self.discovery = []
        self.validations = []
        self.bind_apexes = ()
        self.stop = False

    @contextmanager
    def generation_conversation(self, job, *, cancel_event=None):
        yield

    def select_target(self, job, *, deadline_monotonic=None, cancel_event=None):
        self.discovery.append((job.job_id, deadline_monotonic))
        return self.target

    def cancel(self, job_id):
        pass

    def record_validation(self, commit_oid, outcome):
        self.validations.append((commit_oid, outcome))

    def generate(self, request):
        with self.session_factory() as db:
            package = db.get(SiteAiPackage, request.job.target_package_id)
            assert state(package) == "modifying"
        if request.job.operation != "create":
            assert request.job.target_package_id in self.runtime.blocked
        self.requests.append(request)
        if self.stop:
            return GenerationRefused("No verifiable source is available.")
        (request.workspace / "router.py").write_text(
            ROUTER + f"revision = {len(self.requests)}\n"
        )
        (request.workspace / "lifecycle.py").write_text(LIFECYCLE)
        (request.workspace / "SITE_NOTES.md").write_text("# Site notes\n")
        return Submission(self.bind_apexes)


@pytest.fixture
def workflow(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'database.sqlite'}")
    tables = [
        SiteAiPackage,
        ApexDomain,
    ApexBlacklistEntry,
        LlmJob,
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
    workspaces.prepare(job_id=0, claim_epoch=1, source=default)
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
                thresholds="2,4",
                global_notes_auto=False,
            )
        )
        db.commit()
    runtime = Runtime(sessions)
    generator = Generator(sessions, runtime)
    service = WorkflowService(
        session_scope=sessions,
        package_runtime=runtime,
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

    def wait_for_workers():
        with service._running_lock:
            threads = tuple(service._threads)
        for thread in threads:
            thread.join(timeout=5)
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
