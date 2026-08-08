from __future__ import annotations

import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Thread, current_thread

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import webarchiver.site_ai.workflow_runner as workflow_runner_module
from webarchiver.db.models import ApexDomain, Base, LlmJob, SiteAiPackage
from webarchiver.route_packages.gates import (
    ExecutionGateQuarantine,
    InProcessGateBackend,
)
from webarchiver.site_ai.candidate_store import (
    CandidateScope,
    CandidateStore,
    CandidateStoreError,
)
from webarchiver.site_ai.console_service import SiteAiConsoleService
from webarchiver.site_ai.db_broker import CommitOutcomeUnknown
from webarchiver.site_ai.lifecycle_executor import InvocationContext
from webarchiver.site_ai.package_asset_lock import package_asset_lock
from webarchiver.site_ai.package_layout import PackageLayout
from webarchiver.site_ai.package_releases import PackageReleaseStore
from webarchiver.site_ai.package_releases import PackageReleaseError
from webarchiver.site_ai.package_repository import PackageRepository
from webarchiver.site_ai.package_tree import PackageTree, PackageTreeEntry
from webarchiver.site_ai.workflow_runner import (
    ActivationRuntime,
    CoordinationCommitOutcomeUnknown,
    GenerationDisposition,
    GenerationRequest,
    PublicationOutcomeUnknown,
    PublicationRetry,
    RepeatedValidationFailure,
    ReconcileCycleReport,
    ReconcileReport,
    StorageReconcileReport,
    TargetDecision,
    TargetKind,
    ValidationRuntime,
    WorkflowReconciler,
    WorkflowRunner,
)
from webarchiver.site_ai.workflow_state import (
    ClaimToken,
    PACKAGE_ACTIVE,
    PACKAGE_UPDATING,
    STATE_ACTIVATED,
    STATE_AWAITING_REVIEW,
    STATE_PUBLISHING,
    WorkflowConflict,
    WorkflowNotFound,
)
from webarchiver.site_ai.workflow_store import WorkflowStore

NOW = datetime(2026, 8, 4, tzinfo=UTC)
LIMITS = {
    "validation": {"wall_seconds": 10},
    "runtime": {"wall_seconds": 10},
}


class Generator:
    def __init__(self) -> None:
        self.requests: list[GenerationRequest] = []

    def select_target(self, _job) -> TargetDecision:
        return TargetDecision(TargetKind.CREATE)

    def generate(self, request: GenerationRequest) -> GenerationDisposition:
        self.requests.append(request)
        request.workspace.joinpath("router.py").write_text(
            "def run(ctx, request):\n    return None\n",
            encoding="utf-8",
        )
        request.workspace.joinpath("lifecycle.py").write_text(
            "LIMITS = {'validation': {}, 'runtime': {}}\n"
            "def prepare(ctx):\n    pass\n"
            "def trial(ctx):\n    pass\n",
            encoding="utf-8",
        )
        return GenerationDisposition.READY


class Invocation:
    def __init__(self, supervisor: Supervisor) -> None:
        self.supervisor = supervisor

    def load(self) -> object:
        return object()

    def invoke(self, _loaded: object, hook: str, _ctx: object) -> object:
        self.supervisor.hooks.append(hook)
        if (
            hook == "prepare"
            and self.supervisor.fail_prepare_number
            == self.supervisor.hooks.count("prepare")
        ):
            raise ValueError("formal prepare failed")
        return None

    def close_ingress(self) -> None:
        pass

    def terminate_and_wait(self) -> None:
        pass

    def assert_settled(self) -> None:
        pass


class Supervisor:
    def __init__(self, *, fail_prepare_number: int | None = None) -> None:
        self.fail_prepare_number = fail_prepare_number
        self.hooks: list[str] = []

    def start(self, **_kwargs) -> Invocation:
        return Invocation(self)


class Transaction:
    def __init__(self, session, *, commit_mode: str = "normal") -> None:
        self.session = session
        self.commit_mode = commit_mode

    def rollback(self) -> None:
        self.session.rollback()

    def commit(self) -> None:
        if self.commit_mode == "before":
            raise CommitOutcomeUnknown("commit request failed")
        self.session.commit()
        if self.commit_mode == "after":
            raise CommitOutcomeUnknown("commit reply was lost")


class CommitModes:
    def __init__(self) -> None:
        self.values: list[str] = []

    def next(self) -> str:
        return self.values.pop(0) if self.values else "normal"


@pytest.fixture
def harness(tmp_path: Path):
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _foreign_keys(connection, _record) -> None:
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    with maker() as db:
        db.add(SiteAiPackage(id=0, status=PACKAGE_ACTIVE))
        db.commit()
        apex = ApexDomain(
            apex_hostname="example.com",
            site_ai_package_id=0,
            pending_site_ai_package_id=None,
            site_ai_package_waiting=False,
        )
        db.add(apex)
        db.commit()
        apex_id = apex.id

    @contextmanager
    def sessions():
        with maker() as session:
            yield session

    @contextmanager
    def validation_transactions(_limits):
        with maker() as session:
            transaction = Transaction(session)
            try:
                yield transaction
            finally:
                session.rollback()

    commit_modes = CommitModes()

    @contextmanager
    def activation_transactions(_limits, _package_id):
        with maker() as session:
            yield Transaction(session, commit_mode=commit_modes.next())

    def context_factory(**_kwargs):
        return InvocationContext(value=object(), close=lambda: None)

    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=project,
    )
    repository = PackageRepository(layout)
    repository.ensure()
    releases = PackageReleaseStore(layout, repository)
    candidates = CandidateStore(layout.candidates)
    gate = InProcessGateBackend()
    quarantine = ExecutionGateQuarantine()
    generator = Generator()
    supervisor = Supervisor()

    def build_runner(
        *,
        active_supervisor: Supervisor | None = None,
        active_generator: Generator | None = None,
        prepare_policy: str = "retry",
        limits_provider=lambda: LIMITS,
        claim_ttl: timedelta = timedelta(minutes=5),
        claim_renew_interval: timedelta | None = None,
        owner: str = "runner-1",
        active_clock=lambda: NOW,
    ) -> WorkflowRunner:
        selected = active_supervisor or supervisor
        return WorkflowRunner(
            session_scope=sessions,
            candidate_store=candidates,
            repository=repository,
            release_store=releases,
            generator=active_generator or generator,
            validation=ValidationRuntime(
                global_limits=limits_provider,
                gate_backend=gate,
                quarantine=quarantine,
                transaction_scope=validation_transactions,
                context_factory=context_factory,
                supervisor=selected,
                store_factory=lambda transaction: WorkflowStore(transaction.session),
                failure_policy=lambda _error: "revise",
            ),
            activation=ActivationRuntime(
                gate_backend=gate,
                quarantine=quarantine,
                transaction_scope=activation_transactions,
                context_factory=context_factory,
                supervisor=selected,
                store_factory=lambda transaction: WorkflowStore(transaction.session),
                failure_policy=lambda _error: prepare_policy,
            ),
            owner=owner,
            clock=active_clock,
            claim_ttl=claim_ttl,
            claim_renew_interval=claim_renew_interval,
        )

    yield {
        "sessions": sessions,
        "apex_id": apex_id,
        "repository": repository,
        "releases": releases,
        "candidates": candidates,
        "generator": generator,
        "supervisor": supervisor,
        "commit_modes": commit_modes,
        "build_runner": build_runner,
    }
    engine.dispose()


def _open_job(harness) -> int:
    with harness["sessions"]() as db:
        job = WorkflowStore(db).begin_apex_workflow(harness["apex_id"])
        db.commit()
        return job.job_id


@pytest.mark.parametrize(
    ("activation_change", "message"),
    [
        ({"gate_backend": InProcessGateBackend()}, "share one gate backend"),
        ({"quarantine": ExecutionGateQuarantine()}, "share one quarantine"),
    ],
)
def test_runner_rejects_split_execution_boundary(
    harness,
    activation_change,
    message,
) -> None:
    runner = harness["build_runner"]()

    with pytest.raises(ValueError, match=message):
        WorkflowRunner(
            session_scope=runner.session_scope,
            candidate_store=runner.candidates,
            repository=runner.repository,
            release_store=runner.releases,
            generator=runner.generator,
            validation=runner.validation,
            activation=replace(runner.activation, **activation_change),
            owner="misconfigured-runner",
        )


def _snapshot(harness, job_id: int):
    with harness["sessions"]() as db:
        return WorkflowStore(db).get_job(job_id)


def _seed_active_package(harness, package_id: int = 1) -> str:
    source = harness["repository"].layout.state_root / f"seed-{package_id}"
    source.mkdir()
    source.joinpath("router.py").write_text(
        "def run(ctx, request):\n    return None\n",
        encoding="utf-8",
    )
    source.joinpath("lifecycle.py").write_text(
        "LIMITS = {'validation': {}, 'runtime': {}}\n"
        "def prepare(ctx):\n    pass\n"
        "def trial(ctx):\n    pass\n",
        encoding="utf-8",
    )
    tree = PackageTree.capture(source)
    prepared = harness["repository"].prepare_accepted(
        package_id=package_id,
        job_id=f"seed-{package_id}",
        candidate=tree,
        expected_digest=tree.digest,
        is_new_package=True,
    )
    harness["repository"].advance_accepted(prepared)
    release = harness["releases"].materialize_prepared(prepared)
    harness["releases"].activate(release, expected_current=None)
    harness["repository"].delete_job_refs(package_id, f"seed-{package_id}")
    with harness["sessions"]() as db:
        db.add(SiteAiPackage(id=package_id, status=PACKAGE_ACTIVE))
        apex = db.get(ApexDomain, harness["apex_id"])
        apex.site_ai_package_id = package_id
        db.commit()
    return prepared.commit_oid


