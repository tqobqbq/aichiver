from __future__ import annotations
from contextlib import contextmanager
from types import SimpleNamespace
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from aichiver.db.models import (
    Base,
    ApexDomain,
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
from aichiver.authoring.job_models import (
    GenerationDisposition,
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

    @contextmanager
    def drain(self, package_id):
        assert package_id not in self.blocked, "nested package drain"
        with self.session_factory() as db:
            package = db.get(SiteAiPackage, package_id)
            self.events.append(
                ("drain", package_id, None if package is None else package.is_active)
            )
        self.blocked.add(package_id)
        try:
            yield
        finally:
            self.blocked.remove(package_id)
            self.events.append(("release", package_id))

    def validate(self, snapshot, *, deadline_monotonic=None, cancellation=None):
        self.validations.append(snapshot)
        if self.validation_failures:
            self.validation_failures -= 1
            raise ValueError("candidate trial needs repair")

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
        self.stop = False

    @contextmanager
    def generation_conversation(self, job, *, cancel_event=None):
        yield

    def select_target(self, job, *, deadline_monotonic=None, cancel_event=None):
        self.discovery.append((job.job_id, deadline_monotonic))
        return self.target

    def cancel(self, job_id):
        pass

    def generate(self, request):
        with self.session_factory() as db:
            package = db.get(SiteAiPackage, request.job.target_package_id)
            assert package.is_active is False
        if request.job.operation != "create":
            assert request.job.target_package_id in self.runtime.blocked
        self.requests.append(request)
        if self.stop:
            return GenerationDisposition.STOP
        (request.workspace / "router.py").write_text(
            ROUTER + f"revision = {len(self.requests)}\n"
        )
        (request.workspace / "lifecycle.py").write_text(LIFECYCLE)
        return GenerationDisposition.READY


@pytest.fixture
def workflow(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'database.sqlite'}")
    tables = [
        SiteAiPackage,
        ApexDomain,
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
                SiteAiPackage(id=0, is_active=True),
                SiteAiPackage(id=1, is_active=True, current_commit_oid=initial),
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
    )
    service.close()
    engine.dispose()