def _seed_orphan_package_assets(harness, package_id: int):
    tree = PackageTree.from_entries(
        (
            PackageTreeEntry(
                "router.py",
                0o100644,
                b"def run(ctx, request):\n    return None\n",
            ),
            PackageTreeEntry(
                "lifecycle.py",
                0o100644,
                b"LIMITS = {'validation': {}, 'runtime': {}}\n"
                b"def prepare(ctx):\n    pass\n"
                b"def trial(ctx):\n    pass\n",
            ),
        )
    )
    prepared = harness["repository"].prepare_accepted(
        package_id=package_id,
        job_id=f"orphan-{package_id}",
        candidate=tree,
        expected_digest=tree.digest,
        is_new_package=True,
    )
    release = harness["releases"].materialize_prepared(prepared)
    harness["repository"].advance_accepted(prepared)
    harness["releases"].activate(release, expected_current=None)
    harness["repository"].delete_job_refs(
        package_id,
        f"orphan-{package_id}",
    )
    return prepared, release


def _observe_reconcile_asset_lock(
    monkeypatch: pytest.MonkeyPatch,
    package_id: int,
) -> Event:
    attempted = Event()
    real_package_asset_lock = workflow_runner_module.package_asset_lock

    @contextmanager
    def observed_package_asset_lock(layout, observed_package_id):
        if observed_package_id == package_id:
            attempted.set()
        with real_package_asset_lock(layout, observed_package_id) as lease:
            yield lease

    monkeypatch.setattr(
        workflow_runner_module,
        "package_asset_lock",
        observed_package_asset_lock,
    )
    return attempted


def test_repair_can_be_canceled_immediately_after_creation(harness) -> None:
    accepted = _seed_active_package(harness)
    runner = harness["build_runner"]()
    console = SiteAiConsoleService(
        layout=harness["repository"].layout,
        repository=harness["repository"],
        releases=harness["releases"],
        candidates=harness["candidates"],
        command_provider=lambda: runner,
    )
    with harness["sessions"]() as db:
        receipt = console.start_job(
            db,
            apex_domain_id=harness["apex_id"],
            operation="repair",
            target_package_id=1,
            instruction="repair it",
        )
    job_id = int(receipt["job_id"])
    assert harness["repository"].publishing_base(1, str(job_id)) == accepted

    runner.cancel(job_id)
    runner.run_once(job_id)

    with pytest.raises(WorkflowNotFound):
        _snapshot(harness, job_id)
    with harness["sessions"]() as db:
        apex = db.get(ApexDomain, harness["apex_id"])
        assert apex.site_ai_package_id == 1
        assert apex.pending_site_ai_package_id is None
        assert apex.site_ai_package_waiting is False
        assert db.get(SiteAiPackage, 1).status == PACKAGE_UPDATING


def test_storage_reconciler_removes_unadvanced_release_from_canceled_repair(
    harness,
) -> None:
    accepted = _seed_active_package(harness)
    runner = harness["build_runner"]()
    console = SiteAiConsoleService(
        layout=harness["repository"].layout,
        repository=harness["repository"],
        releases=harness["releases"],
        candidates=harness["candidates"],
        command_provider=lambda: runner,
    )
    with harness["sessions"]() as db:
        receipt = console.start_job(
            db,
            apex_domain_id=harness["apex_id"],
            operation="repair",
            target_package_id=1,
            instruction="repair it",
        )
    job_id = int(receipt["job_id"])
    base_tree = harness["repository"].tree_for_commit(accepted)
    changed = PackageTree.from_entries(
        (*base_tree.entries, PackageTreeEntry("unadvanced.txt", 0o100644, b"B"))
    )
    prepared = harness["repository"].prepare_accepted(
        package_id=1,
        job_id=str(job_id),
        candidate=changed,
        expected_digest=changed.digest,
        is_new_package=False,
    )
    orphan = harness["releases"].materialize_prepared(prepared)

    runner.cancel(job_id)
    runner.run_once(job_id)

    assert orphan.root.is_dir()
    assert harness["repository"].accepted_commit(1) == accepted
    assert harness["releases"].pointer_commit(1) == accepted
    report = runner.reconcile_storage()

    assert (1, prepared.commit_oid) in report.removed_orphan_releases
    assert not orphan.root.exists()
    assert harness["releases"].pointer_commit(1) == accepted
    with harness["sessions"]() as db:
        assert db.get(SiteAiPackage, 1).status == PACKAGE_UPDATING


def test_existing_selection_refreshes_a_stale_pre_cas_base(harness) -> None:
    accepted_a = _seed_active_package(harness)
    job_id = _open_job(harness)
    assert harness["repository"].retain_publication_base(1, str(job_id)) == accepted_a

    tree_a = harness["repository"].tree_for_commit(accepted_a)
    tree_b = PackageTree.from_entries(
        (*tree_a.entries, PackageTreeEntry("new-layout.txt", 0o100644, b"B"))
    )
    harness["repository"].retain_publication_base(1, "other-writer")
    prepared_b = harness["repository"].prepare_accepted(
        package_id=1,
        job_id="other-writer",
        candidate=tree_b,
        expected_digest=tree_b.digest,
        is_new_package=False,
    )
    release_b = harness["releases"].materialize_prepared(prepared_b)
    harness["repository"].advance_accepted(prepared_b)
    harness["releases"].activate(release_b, expected_current=accepted_a)
    harness["repository"].delete_job_refs(1, "other-writer")

    class ExistingGenerator(Generator):
        def select_target(self, _job) -> TargetDecision:
            return TargetDecision(TargetKind.EXISTING, 1)

    runner = harness["build_runner"](active_generator=ExistingGenerator())
    runner.run_once(job_id)

    assert _snapshot(harness, job_id).state == STATE_AWAITING_REVIEW
    assert harness["repository"].publishing_base(1, str(job_id)) == (
        prepared_b.commit_oid
    )


def test_only_accept_creates_git_and_activation_switches_binding(harness) -> None:
    runner = harness["build_runner"]()
    job_id = _open_job(harness)

    runner.run_once(job_id)
    reviewed = _snapshot(harness, job_id)

    assert reviewed.state == STATE_AWAITING_REVIEW
    assert harness["repository"].accepted_commit(reviewed.target_package_id) is None
    assert (
        harness["repository"].publishing_candidate(
            reviewed.target_package_id,
            str(job_id),
        )
        is None
    )
    with harness["sessions"]() as db:
        apex = db.get(ApexDomain, harness["apex_id"])
        assert apex.site_ai_package_id == 0

    runner.accept(
        job_id,
        expected_digest=reviewed.candidate_digest,
        expected_review_epoch=reviewed.claim_epoch,
    )
    assert _snapshot(harness, job_id).state == STATE_PUBLISHING
    runner.run_once(job_id)

    with harness["sessions"]() as db:
        apex = db.get(ApexDomain, harness["apex_id"])
        assert apex.site_ai_package_id == reviewed.target_package_id
        assert apex.pending_site_ai_package_id is None
        assert apex.site_ai_package_waiting is False
        assert (
            db.get(SiteAiPackage, reviewed.target_package_id).status == PACKAGE_ACTIVE
        )
        with pytest.raises(WorkflowNotFound):
            WorkflowStore(db).get_job(job_id)
    accepted = harness["repository"].accepted_commit(reviewed.target_package_id)
    assert accepted is not None
    assert (
        harness["releases"].current(reviewed.target_package_id).commit_oid == accepted
    )
    assert harness["supervisor"].hooks == ["prepare", "trial", "prepare"]


def test_same_digest_new_review_epoch_rejects_stale_accept(harness) -> None:
    runner = harness["build_runner"]()
    job_id = _open_job(harness)
    runner.run_once(job_id)
    first = _snapshot(harness, job_id)

    runner.modify(
        job_id,
        instruction="reconsider the same implementation",
        expected_digest=first.candidate_digest,
        expected_review_epoch=first.claim_epoch,
    )
    runner.run_once(job_id)
    second = _snapshot(harness, job_id)

    assert second.candidate_digest == first.candidate_digest
    assert second.claim_epoch > first.claim_epoch
    with pytest.raises(WorkflowConflict):
        runner.accept(
            job_id,
            expected_digest=first.candidate_digest,
            expected_review_epoch=first.claim_epoch,
        )

    runner.accept(
        job_id,
        expected_digest=second.candidate_digest,
        expected_review_epoch=second.claim_epoch,
    )
    assert _snapshot(harness, job_id).state == STATE_PUBLISHING


def test_deleted_created_package_id_is_never_reused(harness) -> None:
    runner = harness["build_runner"]()
    first_job = _open_job(harness)
    runner.run_once(first_job)
    first_review = _snapshot(harness, first_job)
    first_package = first_review.target_package_id
    runner.reject(
        first_job,
        expected_digest=first_review.candidate_digest,
        expected_review_epoch=first_review.claim_epoch,
    )
    runner.run_once(first_job)

    second_job = _open_job(harness)
    runner.run_once(second_job)
    second_package = _snapshot(harness, second_job).target_package_id

    assert second_package > first_package
    with harness["sessions"]() as db:
        assert db.get(SiteAiPackage, first_package) is None
        assert db.get(SiteAiPackage, second_package) is not None


def test_restarted_publisher_uses_durable_review_without_revalidating(harness) -> None:
    first = harness["build_runner"]()
    job_id = _open_job(harness)
    first.run_once(job_id)
    reviewed = _snapshot(harness, job_id)
    first.accept(
        job_id,
        expected_digest=reviewed.candidate_digest,
        expected_review_epoch=reviewed.claim_epoch,
    )
    assert harness["supervisor"].hooks == ["prepare", "trial"]

    restarted = harness["build_runner"](owner="restarted-publisher")
    restarted.run_once(job_id)

    assert harness["supervisor"].hooks == ["prepare", "trial", "prepare"]
    with pytest.raises(WorkflowNotFound):
        _snapshot(harness, job_id)


@pytest.mark.parametrize("existing", [False, True])
def test_lost_publication_proof_discards_only_an_unadvanced_candidate(
    harness,
    existing,
) -> None:
    package_id = 1
    if existing:
        _seed_active_package(harness, package_id)

        class ExistingGenerator(Generator):
            def select_target(self, _job) -> TargetDecision:
                return TargetDecision(TargetKind.EXISTING, package_id)

            def generate(self, request: GenerationRequest) -> GenerationDisposition:
                disposition = super().generate(request)
                request.workspace.joinpath("router.py").write_text(
                    "VERSION = 2\n" "def run(ctx, request):\n    return VERSION\n",
                    encoding="utf-8",
                )
                return disposition

        generator = ExistingGenerator()
    else:
        generator = Generator()

    first = harness["build_runner"](active_generator=generator)
    job_id = _open_job(harness)
    first.run_once(job_id)
    reviewed = _snapshot(harness, job_id)
    package_id = reviewed.target_package_id
    first.accept(
        job_id,
        expected_digest=reviewed.candidate_digest,
        expected_review_epoch=reviewed.claim_epoch,
    )

    seal = harness["candidates"].find(job_id, reviewed.candidate_digest)
    tree = harness["candidates"].tree(seal)
    prepared = harness["repository"].prepare_accepted(
        package_id=package_id,
        job_id=str(job_id),
        candidate=tree,
        expected_digest=tree.digest,
        is_new_package=not existing,
    )
    assert harness["repository"].accepted_commit(package_id) != prepared.commit_oid
    assert harness["candidates"].discard_reviewed(
        job_id,
        expected_package_id=package_id,
    )

    restarted = harness["build_runner"](
        active_generator=generator,
        owner="publisher-without-proof",
    )
    restarted.run_once(job_id)

    assert _snapshot(harness, job_id).state == "generating"
    assert harness["repository"].publishing_candidate(package_id, str(job_id)) is None

    restarted.run_once(job_id)
    next_review = _snapshot(harness, job_id)
    restarted.accept(
        job_id,
        expected_digest=next_review.candidate_digest,
        expected_review_epoch=next_review.claim_epoch,
    )
    restarted.run_once(job_id)

    with pytest.raises(WorkflowNotFound):
        _snapshot(harness, job_id)
    assert harness["releases"].pointer_commit(package_id) == (
        harness["repository"].accepted_commit(package_id)
    )


def test_lost_commit_reply_is_classified_without_repeating_prepare(harness) -> None:
    runner = harness["build_runner"]()
    job_id = _open_job(harness)
    runner.run_once(job_id)
    reviewed = _snapshot(harness, job_id)
    runner.accept(
        job_id,
        expected_digest=reviewed.candidate_digest,
        expected_review_epoch=reviewed.claim_epoch,
    )
    harness["commit_modes"].values.append("after")

    runner.run_once(job_id)

    assert harness["supervisor"].hooks == ["prepare", "trial", "prepare"]
    with harness["sessions"]() as db:
        apex = db.get(ApexDomain, harness["apex_id"])
        assert apex.site_ai_package_id == reviewed.target_package_id


def test_proven_uncommitted_activation_retries_same_accepted_commit(harness) -> None:
    supervisor = Supervisor(fail_prepare_number=2)
    runner = harness["build_runner"](active_supervisor=supervisor)
    job_id = _open_job(harness)
    runner.run_once(job_id)
    reviewed = _snapshot(harness, job_id)
    runner.accept(
        job_id,
        expected_digest=reviewed.candidate_digest,
        expected_review_epoch=reviewed.claim_epoch,
    )

    with pytest.raises(PublicationRetry):
        runner.run_once(job_id)

    publishing = _snapshot(harness, job_id)
    assert publishing.state == STATE_PUBLISHING
    first_commit = harness["repository"].accepted_commit(reviewed.target_package_id)
    assert first_commit is not None
    assert (
        harness["releases"].pointer_commit(reviewed.target_package_id) == first_commit
    )

    supervisor.fail_prepare_number = None
    runner.run_once(job_id)

    assert (
        harness["repository"].accepted_commit(reviewed.target_package_id)
        == first_commit
    )
    assert harness["repository"].commit_parents(first_commit) == ()
    assert supervisor.hooks == ["prepare", "trial", "prepare", "prepare"]


def test_commit_failed_before_server_keeps_current_and_retries(harness) -> None:
    runner = harness["build_runner"]()
    job_id = _open_job(harness)
    runner.run_once(job_id)
    reviewed = _snapshot(harness, job_id)
    runner.accept(
        job_id,
        expected_digest=reviewed.candidate_digest,
        expected_review_epoch=reviewed.claim_epoch,
    )
    harness["commit_modes"].values.append("before")

    with pytest.raises(PublicationRetry):
        runner.run_once(job_id)

    with harness["sessions"]() as db:
        apex = db.get(ApexDomain, harness["apex_id"])
        package = db.get(SiteAiPackage, reviewed.target_package_id)
        assert apex.site_ai_package_id == 0
        assert apex.pending_site_ai_package_id == reviewed.target_package_id
        assert apex.site_ai_package_waiting is True
        assert package.status == "updating"

    runner.run_once(job_id)
    with harness["sessions"]() as db:
        apex = db.get(ApexDomain, harness["apex_id"])
        assert apex.site_ai_package_id == reviewed.target_package_id


def test_restart_after_accepted_ref_advance_finishes_runtime_pointer(
    harness,
    monkeypatch,
) -> None:
    runner = harness["build_runner"](prepare_policy="retry")
    job_id = _open_job(harness)
    runner.run_once(job_id)
    reviewed = _snapshot(harness, job_id)
    package_id = reviewed.target_package_id
    runner.accept(
        job_id,
        expected_digest=reviewed.candidate_digest,
        expected_review_epoch=reviewed.claim_epoch,
    )

    activate = harness["releases"].activate

    def fail_before_pointer(*_args, **_kwargs):
        raise PackageReleaseError("injected pointer failure")

    monkeypatch.setattr(harness["releases"], "activate", fail_before_pointer)
    with pytest.raises(PublicationRetry):
        runner.run_once(job_id)

    accepted = harness["repository"].accepted_commit(package_id)
    assert accepted is not None
    assert harness["releases"].pointer_commit(package_id) is None
    assert _snapshot(harness, job_id).state == STATE_PUBLISHING

    monkeypatch.setattr(harness["releases"], "activate", activate)
    restarted = harness["build_runner"](
        prepare_policy="retry",
        owner="pointer-recovery",
    )
    restarted.run_once(job_id)

    assert harness["releases"].pointer_commit(package_id) == accepted
    with pytest.raises(WorkflowNotFound):
        _snapshot(harness, job_id)


def test_generator_decides_to_revise_after_validation_feedback(harness) -> None:
    class RevisingGenerator(Generator):
        def generate(self, request: GenerationRequest) -> GenerationDisposition:
            self.requests.append(request)
            request.workspace.joinpath("router.py").write_text(
                "def run(ctx, request):\n    return None\n",
                encoding="utf-8",
            )
            if request.validation_feedback is None:
                lifecycle = (
                    "LIMITS = {'validation': {}, 'runtime': {}}\n"
                    "def prepare(ctx):\n    pass\n"
                )
            else:
                lifecycle = (
                    "LIMITS = {'validation': {}, 'runtime': {}}\n"
                    "def prepare(ctx):\n    pass\n"
                    "def trial(ctx):\n    pass\n"
                )
            request.workspace.joinpath("lifecycle.py").write_text(
                lifecycle,
                encoding="utf-8",
            )
            return GenerationDisposition.READY

    generator = RevisingGenerator()
    runner = harness["build_runner"](active_generator=generator)
    job_id = _open_job(harness)

    runner.run_once(job_id)

    assert _snapshot(harness, job_id).state == STATE_AWAITING_REVIEW
    assert len(generator.requests) == 2
    assert generator.requests[0].validation_feedback is None
    assert "trial" in generator.requests[1].validation_feedback


def test_repeated_validation_fingerprint_stops_after_one_model_repair(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reject(*_args, **_kwargs):
        raise RuntimeError("stable authored validation failure")

    monkeypatch.setattr(workflow_runner_module, "validate_lifecycle", reject)
    generator = Generator()
    runner = harness["build_runner"](active_generator=generator)
    job_id = _open_job(harness)

    with pytest.raises(RepeatedValidationFailure) as raised:
        runner.run_once(job_id)

    stopped = _snapshot(harness, job_id)
    assert stopped.state == "validating"
    assert stopped.candidate_digest == raised.value.candidate_digest
    assert len(generator.requests) == 2
    assert generator.requests[0].validation_feedback is None
    assert "stable authored validation failure" in (
        generator.requests[1].validation_feedback or ""
    )
    assert len(raised.value.validation_fingerprint) == 64
    assert raised.value.revision_control["decision"] == "stop_without_model"


def test_distinct_validation_fingerprints_allow_separate_repairs(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = 0

    def reject_then_pass(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("first authored validation failure")
        if attempts == 2:
            raise RuntimeError("second authored validation failure")

    monkeypatch.setattr(
        workflow_runner_module,
        "validate_lifecycle",
        reject_then_pass,
    )
    generator = Generator()
    runner = harness["build_runner"](active_generator=generator)
    job_id = _open_job(harness)

    runner.run_once(job_id)

    assert _snapshot(harness, job_id).state == STATE_AWAITING_REVIEW
    assert len(generator.requests) == 3
    assert "first authored" in (generator.requests[1].validation_feedback or "")
    assert "second authored" in (generator.requests[2].validation_feedback or "")


def test_validation_feedback_includes_bounded_exception_group_details() -> None:
    feedback = json.loads(
        workflow_runner_module._bounded_feedback(
            ExceptionGroup(
                "validation failed",
                [ValueError("first issue"), RuntimeError("second issue")],
            )
        )
    )

    assert feedback["error_kinds"] == [
        "ExceptionGroup",
        "ValueError",
        "RuntimeError",
    ]
    assert feedback["diagnostics"][1:] == [
        {"kind": "ValueError", "message": "first issue"},
        {"kind": "RuntimeError", "message": "second issue"},
    ]


def test_validation_feedback_excludes_host_only_invocation_trace() -> None:
    error = RuntimeError("timeout: HTTP helper timed out")
    error.site_ai_invocation_trace = (  # type: ignore[attr-defined]
        {
            "phase": "trial",
            "target_sha256": "host-only-target-digest",
            "route_id": "pool:auto",
        },
    )

    feedback = workflow_runner_module._bounded_feedback(error)

    assert "HTTP helper timed out" in feedback
    assert "host-only-target-digest" not in feedback
    assert "pool:auto" not in feedback


def test_rejected_create_after_failed_formal_prepare_removes_all_publication(
    harness,
) -> None:
    supervisor = Supervisor(fail_prepare_number=2)
    runner = harness["build_runner"](
        active_supervisor=supervisor,
        prepare_policy="revise",
    )
    job_id = _open_job(harness)
    runner.run_once(job_id)
    first_review = _snapshot(harness, job_id)
    package_id = first_review.target_package_id
    runner.accept(
        job_id,
        expected_digest=first_review.candidate_digest,
        expected_review_epoch=first_review.claim_epoch,
    )

    runner.run_once(job_id)

    assert _snapshot(harness, job_id).state == "generating"
    accepted = harness["repository"].accepted_commit(package_id)
    assert accepted is not None
    assert harness["releases"].pointer_commit(package_id) == accepted
    with harness["sessions"]() as db:
        assert db.get(ApexDomain, harness["apex_id"]).site_ai_package_id == 0

    supervisor.fail_prepare_number = None
    runner.run_once(job_id)
    second_review = _snapshot(harness, job_id)
    runner.reject(
        job_id,
        expected_digest=second_review.candidate_digest,
        expected_review_epoch=second_review.claim_epoch,
    )
    runner.run_once(job_id)

    assert harness["repository"].accepted_commit(package_id) is None
    assert harness["releases"].pointer_commit(package_id) is None
    with harness["sessions"]() as db:
        assert db.get(SiteAiPackage, package_id) is None
        apex = db.get(ApexDomain, harness["apex_id"])
        assert apex.site_ai_package_id == 0
        assert apex.pending_site_ai_package_id is None
        assert apex.site_ai_package_waiting is False


def test_created_package_cleanup_keeps_unknown_accepted_ref_fail_closed(
    harness,
) -> None:
    supervisor = Supervisor(fail_prepare_number=2)
    runner = harness["build_runner"](
        active_supervisor=supervisor,
        prepare_policy="revise",
    )
    job_id = _open_job(harness)
    runner.run_once(job_id)
    first_review = _snapshot(harness, job_id)
    package_id = first_review.target_package_id
    runner.accept(
        job_id,
        expected_digest=first_review.candidate_digest,
        expected_review_epoch=first_review.claim_epoch,
    )
    runner.run_once(job_id)
    accepted = harness["repository"].accepted_commit(package_id)
    assert accepted is not None

    supervisor.fail_prepare_number = None
    runner.run_once(job_id)
    second_review = _snapshot(harness, job_id)
    runner.reject(
        job_id,
        expected_digest=second_review.candidate_digest,
        expected_review_epoch=second_review.claim_epoch,
    )
    assert harness["repository"].delete_publishing_candidate(
        package_id,
        str(job_id),
    )

    with pytest.raises(PublicationOutcomeUnknown, match="ownership proof"):
        runner.run_once(job_id)

    assert _snapshot(harness, job_id).state == "rejecting"
    assert harness["repository"].accepted_commit(package_id) == accepted
    assert harness["releases"].pointer_commit(package_id) == accepted
    with harness["sessions"]() as db:
        assert db.get(SiteAiPackage, package_id) is not None
        apex = db.get(ApexDomain, harness["apex_id"])
        assert apex.pending_site_ai_package_id == package_id
        assert apex.site_ai_package_waiting is True


def test_advanced_revision_uses_reviewed_tree_and_activates_linear_successor(
    harness,
) -> None:
    bootstrap = harness["build_runner"]()
    bootstrap_job_id = _open_job(harness)
    bootstrap.run_once(bootstrap_job_id)
    bootstrap_review = _snapshot(harness, bootstrap_job_id)
    package_id = bootstrap_review.target_package_id
    bootstrap.accept(
        bootstrap_job_id,
        expected_digest=bootstrap_review.candidate_digest,
        expected_review_epoch=bootstrap_review.claim_epoch,
    )
    bootstrap.run_once(bootstrap_job_id)
    active_a = harness["repository"].accepted_commit(package_id)

    class VersionedGenerator(Generator):
        def __init__(self) -> None:
            super().__init__()
            self.version = 0
            self.sources: list[bytes] = []

        def select_target(self, _job) -> TargetDecision:
            return TargetDecision(TargetKind.EXISTING, package_id)

        def generate(self, request: GenerationRequest) -> GenerationDisposition:
            self.requests.append(request)
            self.sources.append(request.workspace.joinpath("router.py").read_bytes())
            self.version += 1
            request.workspace.joinpath("router.py").write_text(
                f"VERSION = {self.version!r}\n"
                "def run(ctx, request):\n    return VERSION\n",
                encoding="utf-8",
            )
            request.workspace.joinpath("lifecycle.py").write_text(
                "LIMITS = {'validation': {}, 'runtime': {}}\n"
                "def prepare(ctx):\n    pass\n"
                "def trial(ctx):\n    pass\n",
                encoding="utf-8",
            )
            return GenerationDisposition.READY

    generator = VersionedGenerator()
    supervisor = Supervisor(fail_prepare_number=2)
    runner = harness["build_runner"](
        active_generator=generator,
        active_supervisor=supervisor,
        prepare_policy="revise",
    )
    job_id = _open_job(harness)
    runner.run_once(job_id)
    review_b = _snapshot(harness, job_id)
    runner.accept(
        job_id,
        expected_digest=review_b.candidate_digest,
        expected_review_epoch=review_b.claim_epoch,
    )
    runner.run_once(job_id)

    assert _snapshot(harness, job_id).state == "generating"
    accepted_b = harness["repository"].accepted_commit(package_id)
    assert accepted_b != active_a
    assert harness["releases"].pointer_commit(package_id) == accepted_b

    runner.run_once(job_id)
    review_c = _snapshot(harness, job_id)
    router_c = (
        harness["candidates"]
        .tree(harness["candidates"].find(job_id, review_c.candidate_digest))
        .get("router.py")
    )
    runner.modify(
        job_id,
        instruction="refine C",
        expected_digest=review_c.candidate_digest,
        expected_review_epoch=review_c.claim_epoch,
    )
    with harness["sessions"]() as db:
        interrupted = WorkflowStore(db).take_claim(
            job_id,
            owner="crashed-reviser",
            now=NOW,
            expires_at=NOW + timedelta(minutes=5),
            states=("generating",),
        )
        db.commit()
    harness["candidates"].fence_claim(
        CandidateScope(job_id, interrupted.token.epoch),
        package_id=package_id,
        retain_reviewed=True,
    )
    with harness["sessions"]() as db:
        WorkflowStore(db).release_claim(interrupted.token)
        db.commit()
    runner.run_once(job_id)

    assert generator.sources[2] == router_c.data
    review_d = _snapshot(harness, job_id)
    runner.accept(
        job_id,
        expected_digest=review_d.candidate_digest,
        expected_review_epoch=review_d.claim_epoch,
    )
    runner.run_once(job_id)

    accepted_d = harness["repository"].accepted_commit(package_id)
    assert accepted_d != accepted_b
    assert harness["repository"].commit_parents(accepted_d) == (accepted_b,)
    assert harness["releases"].pointer_commit(package_id) == accepted_d
    with harness["sessions"]() as db:
        apex = db.get(ApexDomain, harness["apex_id"])
        package = db.get(SiteAiPackage, package_id)
        assert apex.site_ai_package_id == package_id
        assert apex.pending_site_ai_package_id is None
        assert apex.site_ai_package_waiting is False
        assert package.status == PACKAGE_ACTIVE


@pytest.mark.parametrize("commit_outcome", ["before", "after"])
def test_existing_cleanup_keeps_git_proof_until_db_settlement_is_known(
    harness,
    commit_outcome,
) -> None:
    bootstrap = harness["build_runner"]()
    bootstrap_job_id = _open_job(harness)
    bootstrap.run_once(bootstrap_job_id)
    bootstrap_review = _snapshot(harness, bootstrap_job_id)
    package_id = bootstrap_review.target_package_id
    bootstrap.accept(
        bootstrap_job_id,
        expected_digest=bootstrap_review.candidate_digest,
        expected_review_epoch=bootstrap_review.claim_epoch,
    )
    bootstrap.run_once(bootstrap_job_id)

    class ExistingGenerator(Generator):
        def select_target(self, _job) -> TargetDecision:
            return TargetDecision(TargetKind.EXISTING, package_id)

    runner = harness["build_runner"](active_generator=ExistingGenerator())
    job_id = _open_job(harness)
    runner.run_once(job_id)
    review = _snapshot(harness, job_id)
    runner.reject(
        job_id,
        expected_digest=review.candidate_digest,
        expected_review_epoch=review.claim_epoch,
    )
    base = harness["repository"].publishing_base(package_id, str(job_id))
    assert base is not None

    @contextmanager
    def faulting_sessions():
        with harness["sessions"]() as session:
            original_commit = session.commit

            def commit():
                job_still_exists = session.execute(
                    select(LlmJob.id).where(LlmJob.id == job_id)
                ).scalar_one_or_none()
                if job_still_exists is not None:
                    return original_commit()
                if commit_outcome == "after":
                    original_commit()
                raise RuntimeError("injected coordination commit failure")

            session.commit = commit
            yield session

    faulting_runner = WorkflowRunner(
        session_scope=faulting_sessions,
        candidate_store=runner.candidates,
        repository=runner.repository,
        release_store=runner.releases,
        generator=runner.generator,
        validation=runner.validation,
        activation=runner.activation,
        owner=runner.owner,
        clock=runner.clock,
        claim_ttl=runner.claim_ttl,
        claim_renew_interval=runner.claim_renew_interval,
    )

    with pytest.raises(CoordinationCommitOutcomeUnknown):
        faulting_runner.run_once(job_id)
    assert harness["repository"].publishing_base(package_id, str(job_id)) == base

    if commit_outcome == "before":
        claimed = _snapshot(harness, job_id)
        with harness["sessions"]() as db:
            WorkflowStore(db).release_claim(
                ClaimToken(job_id, claimed.claim_owner, claimed.claim_epoch)
            )
            db.commit()
        runner.run_once(job_id)
        assert harness["repository"].publishing_base(package_id, str(job_id)) is None
    else:
        with pytest.raises(WorkflowNotFound):
            _snapshot(harness, job_id)
        report = runner.reconcile_storage()
        assert (package_id, str(job_id)) in report.removed_orphan_refs
        assert harness["repository"].publishing_base(package_id, str(job_id)) is None


def test_existing_rejection_rebuilds_runtime_before_restoring_active(harness) -> None:
    bootstrap = harness["build_runner"]()
    bootstrap_job_id = _open_job(harness)
    bootstrap.run_once(bootstrap_job_id)
    bootstrap_review = _snapshot(harness, bootstrap_job_id)
    package_id = bootstrap_review.target_package_id
    bootstrap.accept(
        bootstrap_job_id,
        expected_digest=bootstrap_review.candidate_digest,
        expected_review_epoch=bootstrap_review.claim_epoch,
    )
    bootstrap.run_once(bootstrap_job_id)
    accepted = harness["repository"].accepted_commit(package_id)

    class ExistingGenerator(Generator):
        def select_target(self, _job) -> TargetDecision:
            return TargetDecision(TargetKind.EXISTING, package_id)

    runner = harness["build_runner"](active_generator=ExistingGenerator())
    job_id = _open_job(harness)
    runner.run_once(job_id)
    review = _snapshot(harness, job_id)
    runner.reject(
        job_id,
        expected_digest=review.candidate_digest,
        expected_review_epoch=review.claim_epoch,
    )
    assert harness["releases"].clear_pointer(
        package_id,
        expected_commit=accepted,
    )

    runner.run_once(job_id)

    assert harness["releases"].pointer_commit(package_id) == accepted
    with pytest.raises(WorkflowNotFound):
        _snapshot(harness, job_id)
    with harness["sessions"]() as db:
        assert db.get(SiteAiPackage, package_id).status == PACKAGE_ACTIVE


def test_restart_uses_the_durable_exact_review_proof(harness) -> None:
    first = harness["build_runner"]()
    job_id = _open_job(harness)
    first.run_once(job_id)
    reviewed = _snapshot(harness, job_id)
    assert harness["supervisor"].hooks == ["prepare", "trial"]

    restarted = harness["build_runner"](owner="runner-after-restart")
    assert restarted.run_once(job_id) is False
    revalidated = _snapshot(harness, job_id)

    assert revalidated.state == STATE_AWAITING_REVIEW
    assert revalidated.candidate_digest == reviewed.candidate_digest
    assert len(harness["generator"].requests) == 1
    assert harness["supervisor"].hooks == ["prepare", "trial"]
    restarted.accept(
        job_id,
        expected_digest=revalidated.candidate_digest,
        expected_review_epoch=revalidated.claim_epoch,
    )
    assert _snapshot(harness, job_id).state == STATE_PUBLISHING


def test_validating_takeover_reuses_the_sealed_digest_without_regeneration(
    harness,
) -> None:
    with harness["sessions"]() as db:
        store = WorkflowStore(db)
        job = store.begin_apex_workflow(harness["apex_id"])
        lease = store.take_claim(
            job.job_id,
            owner="crashed-validator",
            now=NOW,
            expires_at=NOW + timedelta(minutes=5),
            states=("generating",),
        )
        selected = store.create_target(lease.token)
        db.commit()

    scope = CandidateScope(job_id=job.job_id, claim_epoch=lease.token.epoch)
    with package_asset_lock(
        harness["repository"].layout,
        selected.target_package_id,
    ) as asset_lease:
        harness["candidates"].fence_claim(
            scope,
            package_id=selected.target_package_id,
            retain_reviewed=False,
        )
        workspace = harness["candidates"].create_workspace(
            scope,
            package_id=selected.target_package_id,
        )
        Generator().generate(
            GenerationRequest(
                job=selected,
                workspace=workspace,
                validation_feedback=None,
                authoring_handoff=asset_lease.authoring_handoff(),
            )
        )
        seal = harness["candidates"].freeze(scope)
    with harness["sessions"]() as db:
        store = WorkflowStore(db)
        store.mark_validating(lease.token, seal.digest)
        store.release_claim(lease.token)
        db.commit()

    generator = Generator()
    restarted = harness["build_runner"](
        active_generator=generator,
        owner="replacement-validator",
    )
    restarted.run_once(job.job_id)

    reviewed = _snapshot(harness, job.job_id)
    assert reviewed.state == STATE_AWAITING_REVIEW
    assert reviewed.candidate_digest == seal.digest
    assert generator.requests == []
    assert harness["supervisor"].hooks == ["prepare", "trial"]


def test_target_generation_takes_asset_lock_before_advancing_claim(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initial = harness["build_runner"]()
    job_id = _open_job(harness)
    initial.run_once(job_id)
    reviewed = _snapshot(harness, job_id)
    durable_review = harness["candidates"].reviewed(job_id)
    assert durable_review is not None
    initial.modify(
        job_id,
        instruction="author a replacement",
        expected_digest=reviewed.candidate_digest,
        expected_review_epoch=reviewed.claim_epoch,
    )

    old_entered_generation = Event()
    release_old_generation = Event()
    future_waiting_for_asset = Event()

    class BlockingGenerator(Generator):
        def generate(self, request: GenerationRequest) -> GenerationDisposition:
            self.requests.append(request)
            old_entered_generation.set()
            if not release_old_generation.wait(timeout=5):
                raise AssertionError("old generation was not released")
            raise RuntimeError("old generation stopped")

    real_package_asset_lock = workflow_runner_module.package_asset_lock

    @contextmanager
    def observed_package_asset_lock(layout, package_id):
        if current_thread().name == "future-site-ai-worker":
            future_waiting_for_asset.set()
        with real_package_asset_lock(layout, package_id) as lease:
            yield lease

    monkeypatch.setattr(
        workflow_runner_module,
        "package_asset_lock",
        observed_package_asset_lock,
    )
    old_runner = harness["build_runner"](
        active_generator=BlockingGenerator(),
        owner="old-site-ai-worker",
    )
    future_runner = harness["build_runner"](
        active_generator=Generator(),
        owner="future-site-ai-worker",
        active_clock=lambda: NOW + timedelta(minutes=10),
    )
    old_failures: list[BaseException] = []
    future_failures: list[BaseException] = []

    def advance(runner: WorkflowRunner, failures: list[BaseException]) -> None:
        try:
            runner.run_once(job_id)
        except BaseException as exc:
            failures.append(exc)

    old_thread = Thread(
        target=advance,
        args=(old_runner, old_failures),
        name="old-site-ai-worker",
    )
    future_thread = Thread(
        target=advance,
        args=(future_runner, future_failures),
        name="future-site-ai-worker",
    )
    future_started = False
    old_thread.start()
    try:
        assert old_entered_generation.wait(timeout=5)
        old_claim = _snapshot(harness, job_id)
        assert old_claim.claim_owner == "old-site-ai-worker"

        future_thread.start()
        future_started = True
        assert future_waiting_for_asset.wait(timeout=5)

        blocked = _snapshot(harness, job_id)
        assert (blocked.claim_owner, blocked.claim_epoch) == (
            old_claim.claim_owner,
            old_claim.claim_epoch,
        )
        assert harness["candidates"].reviewed(job_id) == durable_review
    finally:
        release_old_generation.set()
        old_thread.join(timeout=10)
        if future_started:
            future_thread.join(timeout=10)

    assert not old_thread.is_alive()
    assert not future_thread.is_alive()
    assert len(old_failures) == 1
    assert isinstance(old_failures[0], RuntimeError)
    assert future_failures == []
    completed = _snapshot(harness, job_id)
    assert completed.state == STATE_AWAITING_REVIEW
    assert completed.claim_epoch > old_claim.claim_epoch
    refreshed_review = harness["candidates"].reviewed(job_id)
    assert refreshed_review is not None
    assert refreshed_review.reviewed_epoch == completed.claim_epoch


def test_validation_infrastructure_retry_keeps_the_sealed_digest(harness) -> None:
    supervisor = Supervisor(fail_prepare_number=1)
    base = harness["build_runner"](
        active_supervisor=supervisor,
    )
    runner = WorkflowRunner(
        session_scope=base.session_scope,
        candidate_store=base.candidates,
        repository=base.repository,
        release_store=base.releases,
        generator=base.generator,
        validation=replace(
            base.validation,
            failure_policy=lambda _error: "retry",
        ),
        activation=base.activation,
        owner=base.owner,
        clock=base.clock,
        claim_ttl=base.claim_ttl,
        claim_renew_interval=base.claim_renew_interval,
    )
    job_id = _open_job(harness)

    with pytest.raises(PublicationRetry):
        runner.run_once(job_id)

    validating = _snapshot(harness, job_id)
    assert validating.state == "validating"
    digest = validating.candidate_digest
    assert digest is not None
    assert len(harness["generator"].requests) == 1

    supervisor.fail_prepare_number = None
    runner.run_once(job_id)

    reviewed = _snapshot(harness, job_id)
    assert reviewed.state == STATE_AWAITING_REVIEW
    assert reviewed.candidate_digest == digest
    assert len(harness["generator"].requests) == 1


def test_review_revalidation_retry_keeps_the_human_reviewed_digest(harness) -> None:
    first = harness["build_runner"]()
    job_id = _open_job(harness)
    first.run_once(job_id)
    original = _snapshot(harness, job_id)
    assert harness["candidates"].discard_reviewed(
        job_id,
        expected_package_id=original.target_package_id,
    )

    supervisor = Supervisor(fail_prepare_number=1)
    base = harness["build_runner"](
        active_supervisor=supervisor,
        owner="review-revalidator",
    )
    restarted = WorkflowRunner(
        session_scope=base.session_scope,
        candidate_store=base.candidates,
        repository=base.repository,
        release_store=base.releases,
        generator=base.generator,
        validation=replace(
            base.validation,
            failure_policy=lambda _error: "retry",
        ),
        activation=base.activation,
        owner=base.owner,
        clock=base.clock,
        claim_ttl=base.claim_ttl,
        claim_renew_interval=base.claim_renew_interval,
    )

    with pytest.raises(PublicationRetry):
        restarted.run_once(job_id)

    validating = _snapshot(harness, job_id)
    assert validating.state == "validating"
    assert validating.candidate_digest == original.candidate_digest
    assert len(harness["generator"].requests) == 1

    supervisor.fail_prepare_number = None
    restarted.run_once(job_id)

    reviewed = _snapshot(harness, job_id)
    assert reviewed.state == STATE_AWAITING_REVIEW
    assert reviewed.candidate_digest == original.candidate_digest
    assert len(harness["generator"].requests) == 1


def test_missing_review_seal_returns_to_generation_fail_closed(harness) -> None:
    runner = harness["build_runner"]()
    job_id = _open_job(harness)
    runner.run_once(job_id)
    harness["candidates"].discard_job(
        job_id,
        expected_package_id=_snapshot(harness, job_id).target_package_id,
    )

    restarted = harness["build_runner"](owner="runner-after-loss")
    assert restarted.run_once(job_id) is True

    recovered = _snapshot(harness, job_id)
    assert recovered.state == "generating"
    assert recovered.candidate_digest is None


def test_missing_publishing_candidate_before_first_ref_returns_to_full_review(
    harness,
) -> None:
    runner = harness["build_runner"]()
    job_id = _open_job(harness)
    runner.run_once(job_id)
    reviewed = _snapshot(harness, job_id)
    package_id = reviewed.target_package_id
    runner.accept(
        job_id,
        expected_digest=reviewed.candidate_digest,
        expected_review_epoch=reviewed.claim_epoch,
    )
    harness["candidates"].discard_job(
        job_id,
        expected_package_id=package_id,
    )

    runner.run_once(job_id)

    reset = _snapshot(harness, job_id)
    assert reset.state == "generating"
    assert reset.candidate_digest is None
    assert harness["repository"].publishing_candidate(package_id, str(job_id)) is None
    assert harness["repository"].accepted_commit(package_id) is None

    runner.run_once(job_id)
    assert _snapshot(harness, job_id).state == STATE_AWAITING_REVIEW


def test_stale_claim_cannot_overwrite_newer_review_pointer(harness) -> None:
    runner = harness["build_runner"]()
    job_id = _open_job(harness)
    runner.run_once(job_id)
    reviewed_job = _snapshot(harness, job_id)
    review = harness["candidates"].reviewed(job_id)
    assert review is not None
    seal = harness["candidates"].find(job_id, reviewed_job.candidate_digest)
    stale_scope = CandidateScope(job_id, reviewed_job.claim_epoch)
    newer_scope = CandidateScope(job_id, reviewed_job.claim_epoch + 1)
    harness["candidates"].fence_claim(
        newer_scope,
        package_id=reviewed_job.target_package_id,
        retain_reviewed=True,
    )

    with pytest.raises(CandidateStoreError, match="stale claim"):
        harness["candidates"].mark_reviewed(
            seal,
            claim_scope=stale_scope,
            effective_limits=review.effective_limits,
        )


def test_activated_cleanup_retains_journal_until_git_runtime_proof(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = harness["build_runner"]()
    job_id = _open_job(harness)
    runner.run_once(job_id)
    reviewed = _snapshot(harness, job_id)
    package_id = reviewed.target_package_id
    runner.accept(
        job_id,
        expected_digest=reviewed.candidate_digest,
        expected_review_epoch=reviewed.claim_epoch,
    )

    original_current = harness["releases"].current

    def unavailable(_package_id):
        raise PackageReleaseError("pointer unavailable")

    monkeypatch.setattr(harness["releases"], "current", unavailable)
    with pytest.raises(PublicationOutcomeUnknown):
        runner.run_once(job_id)

    activated = _snapshot(harness, job_id)
    assert activated.state == STATE_ACTIVATED
    assert harness["candidates"].root.joinpath(str(job_id)).exists()
    assert harness["repository"].publishing_candidate(package_id, str(job_id))

    monkeypatch.setattr(harness["releases"], "current", original_current)
    runner.run_once(job_id)
    with harness["sessions"]() as db:
        with pytest.raises(WorkflowNotFound):
            WorkflowStore(db).get_job(job_id)


def test_existing_package_missing_base_is_unknown_and_stays_updating(harness) -> None:
    _seed_active_package(harness)

    class ExistingGenerator(Generator):
        def select_target(self, _job) -> TargetDecision:
            return TargetDecision(TargetKind.EXISTING, 1)

    runner = harness["build_runner"](active_generator=ExistingGenerator())
    job_id = _open_job(harness)
    runner.run_once(job_id)
    reviewed = _snapshot(harness, job_id)
    base_ref = harness["repository"].layout.publishing_ref(1, str(job_id), "base")
    base = harness["repository"].read_ref(base_ref)
    assert base is not None
    harness["repository"].delete_ref(base_ref, expected=base)

    with pytest.raises(PublicationOutcomeUnknown):
        runner.reject(
            job_id,
            expected_digest=reviewed.candidate_digest,
            expected_review_epoch=reviewed.claim_epoch,
        )

    assert _snapshot(harness, job_id).state == STATE_AWAITING_REVIEW
    with harness["sessions"]() as db:
        assert db.get(SiteAiPackage, 1).status == PACKAGE_UPDATING


@pytest.mark.parametrize("decision", ["stop", "reject"])
def test_existing_workflow_never_reconstructs_a_lost_activation_base(
    harness,
    decision,
) -> None:
    base = _seed_active_package(harness)

    class RepairGenerator(Generator):
        def __init__(self) -> None:
            super().__init__()
            self.version = 0
            self.stop = False

        def generate(self, request: GenerationRequest) -> GenerationDisposition:
            if self.stop:
                return GenerationDisposition.STOP
            self.requests.append(request)
            self.version += 1
            request.workspace.joinpath("router.py").write_text(
                f"VERSION = {self.version}\n"
                "def run(ctx, request):\n    return VERSION\n",
                encoding="utf-8",
            )
            request.workspace.joinpath("lifecycle.py").write_text(
                "LIMITS = {'validation': {}, 'runtime': {}}\n"
                "def prepare(ctx):\n    pass\n"
                "def trial(ctx):\n    pass\n",
                encoding="utf-8",
            )
            return GenerationDisposition.READY

    generator = RepairGenerator()
    supervisor = Supervisor(fail_prepare_number=2)
    runner = harness["build_runner"](
        active_generator=generator,
        active_supervisor=supervisor,
        prepare_policy="revise",
    )
    console = SiteAiConsoleService(
        layout=harness["repository"].layout,
        repository=harness["repository"],
        releases=harness["releases"],
        candidates=harness["candidates"],
        command_provider=lambda: runner,
    )
    with harness["sessions"]() as db:
        receipt = console.start_job(
            db,
            apex_domain_id=harness["apex_id"],
            operation="repair",
            target_package_id=1,
            instruction="repair it",
        )
    job_id = int(receipt["job_id"])

    runner.run_once(job_id)
    first_review = _snapshot(harness, job_id)
    runner.accept(
        job_id,
        expected_digest=first_review.candidate_digest,
        expected_review_epoch=first_review.claim_epoch,
    )
    runner.run_once(job_id)

    advanced = harness["repository"].accepted_commit(1)
    assert advanced != base
    assert harness["releases"].pointer_commit(1) == advanced
    assert _snapshot(harness, job_id).state == "generating"

    if decision == "reject":
        runner.run_once(job_id)
        reviewed = _snapshot(harness, job_id)
        assert reviewed.state == STATE_AWAITING_REVIEW
    else:
        generator.stop = True

    harness["repository"].delete_job_refs(1, str(job_id))

    with pytest.raises(
        PublicationOutcomeUnknown,
        match=("indeterminate" if decision == "reject" else "activation base"),
    ):
        if decision == "reject":
            runner.reject(
                job_id,
                expected_digest=reviewed.candidate_digest,
                expected_review_epoch=reviewed.claim_epoch,
            )
        else:
            runner.run_once(job_id)

    assert _snapshot(harness, job_id).state == (
        STATE_AWAITING_REVIEW if decision == "reject" else "generating"
    )
    assert harness["repository"].accepted_commit(1) == advanced
    assert harness["releases"].pointer_commit(1) == advanced
    assert harness["repository"].publishing_base(1, str(job_id)) is None
    assert harness["repository"].publishing_candidate(1, str(job_id)) is None
    with harness["sessions"]() as db:
        apex = db.get(ApexDomain, harness["apex_id"])
        assert apex.pending_site_ai_package_id == 1
        assert apex.site_ai_package_waiting is True
        assert db.get(SiteAiPackage, 1).status == PACKAGE_UPDATING


def test_advanced_rejection_keeps_git_recovery_and_never_erases_new_work(
    harness,
) -> None:
    _seed_active_package(harness)

    class RepairGenerator(Generator):
        def __init__(self) -> None:
            super().__init__()
            self.version = 0

        def generate(self, request: GenerationRequest) -> GenerationDisposition:
            self.requests.append(request)
            self.version += 1
            request.workspace.joinpath("router.py").write_text(
                f"VERSION = {self.version}\n"
                "def run(ctx, request):\n    return VERSION\n",
                encoding="utf-8",
            )
            request.workspace.joinpath("lifecycle.py").write_text(
                "LIMITS = {'validation': {}, 'runtime': {}}\n"
                "def prepare(ctx):\n    pass\n"
                "def trial(ctx):\n    pass\n",
                encoding="utf-8",
            )
            return GenerationDisposition.READY

    generator = RepairGenerator()
    supervisor = Supervisor(fail_prepare_number=2)
    runner = harness["build_runner"](
        active_generator=generator,
        active_supervisor=supervisor,
        prepare_policy="revise",
    )
    console = SiteAiConsoleService(
        layout=harness["repository"].layout,
        repository=harness["repository"],
        releases=harness["releases"],
        candidates=harness["candidates"],
        command_provider=lambda: runner,
    )
    with harness["sessions"]() as db:
        receipt = console.start_job(
            db,
            apex_domain_id=harness["apex_id"],
            operation="repair",
            target_package_id=1,
            instruction="repair it",
        )
    job_id = int(receipt["job_id"])

    runner.run_once(job_id)
    first = _snapshot(harness, job_id)
    runner.accept(
        job_id,
        expected_digest=first.candidate_digest,
        expected_review_epoch=first.claim_epoch,
    )
    runner.run_once(job_id)
    runner.run_once(job_id)
    second = _snapshot(harness, job_id)

    rejected = runner.reject(
        job_id,
        expected_digest=second.candidate_digest,
        expected_review_epoch=second.claim_epoch,
    )
    assert rejected.after.state == "rejecting"
    assert harness["candidates"].root.joinpath(str(job_id)).is_dir()
    recovery_refs = (
        harness["repository"].publishing_base(1, str(job_id)),
        harness["repository"].publishing_candidate(1, str(job_id)),
    )
    assert all(ref is not None for ref in recovery_refs)

    runner.run_once(job_id)
    protected = _snapshot(harness, job_id)
    assert protected.state == "activation_failed"
    assert not harness["candidates"].root.joinpath(str(job_id)).exists()
    assert (
        harness["repository"].publishing_base(1, str(job_id)),
        harness["repository"].publishing_candidate(1, str(job_id)),
    ) == recovery_refs

    runner.modify(
        job_id,
        instruction="derive a corrected child",
        expected_digest=None,
        expected_review_epoch=protected.claim_epoch,
    )
    runner.run_once(job_id)
    assert _snapshot(harness, job_id).state == STATE_AWAITING_REVIEW
    new_authoring = harness["candidates"].root.joinpath(str(job_id))
    assert new_authoring.is_dir()

    runner._protect_activation_failed(protected)
    assert new_authoring.is_dir()


def test_claim_is_renewed_while_generator_is_blocked(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    renewals: list[int] = []
    original = WorkflowStore.renew_claim

    def record_renewal(self, token, *, expires_at):
        renewals.append(token.epoch)
        return original(self, token, expires_at=expires_at)

    monkeypatch.setattr(WorkflowStore, "renew_claim", record_renewal)

    class SlowGenerator(Generator):
        def generate(self, request: GenerationRequest) -> GenerationDisposition:
            time.sleep(0.05)
            return super().generate(request)

    runner = harness["build_runner"](
        active_generator=SlowGenerator(),
        claim_ttl=timedelta(milliseconds=100),
        claim_renew_interval=timedelta(milliseconds=10),
    )
    job_id = _open_job(harness)
    runner.run_once(job_id)

    assert renewals
    assert _snapshot(harness, job_id).state == STATE_AWAITING_REVIEW


def test_effective_limits_are_frozen_with_the_durable_review_proof(
    harness,
) -> None:
    selected_wall = [10]
    calls = 0

    def limits_provider():
        nonlocal calls
        calls += 1
        return {
            "validation": {"wall_seconds": selected_wall[0]},
            "runtime": {"wall_seconds": selected_wall[0]},
        }

    first = harness["build_runner"](limits_provider=limits_provider)
    job_id = _open_job(harness)
    first.run_once(job_id)
    assert calls == 1
    assert (
        harness["candidates"]
        .reviewed(job_id)
        .effective_limits.validation["wall_seconds"]
        == 10
    )

    selected_wall[0] = 20
    restarted = harness["build_runner"](
        limits_provider=limits_provider,
        owner="limits-revalidator",
    )
    restarted.run_once(job_id)
    refreshed = _snapshot(harness, job_id)
    assert calls == 1
    assert (
        harness["candidates"]
        .reviewed(job_id)
        .effective_limits.validation["wall_seconds"]
        == 10
    )

    restarted.accept(
        job_id,
        expected_digest=refreshed.candidate_digest,
        expected_review_epoch=refreshed.claim_epoch,
    )
    selected_wall[0] = 30
    restarted.run_once(job_id)
    assert calls == 1


def test_storage_reconciler_repairs_runtime_and_removes_orphan_refs(harness) -> None:
    runner = harness["build_runner"]()
    job_id = _open_job(harness)
    runner.run_once(job_id)
    reviewed = _snapshot(harness, job_id)
    package_id = reviewed.target_package_id
    runner.accept(
        job_id,
        expected_digest=reviewed.candidate_digest,
        expected_review_epoch=reviewed.claim_epoch,
    )
    runner.run_once(job_id)

    accepted = harness["repository"].accepted_commit(package_id)
    tree = harness["repository"].tree_for_commit(accepted)
    harness["repository"].retain_publication_base(package_id, "orphan")
    orphan = harness["repository"].prepare_accepted(
        package_id=package_id,
        job_id="orphan",
        candidate=tree,
        expected_digest=tree.digest,
        is_new_package=False,
    )
    orphan_tree = PackageTree.from_entries(
        (*tree.entries, PackageTreeEntry("orphan.txt", 0o100644, b"orphan"))
    )
    harness["repository"].retain_publication_base(package_id, "orphan-release")
    orphan_release_commit = harness["repository"].prepare_accepted(
        package_id=package_id,
        job_id="orphan-release",
        candidate=orphan_tree,
        expected_digest=orphan_tree.digest,
        is_new_package=False,
    )
    orphan_release = harness["releases"].materialize_prepared(orphan_release_commit)
    harness["repository"].delete_job_refs(package_id, "orphan-release")
    orphan_runtime_package_id = package_id + 200
    orphan_runtime_commit = harness["repository"].prepare_accepted(
        package_id=orphan_runtime_package_id,
        job_id="deleted-package",
        candidate=orphan_tree,
        expected_digest=orphan_tree.digest,
        is_new_package=True,
    )
    orphan_runtime = harness["releases"].materialize_prepared(orphan_runtime_commit)
    harness["repository"].delete_job_refs(
        orphan_runtime_package_id,
        "deleted-package",
    )
    orphan_candidate_job_id = 4242
    orphan_candidate_scope = CandidateScope(orphan_candidate_job_id, 1)
    harness["candidates"].fence_claim(
        orphan_candidate_scope,
        package_id=package_id,
        retain_reviewed=False,
    )
    orphan_candidate = harness["candidates"].create_workspace(
        orphan_candidate_scope,
        package_id=package_id,
    )
    harness["releases"].clear_pointer(package_id, expected_commit=accepted)
    with harness["sessions"]() as db:
        db.add(SiteAiPackage(id=package_id + 100, status=PACKAGE_UPDATING))
        db.commit()

    report = runner.reconcile_storage()

    assert (package_id, "orphan") in report.removed_orphan_refs
    assert (package_id, orphan_release.commit_oid) in report.removed_orphan_releases
    assert orphan_runtime_package_id in report.removed_orphan_runtime_packages
    assert orphan_candidate_job_id in report.removed_orphan_candidate_jobs
    assert package_id in report.repaired_runtime_pointers
    assert package_id + 100 in report.orphan_updating_packages
    assert report.failures == ()
    assert harness["repository"].read_ref(orphan.base_ref) is None
    assert harness["repository"].read_ref(orphan.candidate_ref) is None
    assert not orphan_release.root.exists()
    assert not orphan_runtime.root.exists()
    assert not orphan_candidate.exists()
    assert harness["releases"].current(package_id).commit_oid == accepted

    harness["repository"].delete_accepted(package_id, expected=accepted)
    failed_closed = runner.reconcile_storage()
    assert [failure.subject for failure in failed_closed.failures] == [
        f"active-package:{package_id}"
    ]
    assert harness["repository"].accepted_commit(package_id) is None


def test_storage_reconciler_removes_pre_cas_base_from_unselected_job(harness) -> None:
    accepted = _seed_active_package(harness)
    runner = harness["build_runner"]()
    job_id = _open_job(harness)
    assert harness["repository"].retain_publication_base(1, str(job_id)) == accepted

    report = runner.reconcile_storage()

    assert (1, str(job_id)) in report.removed_orphan_refs
    assert harness["repository"].publishing_base(1, str(job_id)) is None
    assert _snapshot(harness, job_id).target_package_id is None


def test_storage_reconciler_never_mutates_artifacts_for_unknown_package_state(
    harness,
) -> None:
    accepted = _seed_active_package(harness)
    runner = harness["build_runner"]()
    tree = harness["repository"].tree_for_commit(accepted)
    changed = PackageTree.from_entries(
        (*tree.entries, PackageTreeEntry("orphan.txt", 0o100644, b"orphan"))
    )
    harness["repository"].retain_publication_base(1, "corrupt-state")
    prepared = harness["repository"].prepare_accepted(
        package_id=1,
        job_id="corrupt-state",
        candidate=changed,
        expected_digest=changed.digest,
        is_new_package=False,
    )
    release = harness["releases"].materialize_prepared(prepared)
    with harness["sessions"]() as db:
        db.get(SiteAiPackage, 1).status = "corrupt"
        db.commit()

    report = runner.reconcile_storage()

    assert any(failure.subject == "package-status:1" for failure in report.failures)
    assert harness["repository"].read_ref(prepared.base_ref) is not None
    assert harness["repository"].read_ref(prepared.candidate_ref) is not None
    assert release.root.is_dir()


def test_storage_reconciler_waits_for_asset_lock_before_deleting_orphan_assets(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = harness["build_runner"]()
    package_id = 901
    prepared, release = _seed_orphan_package_assets(harness, package_id)
    attempted = _observe_reconcile_asset_lock(monkeypatch, package_id)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with package_asset_lock(harness["repository"].layout, package_id):
            future = pool.submit(runner.reconcile_storage)
            assert attempted.wait(timeout=5)
            assert not future.done()
            assert (
                harness["repository"].accepted_commit(package_id) == prepared.commit_oid
            )
            assert harness["releases"].pointer_commit(package_id) == (
                prepared.commit_oid
            )
            assert release.root.is_dir()

        report = future.result(timeout=5)

    assert (package_id, "accepted") in report.removed_orphan_refs
    assert package_id in report.removed_orphan_runtime_packages
    assert harness["repository"].accepted_commit(package_id) is None
    assert harness["releases"].pointer_commit(package_id) is None
    assert not release.root.exists()


def test_storage_reconciler_rechecks_package_ownership_after_waiting_for_lock(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = harness["build_runner"]()
    package_id = 902
    prepared, release = _seed_orphan_package_assets(harness, package_id)
    attempted = _observe_reconcile_asset_lock(monkeypatch, package_id)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with package_asset_lock(harness["repository"].layout, package_id):
            future = pool.submit(runner.reconcile_storage)
            assert attempted.wait(timeout=5)
            assert not future.done()
            with harness["sessions"]() as db:
                db.add(SiteAiPackage(id=package_id, status=PACKAGE_ACTIVE))
                db.commit()

        report = future.result(timeout=5)

    assert report.removed_orphan_refs == ()
    assert report.removed_orphan_runtime_packages == ()
    assert report.failures == ()
    assert harness["repository"].accepted_commit(package_id) == prepared.commit_oid
    assert harness["releases"].pointer_commit(package_id) == prepared.commit_oid
    assert release.root.is_dir()


def test_storage_reconciler_rechecks_publication_owner_after_waiting_for_lock(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    accepted = _seed_active_package(harness)
    runner = harness["build_runner"]()
    job_id = _open_job(harness)
    assert harness["repository"].retain_publication_base(1, str(job_id)) == accepted
    attempted = _observe_reconcile_asset_lock(monkeypatch, 1)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with package_asset_lock(harness["repository"].layout, 1):
            future = pool.submit(runner.reconcile_storage)
            assert attempted.wait(timeout=5)
            assert not future.done()
            with harness["sessions"]() as db:
                store = WorkflowStore(db)
                lease = store.take_claim(
                    job_id,
                    owner="concurrent-publisher",
                    now=NOW,
                    expires_at=NOW + timedelta(minutes=5),
                    states=("generating",),
                )
                store.select_existing_target(lease.token, 1)
                db.commit()

        report = future.result(timeout=5)

    assert report.removed_orphan_refs == ()
    assert report.failures == ()
    assert harness["repository"].publishing_base(1, str(job_id)) == accepted


def test_storage_reconciler_rechecks_package_state_before_runtime_repair(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    accepted = _seed_active_package(harness)
    runner = harness["build_runner"]()
    harness["releases"].clear_pointer(1, expected_commit=accepted)
    attempted = _observe_reconcile_asset_lock(monkeypatch, 1)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with package_asset_lock(harness["repository"].layout, 1):
            future = pool.submit(runner.reconcile_storage)
            assert attempted.wait(timeout=5)
            assert not future.done()
            with harness["sessions"]() as db:
                db.get(SiteAiPackage, 1).status = PACKAGE_UPDATING
                db.commit()

        report = future.result(timeout=5)

    assert report.repaired_runtime_pointers == ()
    assert report.failures == ()
    assert harness["releases"].pointer_commit(1) is None


def test_storage_reconciler_does_not_collect_a_concurrently_created_job(
    harness,
    monkeypatch,
) -> None:
    runner = harness["build_runner"]()
    initial_job_id = _open_job(harness)
    runner.run_once(initial_job_id)
    reviewed = _snapshot(harness, initial_job_id)
    package_id = reviewed.target_package_id
    runner.accept(
        initial_job_id,
        expected_digest=reviewed.candidate_digest,
        expected_review_epoch=reviewed.claim_epoch,
    )
    runner.run_once(initial_job_id)

    repository = harness["repository"]
    accepted = repository.accepted_commit(package_id)
    base_tree = repository.tree_for_commit(accepted)
    changed_tree = PackageTree.from_entries(
        (*base_tree.entries, PackageTreeEntry("next.txt", 0o100644, b"next"))
    )
    original_scan = repository.publishing_refs
    injected: dict[str, object] = {}

    def scan_after_concurrent_writer():
        if not injected:
            with harness["sessions"]() as db:
                store = WorkflowStore(db)
                job = store.begin_apex_workflow(harness["apex_id"])
                lease = store.take_claim(
                    job.job_id,
                    owner="concurrent-writer",
                    now=NOW,
                    expires_at=NOW + timedelta(minutes=5),
                    states=("generating",),
                )
                store.select_existing_target(lease.token, package_id)
                store.fence_runtime_change(lease.token)
                db.commit()
            repository.retain_publication_base(package_id, str(job.job_id))
            prepared = repository.prepare_accepted(
                package_id=package_id,
                job_id=str(job.job_id),
                candidate=changed_tree,
                expected_digest=changed_tree.digest,
                is_new_package=False,
            )
            release = harness["releases"].materialize_prepared(prepared)
            injected.update(job=job, prepared=prepared, release=release)
        return original_scan()

    monkeypatch.setattr(repository, "publishing_refs", scan_after_concurrent_writer)

    report = runner.reconcile_storage()

    prepared = injected["prepared"]
    release = injected["release"]
    assert report.removed_orphan_refs == ()
    assert report.removed_orphan_releases == ()
    assert repository.read_ref(prepared.candidate_ref) == prepared.commit_oid
    assert release.root.is_dir()


def test_storage_reconciler_does_not_collect_a_concurrently_created_package(
    harness,
    monkeypatch,
) -> None:
    runner = harness["build_runner"]()
    repository = harness["repository"]
    original_scan = repository.accepted_refs
    package_id = 999
    tree = PackageTree.from_entries(
        (
            PackageTreeEntry(
                "router.py",
                0o100644,
                b"def run(ctx, request):\n    return None\n",
            ),
            PackageTreeEntry(
                "lifecycle.py",
                0o100644,
                b"LIMITS = {'validation': {}, 'runtime': {}}\n"
                b"def prepare(ctx):\n    pass\n"
                b"def trial(ctx):\n    pass\n",
            ),
        )
    )
    injected: dict[str, object] = {}

    def scan_after_concurrent_package():
        if not injected:
            with harness["sessions"]() as db:
                db.add(SiteAiPackage(id=package_id, status=PACKAGE_ACTIVE))
                db.commit()
            prepared = repository.prepare_accepted(
                package_id=package_id,
                job_id="concurrent-package",
                candidate=tree,
                expected_digest=tree.digest,
                is_new_package=True,
            )
            release = harness["releases"].materialize_prepared(prepared)
            repository.advance_accepted(prepared)
            harness["releases"].activate(release, expected_current=None)
            repository.delete_job_refs(package_id, "concurrent-package")
            injected.update(prepared=prepared, release=release)
        return original_scan()

    monkeypatch.setattr(repository, "accepted_refs", scan_after_concurrent_package)

    report = runner.reconcile_storage()

    release = injected["release"]
    assert report.removed_orphan_refs == ()
    assert report.removed_orphan_runtime_packages == ()
    assert repository.accepted_commit(package_id) == release.commit_oid
    assert harness["releases"].pointer_commit(package_id) == release.commit_oid
    assert release.root.is_dir()


def test_reconciler_has_idempotent_lifespan_start_and_stop() -> None:
    class Runner:
        def __init__(self) -> None:
            self.calls = 0

        def reconcile(self) -> ReconcileReport:
            self.calls += 1
            return ReconcileReport((), (), ())

        def reconcile_storage(self) -> StorageReconcileReport:
            return StorageReconcileReport((), (), (), (), (), (), (), ())

    class Deletions:
        def __init__(self) -> None:
            self.calls = 0

        def reconcile(self) -> str:
            self.calls += 1
            return "deletions"

    async def exercise() -> None:
        runner = Runner()
        deletions = Deletions()
        reconciler = WorkflowReconciler(
            runner,  # type: ignore[arg-type]
            deletion_reconciler=deletions,
            interval_seconds=0.001,
        )
        task = reconciler.start()
        assert reconciler.start() is task
        await asyncio.sleep(0.01)
        await reconciler.stop()
        await reconciler.stop()
        assert runner.calls >= 1
        assert deletions.calls == runner.calls
        assert reconciler.last_report == ReconcileCycleReport(
            deletions="deletions",
            workflows=ReconcileReport((), (), ()),
            storage=StorageReconcileReport((), (), (), (), (), (), (), ()),
            maintenance=None,
            maintenance_error=None,
        )
        assert reconciler.last_error is None

    asyncio.run(exercise())


def test_reconcile_cycle_report_exposes_all_failures() -> None:
    deletion_report = type("DeletionReport", (), {"failures": ("delete",)})()
    report = ReconcileCycleReport(
        deletions=deletion_report,
        workflows=ReconcileReport((), (), ("workflow",)),
        storage=StorageReconcileReport(
            (),
            (),
            (),
            (),
            (),
            (),
            (),
            ("storage",),
        ),
        maintenance=None,
        maintenance_error=None,
    )

    assert report.failures == ("delete", "workflow", "storage")
