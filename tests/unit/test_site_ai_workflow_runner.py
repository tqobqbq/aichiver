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
from types import SimpleNamespace

import pytest
from sqlalchemy import select

import webarchiver.site_ai.workflow_runner as workflow_runner_module
from webarchiver.db.models import ApexDomain, LlmJob, SiteAiPackage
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
from webarchiver.site_ai.lifecycle_contract import (
    LifecycleContractError,
    MissingCandidateModule,
)
from webarchiver.site_ai.invocation_supervisor import (
    InvocationDatabaseErrorContext,
    InvocationFailed,
    InvocationFailureFrame,
)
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
    ReconcileCycleReport,
    ReconcileReport,
    StorageReconcileReport,
    TargetDecision,
    TargetKind,
    ValidationRevisionAdmission,
    ValidationRevisionAdmissionRequest,
    ValidationRevisionBudgetStop,
    ValidationRuntime,
    ValidationStateNoProgress,
    WorkflowReconciler,
    WorkflowRunner,
)
from webarchiver.site_ai.workflow_state import (
    ClaimToken,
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


def test_reviewed_contract_rechecks_runtime_import_visibility() -> None:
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
                (
                    b"import reviewed_dependency_that_is_not_installed_91ac\n"
                    b"LIMITS = {'validation': {}, 'runtime': {}}\n"
                    b"def prepare(ctx): pass\n"
                    b"def trial(ctx): pass\n"
                ),
            ),
        )
    )
    review = SimpleNamespace(digest=tree.digest, effective_limits=object())
    runner = object.__new__(WorkflowRunner)

    with pytest.raises(MissingCandidateModule, match="unavailable"):
        runner._resolved_review_contract(tree, review)  # type: ignore[arg-type]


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
def harness(tmp_path: Path, postgres_session_factory):
    maker = postgres_session_factory
    with maker() as db:
        db.add(SiteAiPackage(id=0, is_active=True))
        db.flush()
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
    knowledge_cleanups: list[tuple[int, str]] = []

    def cleanup_candidate_knowledge(
        *,
        apex_domain_id: int,
        candidate_scope_id: str,
    ) -> bool:
        knowledge_cleanups.append((apex_domain_id, candidate_scope_id))
        return True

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
        candidate_knowledge_cleanup=cleanup_candidate_knowledge,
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
            candidate_knowledge_cleanup=candidate_knowledge_cleanup,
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
        "knowledge_cleanups": knowledge_cleanups,
        "build_runner": build_runner,
    }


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
        db.add(SiteAiPackage(id=package_id, is_active=True))
        db.flush()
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
    assert harness["knowledge_cleanups"] == [(harness["apex_id"], f"job-{job_id}")]
    with harness["sessions"]() as db:
        apex = db.get(ApexDomain, harness["apex_id"])
        assert apex.site_ai_package_id == 1
        assert apex.pending_site_ai_package_id is None
        assert apex.site_ai_package_waiting is False
        assert db.get(SiteAiPackage, 1).is_active is False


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
        assert db.get(SiteAiPackage, 1).is_active is False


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
    assert harness["knowledge_cleanups"] == []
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
        assert db.get(SiteAiPackage, reviewed.target_package_id).is_active is True
        with pytest.raises(WorkflowNotFound):
            WorkflowStore(db).get_job(job_id)
    accepted = harness["repository"].accepted_commit(reviewed.target_package_id)
    assert accepted is not None
    assert (
        harness["releases"].current(reviewed.target_package_id).commit_oid == accepted
    )
    assert harness["supervisor"].hooks == ["prepare", "trial", "prepare"]
    assert harness["knowledge_cleanups"] == [(harness["apex_id"], f"job-{job_id}")]


def test_activation_keeps_job_journal_until_candidate_knowledge_cleanup_succeeds(
    harness,
) -> None:
    attempts = 0

    def cleanup(*, apex_domain_id: int, candidate_scope_id: str) -> bool:
        nonlocal attempts
        attempts += 1
        assert apex_domain_id == harness["apex_id"]
        if attempts == 1:
            raise RuntimeError("candidate knowledge cleanup failed")
        assert candidate_scope_id.startswith("job-")
        return True

    runner = harness["build_runner"](candidate_knowledge_cleanup=cleanup)
    job_id = _open_job(harness)
    runner.run_once(job_id)
    reviewed = _snapshot(harness, job_id)
    runner.accept(
        job_id,
        expected_digest=reviewed.candidate_digest,
        expected_review_epoch=reviewed.claim_epoch,
    )

    with pytest.raises(RuntimeError, match="knowledge cleanup failed"):
        runner.run_once(job_id)
    assert _snapshot(harness, job_id).state == STATE_ACTIVATED

    runner.run_once(job_id)
    with pytest.raises(WorkflowNotFound):
        _snapshot(harness, job_id)
    assert attempts == 2


def test_rejection_keeps_job_journal_until_candidate_knowledge_cleanup_succeeds(
    harness,
) -> None:
    attempts = 0

    def cleanup(*, apex_domain_id: int, candidate_scope_id: str) -> bool:
        nonlocal attempts
        attempts += 1
        assert apex_domain_id == harness["apex_id"]
        if attempts == 1:
            raise RuntimeError("candidate knowledge cleanup failed")
        assert candidate_scope_id.startswith("job-")
        return True

    runner = harness["build_runner"](candidate_knowledge_cleanup=cleanup)
    job_id = _open_job(harness)
    runner.run_once(job_id)
    reviewed = _snapshot(harness, job_id)
    runner.reject(
        job_id,
        expected_digest=reviewed.candidate_digest,
        expected_review_epoch=reviewed.claim_epoch,
    )

    with pytest.raises(RuntimeError, match="knowledge cleanup failed"):
        runner.run_once(job_id)
    assert _snapshot(harness, job_id).state == "rejecting"

    runner.run_once(job_id)
    with pytest.raises(WorkflowNotFound):
        _snapshot(harness, job_id)
    assert attempts == 2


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
        assert package.is_active is False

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
    feedback = generator.requests[1].validation_feedback
    assert feedback is not None
    assert json.loads(feedback)["diagnostics"] == [
        {
            "kind": "ValidationFailure",
            "message": "candidate validation failed",
            "code": "LifecycleContractError",
            "issue": "missing_trial",
        }
    ]


def test_revision_admission_stop_preserves_validating_candidate_without_model(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reject(*_args, **_kwargs):
        raise RuntimeError("authored validation failure")

    monkeypatch.setattr(workflow_runner_module, "validate_lifecycle", reject)

    class StoppingGenerator(Generator):
        def __init__(self) -> None:
            super().__init__()
            self.admissions: list[ValidationRevisionAdmissionRequest] = []

        def admit_validation_revision(
            self,
            request: ValidationRevisionAdmissionRequest,
        ) -> ValidationRevisionAdmission:
            self.admissions.append(request)
            return ValidationRevisionAdmission.STOP_WITH_CURRENT_CANDIDATE

    generator = StoppingGenerator()
    runner = harness["build_runner"](active_generator=generator)
    job_id = _open_job(harness)

    with pytest.raises(ValidationRevisionBudgetStop) as raised:
        runner.run_once(job_id)

    stopped = _snapshot(harness, job_id)
    assert stopped.state == "validating"
    assert stopped.candidate_digest == raised.value.candidate_digest
    assert stopped.claim_owner is None
    assert stopped.claim_expires_at is None
    assert len(generator.requests) == 1
    assert generator.admissions == [
        ValidationRevisionAdmissionRequest(
            candidate_digest=raised.value.candidate_digest,
            validation_fingerprint=raised.value.validation_fingerprint,
        )
    ]
    assert raised.value.revision_control == {
        "profile": "webarchiver-validation-revision-admission-v1",
        "fingerprint": raised.value.validation_fingerprint,
        "candidate_digest": raised.value.candidate_digest,
        "decision": "stop_without_model",
        "reason": "minimum_viable_next_turn_unavailable",
    }
    assert job_id not in runner._consumed_validation_states


def test_invalid_revision_admission_fails_closed_with_candidate_fenced(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        workflow_runner_module,
        "validate_lifecycle",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("authored validation failure")
        ),
    )

    class InvalidAdmissionGenerator(Generator):
        def admit_validation_revision(
            self,
            _request: ValidationRevisionAdmissionRequest,
        ) -> str:
            return "proceed"

    generator = InvalidAdmissionGenerator()
    runner = harness["build_runner"](active_generator=generator)
    job_id = _open_job(harness)

    with pytest.raises(
        workflow_runner_module.GeneratorDecisionError,
        match="admission decision is invalid",
    ):
        runner.run_once(job_id)

    stopped = _snapshot(harness, job_id)
    assert stopped.state == "validating"
    assert stopped.candidate_digest is not None
    assert stopped.claim_owner is None
    assert len(generator.requests) == 1
    assert job_id not in runner._consumed_validation_states


def test_revision_model_failure_keeps_previous_validating_digest_recoverable(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        workflow_runner_module,
        "validate_lifecycle",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("candidate needs a model repair")
        ),
    )

    class CrashingRevisionGenerator(Generator):
        def generate(self, request: GenerationRequest) -> GenerationDisposition:
            if self.requests:
                self.requests.append(request)
                raise RuntimeError("provider failed before revised candidate")
            return super().generate(request)

    now = [NOW]
    generator = CrashingRevisionGenerator()
    runner = harness["build_runner"](
        active_generator=generator,
        active_clock=lambda: now[0],
        claim_ttl=timedelta(seconds=2),
        claim_renew_interval=timedelta(seconds=1),
    )
    job_id = _open_job(harness)

    with pytest.raises(
        RuntimeError,
        match="provider failed before revised candidate",
    ):
        runner.run_once(job_id)

    recoverable = _snapshot(harness, job_id)
    assert recoverable.state == "validating"
    assert recoverable.candidate_digest is not None
    seal = harness["candidates"].find(
        job_id,
        recoverable.candidate_digest,
    )
    assert harness["candidates"].tree(seal).digest == recoverable.candidate_digest
    assert len(generator.requests) == 2
    assert generator.requests[1].validation_feedback is not None
    assert job_id not in runner._consumed_validation_fingerprints

    now[0] = NOW + timedelta(seconds=3)
    with pytest.raises(
        RuntimeError,
        match="provider failed before revised candidate",
    ):
        runner.run_once(job_id)

    retried = _snapshot(harness, job_id)
    assert retried.state == "validating"
    assert retried.candidate_digest == recoverable.candidate_digest
    assert len(generator.requests) == 3
    assert generator.requests[2].validation_feedback is not None
    assert job_id not in runner._consumed_validation_fingerprints


def test_noop_explicit_repair_provider_failure_does_not_consume_retry(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    validation_calls = 0

    def reject_until_repaired(*_args, **_kwargs):
        nonlocal validation_calls
        validation_calls += 1
        if validation_calls <= 2:
            raise RuntimeError("candidate needs a recoverable repair")

    monkeypatch.setattr(
        workflow_runner_module,
        "validate_lifecycle",
        reject_until_repaired,
    )

    class RecoveringNoOpRepairGenerator(Generator):
        def __init__(self) -> None:
            super().__init__()
            self.provider_failed = False

        def generate(self, request: GenerationRequest) -> GenerationDisposition:
            if len(self.requests) == 2 and not self.provider_failed:
                self.requests.append(request)
                self.provider_failed = True
                raise RuntimeError("provider failed before explicit repair READY")
            disposition = super().generate(request)
            if self.provider_failed and len(self.requests) == 5:
                request.workspace.joinpath("router.py").write_text(
                    "def run(ctx, request):\n    return None\n# recovered repair\n",
                    encoding="utf-8",
                )
            return disposition

    now = [NOW]
    generator = RecoveringNoOpRepairGenerator()
    runner = harness["build_runner"](
        active_generator=generator,
        active_clock=lambda: now[0],
        claim_ttl=timedelta(seconds=2),
        claim_renew_interval=timedelta(seconds=1),
    )
    job_id = _open_job(harness)

    with pytest.raises(
        RuntimeError,
        match="provider failed before explicit repair READY",
    ):
        runner.run_once(job_id)

    recoverable = _snapshot(harness, job_id)
    assert recoverable.state == "validating"
    assert recoverable.candidate_digest is not None
    assert validation_calls == 1
    assert len(generator.requests) == 3
    assert job_id not in runner._consumed_validation_states
    assert job_id not in runner._consumed_validation_fingerprints

    now[0] = NOW + timedelta(seconds=3)
    runner.run_once(job_id)

    reviewed = _snapshot(harness, job_id)
    assert reviewed.state == STATE_AWAITING_REVIEW
    assert reviewed.candidate_digest != recoverable.candidate_digest
    assert validation_calls == 3
    assert len(generator.requests) == 5
    assert "NoOpValidationRevision" in (generator.requests[4].validation_feedback or "")


def test_time_only_wrapper_stops_changed_candidate_with_same_feedback(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.benchmark_site_ai_real_generation import _TimeOnlyGenerator

    validation_calls = 0

    def reject(*_args, **_kwargs):
        nonlocal validation_calls
        validation_calls += 1
        if validation_calls <= 3:
            raise RuntimeError("stable authored validation failure")

    monkeypatch.setattr(workflow_runner_module, "validate_lifecycle", reject)

    class ChangingRevisionGenerator(Generator):
        def __init__(self) -> None:
            super().__init__()
            self.conversation_entries = 0
            self.conversation_exits = 0
            self.conversation_active = False

        @contextmanager
        def generation_conversation(self, _job):
            assert not self.conversation_active
            self.conversation_entries += 1
            self.conversation_active = True
            try:
                yield
            finally:
                self.conversation_active = False
                self.conversation_exits += 1

        def generate(self, request: GenerationRequest) -> GenerationDisposition:
            assert self.conversation_active
            disposition = super().generate(request)
            if request.validation_feedback is not None:
                request.workspace.joinpath("router.py").write_text(
                    "def run(ctx, request):\n"
                    "    return None\n"
                    f"# revision {len(self.requests)}\n",
                    encoding="utf-8",
                )
            return disposition

    delegate = ChangingRevisionGenerator()
    generator = _TimeOnlyGenerator(delegate, timeout_seconds=5400)
    runner = harness["build_runner"](active_generator=generator)
    job_id = _open_job(harness)

    with pytest.raises(ValidationStateNoProgress) as raised:
        runner.run_once(job_id)

    assert _snapshot(harness, job_id).state == "validating"
    assert validation_calls == 2
    assert len(delegate.requests) == 2
    assert generator.snapshot()["model_calls"] == 2
    assert generator.snapshot()["generation_invocations"] == 2
    assert delegate.conversation_entries == delegate.conversation_exits == 1
    assert all(
        json.loads(request.validation_feedback or "")["diagnostics"][0]["code"]
        == "ValidationFailure"
        for request in delegate.requests[1:]
    )
    assert raised.value.revision_control["reason"] == (
        "same_validation_failure_after_candidate_delta"
    )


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

    class ChangingRevisionGenerator(Generator):
        def generate(self, request: GenerationRequest) -> GenerationDisposition:
            disposition = super().generate(request)
            if request.validation_feedback is not None:
                request.workspace.joinpath("router.py").write_text(
                    "def run(ctx, request):\n"
                    "    return None\n"
                    f"# revision {len(self.requests)}\n",
                    encoding="utf-8",
                )
            return disposition

    generator = ChangingRevisionGenerator()
    runner = harness["build_runner"](active_generator=generator)
    job_id = _open_job(harness)

    with pytest.raises(ValidationStateNoProgress) as raised:
        runner.run_once(job_id)

    assert _snapshot(harness, job_id).state == "validating"
    assert len(generator.requests) == 2
    assert raised.value.revision_control["reason"] == (
        "same_validation_failure_after_candidate_delta"
    )


def test_noop_validation_revision_skips_validation_then_repairs_once(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    validation_calls = 0

    def reject_once(*_args, **_kwargs):
        nonlocal validation_calls
        validation_calls += 1
        if validation_calls == 1:
            raise RuntimeError("candidate needs one repair")

    monkeypatch.setattr(
        workflow_runner_module,
        "validate_lifecycle",
        reject_once,
    )
    replacements: list[tuple[str, str]] = []
    original_replace = WorkflowStore.replace_validating_candidate

    def track_replace(
        self,
        token,
        *,
        expected_digest: str,
        replacement_digest: str,
    ):
        replacements.append((expected_digest, replacement_digest))
        return original_replace(
            self,
            token,
            expected_digest=expected_digest,
            replacement_digest=replacement_digest,
        )

    monkeypatch.setattr(
        WorkflowStore,
        "replace_validating_candidate",
        track_replace,
    )

    class NoOpThenRepairGenerator(Generator):
        def generate(self, request: GenerationRequest) -> GenerationDisposition:
            disposition = super().generate(request)
            if len(self.requests) == 3:
                request.workspace.joinpath("router.py").write_text(
                    "def run(ctx, request):\n    return None\n# repaired\n",
                    encoding="utf-8",
                )
            return disposition

    generator = NoOpThenRepairGenerator()
    runner = harness["build_runner"](active_generator=generator)
    job_id = _open_job(harness)

    runner.run_once(job_id)

    assert _snapshot(harness, job_id).state == STATE_AWAITING_REVIEW
    assert validation_calls == 2
    assert len(generator.requests) == 3
    no_op_feedback = json.loads(generator.requests[2].validation_feedback or "")
    assert no_op_feedback["error_kinds"] == ["NoOpValidationRevision"]
    assert "digest delta" in no_op_feedback["message"]
    assert no_op_feedback["previous_failure"]["message"] == (
        "candidate validation failed"
    )
    assert len(replacements) == 1
    assert replacements[0][0] != replacements[0][1]
    assert job_id not in runner._consumed_validation_states
    assert job_id not in runner._consumed_validation_fingerprints


def test_second_noop_validation_revision_stops_without_revalidation(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    validation_calls = 0

    def reject(*_args, **_kwargs):
        nonlocal validation_calls
        validation_calls += 1
        raise RuntimeError("candidate needs a byte-changing repair")

    monkeypatch.setattr(workflow_runner_module, "validate_lifecycle", reject)
    monkeypatch.setattr(
        WorkflowStore,
        "replace_validating_candidate",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("a no-op revision must not replace the candidate")
        ),
    )
    generator = Generator()
    runner = harness["build_runner"](active_generator=generator)
    job_id = _open_job(harness)

    with pytest.raises(ValidationStateNoProgress) as raised:
        runner.run_once(job_id)

    stopped = _snapshot(harness, job_id)
    assert stopped.state == "validating"
    assert stopped.candidate_digest == raised.value.candidate_digest
    assert stopped.claim_owner is None
    assert stopped.claim_expires_at is None
    assert validation_calls == 1
    assert len(generator.requests) == 3
    assert json.loads(generator.requests[2].validation_feedback or "")[
        "error_kinds"
    ] == ["NoOpValidationRevision"]
    assert (
        json.loads(generator.requests[2].validation_feedback or "")["previous_failure"][
            "message"
        ]
        == "candidate validation failed"
    )
    assert raised.value.failure_types == ("NoOpValidationRevision",)
    assert json.loads(raised.value.validation_feedback)["error_kinds"] == [
        "NoOpValidationRevision"
    ]
    assert raised.value.validation_fingerprint == (
        workflow_runner_module._validation_feedback_fingerprint(
            generator.requests[2].validation_feedback or ""
        )
    )
    assert raised.value.revision_control == {
        "profile": "webarchiver-validation-state-progress-v1",
        "fingerprint": raised.value.validation_fingerprint,
        "candidate_digest": raised.value.candidate_digest,
        "decision": "stop_no_progress",
        "reason": "ready_without_candidate_delta",
    }


def test_exact_candidate_validation_state_cycle_stops_and_resume_stays_fenced(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    validation_calls = 0

    def reject(*_args, **_kwargs):
        nonlocal validation_calls
        validation_calls += 1
        raise RuntimeError("stable failure for exact state cycle")

    monkeypatch.setattr(workflow_runner_module, "validate_lifecycle", reject)

    class CycleGenerator(Generator):
        def generate(self, request: GenerationRequest) -> GenerationDisposition:
            disposition = super().generate(request)
            if len(self.requests) == 2:
                request.workspace.joinpath("router.py").write_text(
                    "def run(ctx, request):\n    return None\n# alternate state\n",
                    encoding="utf-8",
                )
            return disposition

    generator = CycleGenerator()
    runner = harness["build_runner"](active_generator=generator)
    job_id = _open_job(harness)

    with pytest.raises(ValidationStateNoProgress) as raised:
        runner.run_once(job_id)

    assert validation_calls == 2
    assert len(generator.requests) == 2
    assert raised.value.failure_types[0] == "RuntimeError"
    assert json.loads(raised.value.validation_feedback)["diagnostics"][0]["code"] == (
        "ValidationFailure"
    )
    assert raised.value.revision_control["decision"] == "stop_no_progress"
    assert raised.value.revision_control["reason"] == (
        "same_validation_failure_after_candidate_delta"
    )

    # A later run_once revalidates the durable sealed digest. The exact state
    # remains consumed in this runner and must stop before another model call.
    with pytest.raises(ValidationStateNoProgress) as resumed:
        runner.run_once(job_id)

    assert validation_calls == 3
    assert len(generator.requests) == 2
    assert resumed.value.candidate_digest == raised.value.candidate_digest
    assert resumed.value.validation_fingerprint == raised.value.validation_fingerprint


def test_noop_validation_revision_runs_admission_before_explicit_repair(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    validation_calls = 0

    def reject(*_args, **_kwargs):
        nonlocal validation_calls
        validation_calls += 1
        raise RuntimeError("candidate needs a repair")

    monkeypatch.setattr(workflow_runner_module, "validate_lifecycle", reject)

    class StopNoOpRepairGenerator(Generator):
        def __init__(self) -> None:
            super().__init__()
            self.admissions: list[ValidationRevisionAdmissionRequest] = []

        def admit_validation_revision(
            self,
            request: ValidationRevisionAdmissionRequest,
        ) -> ValidationRevisionAdmission:
            self.admissions.append(request)
            if len(self.admissions) == 2:
                return ValidationRevisionAdmission.STOP_WITH_CURRENT_CANDIDATE
            return ValidationRevisionAdmission.PROCEED

    generator = StopNoOpRepairGenerator()
    runner = harness["build_runner"](active_generator=generator)
    job_id = _open_job(harness)

    with pytest.raises(ValidationRevisionBudgetStop) as raised:
        runner.run_once(job_id)

    stopped = _snapshot(harness, job_id)
    assert stopped.state == "validating"
    assert stopped.candidate_digest == raised.value.candidate_digest
    assert stopped.claim_owner is None
    assert validation_calls == 1
    assert len(generator.requests) == 2
    assert len(generator.admissions) == 2
    assert generator.admissions[0].validation_fingerprint != (
        generator.admissions[1].validation_fingerprint
    )
    assert json.loads(raised.value.validation_feedback)["error_kinds"] == [
        "NoOpValidationRevision"
    ]
    assert raised.value.failure_types == ("NoOpValidationRevision",)


def test_noop_validation_revision_feedback_is_generic_structured_and_stable() -> None:
    previous = workflow_runner_module._bounded_feedback(
        InvocationFailed(
            "candidate hook failed",
            frames=(
                InvocationFailureFrame("caller", "helpers.py", 19, "dispatch"),
                InvocationFailureFrame("symptom", "router.py", 41, "run"),
            ),
            stage="run",
        )
    )
    encoded = workflow_runner_module._no_op_validation_revision_feedback(previous)
    feedback = json.loads(encoded)

    assert feedback["status"] == "failed"
    assert feedback["error_kinds"] == ["NoOpValidationRevision"]
    assert "candidate digest delta" in feedback["message"]
    assert feedback["previous_failure"] == json.loads(previous)
    assert feedback["previous_failure"]["diagnostics"][0] == {
        "kind": "InvocationFailed",
        "message": "candidate execution failed",
        "frames": [
            {"role": "caller", "path": "helpers.py", "line": 19, "function": "dispatch"},
            {"role": "symptom", "path": "router.py", "line": 41, "function": "run"},
        ],
    }
    assert len(encoded) <= 4000
    assert workflow_runner_module._validation_feedback_fingerprint(encoded) == (
        workflow_runner_module._validation_feedback_fingerprint(
            workflow_runner_module._no_op_validation_revision_feedback(previous)
        )
    )


def test_noop_validation_revision_feedback_compacts_to_valid_bounded_json() -> None:
    previous = workflow_runner_module._bounded_feedback(RuntimeError("ignored"))

    encoded = workflow_runner_module._no_op_validation_revision_feedback(previous)
    feedback = json.loads(encoded)

    assert len(encoded) <= 4000
    assert feedback["previous_failure"]["diagnostics"][0]["code"] == (
        "ValidationFailure"
    )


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
        "ValidationFailure",
        "ValidationFailure",
        "ValidationFailure",
    ]
    assert feedback["diagnostics"][1:] == [
        {
            "kind": "ValidationFailure",
            "message": "candidate validation failed",
            "code": "ValidationFailure",
        },
        {
            "kind": "ValidationFailure",
            "message": "candidate validation failed",
            "code": "ValidationFailure",
        },
    ]


def test_validation_feedback_attaches_dynamic_context_only_to_invocation_error() -> (
    None
):
    inner = InvocationFailed(
        "candidate hook failed",
        frames=(
            InvocationFailureFrame("upstream", "engine.py", 8, "run_trial"),
            InvocationFailureFrame("caller", "helpers.py", 12, "dispatch"),
            InvocationFailureFrame(
                "symptom",
                "worker.py",
                27,
                "upsert_items",
            ),
        ),
        stage="trial",
    )
    outer = RuntimeError("validation wrapper")
    outer.__cause__ = inner

    feedback = json.loads(workflow_runner_module._bounded_feedback(outer))

    assert feedback["diagnostics"] == [
        {
            "kind": "ValidationFailure",
            "message": "candidate validation failed",
            "code": "ValidationFailure",
        },
        {
            "kind": "InvocationFailed",
            "message": "candidate execution failed",
            "frames": [
                {"role": "upstream", "path": "engine.py", "line": 8, "function": "run_trial"},
                {"role": "caller", "path": "helpers.py", "line": 12, "function": "dispatch"},
                {"role": "symptom", "path": "worker.py", "line": 27, "function": "upsert_items"},
            ],
        },
    ]


def test_validation_feedback_preserves_group_member_dynamic_context() -> None:
    failure = ExceptionGroup(
        "candidate group failed",
        [
            InvocationFailed(
                "first hook failed",
                frames=(
                    InvocationFailureFrame(
                        "symptom",
                        "first.py",
                        3,
                        "prepare_candidate",
                    ),
                ),
                stage="prepare",
            ),
            InvocationFailed(
                "second hook failed",
                frames=(
                    InvocationFailureFrame(
                        "caller",
                        "second_helpers.py",
                        7,
                        "dispatch",
                    ),
                    InvocationFailureFrame(
                        "symptom",
                        "second.py",
                        9,
                        "run",
                    ),
                ),
                stage="run",
            ),
        ],
    )

    feedback = json.loads(workflow_runner_module._bounded_feedback(failure))

    assert feedback["diagnostics"][0] == {
        "kind": "ValidationFailure",
        "message": "candidate validation failed",
        "code": "ValidationFailure",
    }
    assert feedback["diagnostics"][1] == {
        "kind": "InvocationFailed",
        "message": "candidate execution failed",
        "frames": [
            {"role": "symptom", "path": "first.py", "line": 3, "function": "prepare_candidate"},
        ],
    }
    assert feedback["diagnostics"][2] == {
        "kind": "InvocationFailed",
        "message": "candidate execution failed",
        "frames": [
            {"role": "caller", "path": "second_helpers.py", "line": 7, "function": "dispatch"},
            {"role": "symptom", "path": "second.py", "line": 9, "function": "run"},
        ],
    }


def test_validation_feedback_preserves_only_allowlisted_database_codes() -> None:
    failure = InvocationFailed(
        "DatabaseRpcError: database statement is not permitted",
        frames=(
            InvocationFailureFrame("upstream", "worker.py", 270, "run_plan"),
            InvocationFailureFrame("caller", "worker.py", 90, "_probe"),
            InvocationFailureFrame("symptom", "repository.py", 217, "stage_listing"),
        ),
        stage="trial",
        error_code="sql_rejected",
        reason_code="positional_parameter_count_mismatch",
    )

    feedback = json.loads(workflow_runner_module._bounded_feedback(failure))

    assert feedback["diagnostics"] == [
        {
            "kind": "InvocationFailed",
            "message": "candidate execution failed",
            "frames": [
                {"role": "upstream", "path": "worker.py", "line": 270, "function": "run_plan"},
                {"role": "caller", "path": "worker.py", "line": 90, "function": "_probe"},
                {"role": "symptom", "path": "repository.py", "line": 217, "function": "stage_listing"},
            ],
        }
    ]
    assert "error_code" not in feedback["diagnostics"][0]
    assert "candidate_error" not in feedback["diagnostics"][0]

    failure.reason_code = "secret-derived-reason"
    tampered = json.loads(workflow_runner_module._bounded_feedback(failure))
    assert "error_code" not in tampered["diagnostics"][0]
    assert "reason_code" not in tampered["diagnostics"][0]
    assert "secret-derived-reason" not in json.dumps(tampered)


def test_validation_feedback_preserves_only_fixed_database_error_context() -> None:
    failure = InvocationFailed(
        "SQL_SENTINEL PARAM_SENTINEL VALUE_SENTINEL",
        frames=(
            InvocationFailureFrame("symptom", "repository.py", 217, "stage_listing"),
        ),
        stage="trial",
        error_code="database_error",
        database_context=InvocationDatabaseErrorContext(
            origin="ctx.db.execute",
            error_kind="SyntaxError",
            sqlstate="42601",
            call_index=8,
            server_statement_position=91,
        ),
    )

    encoded = workflow_runner_module._bounded_feedback(failure)
    feedback = json.loads(encoded)

    assert feedback["diagnostics"] == [
        {
            "kind": "InvocationFailed",
            "message": "candidate execution failed",
            "frames": [
                {"role": "symptom", "path": "repository.py", "line": 217, "function": "stage_listing"},
            ],
        }
    ]
    assert "SENTINEL" not in encoded
    assert "candidate_error" not in feedback["diagnostics"][0]

    failure.args = ("MUTATED_MESSAGE_SENTINEL",)
    failure.database_context = SimpleNamespace(
        origin="ctx.db.execute",
        error_kind="SyntaxError",
        sqlstate="42601",
        call_index=8,
        server_statement_position=91,
        params="PARAM_SENTINEL",
    )
    tampered = workflow_runner_module._bounded_feedback(failure)
    diagnostic = json.loads(tampered)["diagnostics"][0]
    assert "error_code" not in diagnostic
    assert "database" not in diagnostic
    assert "PARAM_SENTINEL" not in tampered
    assert "MUTATED_MESSAGE_SENTINEL" not in tampered


def test_validation_feedback_database_locator_affects_fingerprint() -> None:
    def feedback(position: int) -> str:
        return workflow_runner_module._bounded_feedback(
            InvocationFailed(
                "ignored",
                error_code="database_error",
                database_context=InvocationDatabaseErrorContext(
                    origin="ctx.db.execute",
                    error_kind="SyntaxError",
                    sqlstate="42601",
                    call_index=1,
                    server_statement_position=position,
                ),
            )
        )

    first = feedback(11)
    second = feedback(12)
    assert workflow_runner_module._validation_feedback_fingerprint(first) == (
        workflow_runner_module._validation_feedback_fingerprint(second)
    )


def test_validation_feedback_long_group_is_valid_bounded_and_frames_are_atomic() -> (
    None
):
    failures = [
        InvocationFailed(
            f"failure-{index}-" + ("x" * 10_000),
            frames=(
                InvocationFailureFrame(
                    "upstream",
                    f"nested/engine_{index}.py",
                    index + 1,
                    "run_trial",
                ),
                InvocationFailureFrame(
                    "caller",
                    f"nested/helper_{index}.py",
                    index + 2,
                    "dispatch",
                ),
                InvocationFailureFrame(
                    "symptom",
                    f"nested/candidate_{index}.py",
                    index + 3,
                    "run",
                ),
            ),
            stage="run",
        )
        for index in range(8)
    ]

    encoded = workflow_runner_module._bounded_feedback(
        ExceptionGroup("many candidate failures", failures)
    )
    feedback = json.loads(encoded)

    assert len(encoded) <= 4000
    assert feedback["status"] == "failed"
    assert feedback["error_kinds"] == [item["kind"] for item in feedback["diagnostics"]]
    frame_keys = {"role", "path", "line", "function"}
    invocation_items = [
        item for item in feedback["diagnostics"] if item["kind"] == "InvocationFailed"
    ]
    # Frames are dropped as one unit when the summary must be bounded, never
    # partially, so every invocation diagnostic agrees on their presence.
    assert len({"frames" in item for item in invocation_items}) == 1
    for item in invocation_items:
        for frame in item.get("frames", ()):
            assert set(frame) == frame_keys


def test_validation_feedback_does_not_duck_type_dynamic_context() -> None:
    failure = RuntimeError("ordinary failure")
    failure.frames = (  # type: ignore[attr-defined]
        InvocationFailureFrame("symptom", "forged.py", 8, "run"),
    )
    failure.stage = "run"  # type: ignore[attr-defined]

    feedback = json.loads(workflow_runner_module._bounded_feedback(failure))

    assert feedback["diagnostics"] == [
        {
            "kind": "ValidationFailure",
            "message": "candidate validation failed",
            "code": "ValidationFailure",
        }
    ]
    assert "forged.py" not in json.dumps(feedback)


def test_validation_feedback_rejects_tampered_duplicate_frames() -> None:
    failure = InvocationFailed(
        "candidate hook failed",
        frames=(InvocationFailureFrame("symptom", "candidate.py", 8, "run"),),
        stage="run",
    )
    failure.frames = (
        InvocationFailureFrame("caller", "candidate.py", 8, "run"),
        InvocationFailureFrame("symptom", "candidate.py", 8, "run"),
    )

    feedback = json.loads(workflow_runner_module._bounded_feedback(failure))

    assert feedback["diagnostics"] == [
        {
            "kind": "InvocationFailed",
            "message": "candidate execution failed",
        }
    ]


@pytest.mark.parametrize("link_name", ("__cause__", "__context__"))
def test_validation_feedback_treats_invocation_failure_as_leaf(
    link_name: str,
) -> None:
    failure = InvocationFailed("candidate response body sentinel")
    setattr(failure, link_name, RuntimeError("CHAIN_BODY_SENTINEL"))

    encoded = workflow_runner_module._bounded_feedback(failure)

    assert json.loads(encoded)["error_kinds"] == ["InvocationFailed"]
    assert "candidate response body sentinel" not in encoded
    assert "CHAIN_BODY_SENTINEL" not in encoded


def test_validation_feedback_ignores_postconstruction_db_forgery() -> None:
    failure = InvocationFailed("ignored")
    failure.frames = (InvocationFailureFrame("symptom", "worker.py", 8, "run"),)
    failure.stage = "trial"
    failure.error_code = "database_error"
    failure.database_context = InvocationDatabaseErrorContext(
        origin="ctx.db.execute",
        error_kind="SyntaxError",
        sqlstate="42601",
        call_index=1,
    )

    encoded = workflow_runner_module._bounded_feedback(failure)
    diagnostic = json.loads(encoded)["diagnostics"][0]

    # Only the validated frame locator crosses; ctx.db internals never do,
    # even when forged onto the exception after construction.
    assert diagnostic == {
        "kind": "InvocationFailed",
        "message": "candidate execution failed",
        "frames": [
            {"role": "symptom", "path": "worker.py", "line": 8, "function": "run"}
        ],
    }
    assert "database_error" not in encoded
    assert "SyntaxError" not in encoded
    assert "42601" not in encoded
    assert "ctx.db.execute" not in encoded


def test_dynamic_invocation_text_does_not_change_feedback_or_fingerprint() -> None:
    first = workflow_runner_module._bounded_feedback(
        InvocationFailed("BODY_ONE_AND_INSTRUCTION")
    )
    second = workflow_runner_module._bounded_feedback(
        InvocationFailed("BODY_TWO_AND_DYNAMIC_ID")
    )

    assert first == second
    assert workflow_runner_module._validation_feedback_fingerprint(first) == (
        workflow_runner_module._validation_feedback_fingerprint(second)
    )


def test_validation_feedback_exception_cycle_is_bounded_and_deduplicated() -> None:
    first = RuntimeError("first failure")
    second = ValueError("second failure")
    first.__cause__ = second
    second.__context__ = first

    encoded = workflow_runner_module._bounded_feedback(first)
    feedback = json.loads(encoded)

    assert len(encoded) <= 4000
    assert feedback["error_kinds"] == ["ValidationFailure", "ValidationFailure"]


def test_validation_feedback_excludes_suppressed_context() -> None:
    hidden = InvocationFailed(
        "SUPPRESSED_CONTEXT_SENTINEL",
        frames=(InvocationFailureFrame("symptom", "hidden.py", 99, "run"),),
        stage="run",
    )
    visible = RuntimeError("visible validation failure")
    visible.__context__ = hidden
    visible.__suppress_context__ = True

    encoded = workflow_runner_module._bounded_feedback(visible)
    feedback = json.loads(encoded)

    assert feedback["error_kinds"] == ["ValidationFailure"]
    assert feedback["diagnostics"] == [
        {
            "kind": "ValidationFailure",
            "message": "candidate validation failed",
            "code": "ValidationFailure",
        }
    ]
    assert "SUPPRESSED_CONTEXT_SENTINEL" not in encoded
    assert "hidden.py" not in encoded
    assert workflow_runner_module._failure_type_names(visible) == ("RuntimeError",)


def test_validation_feedback_explicit_cause_excludes_implicit_context() -> None:
    hidden = InvocationFailed(
        "IMPLICIT_CONTEXT_SENTINEL",
        frames=(InvocationFailureFrame("symptom", "implicit.py", 77, "trial"),),
        stage="trial",
    )
    explicit = ValueError("explicit candidate cause")
    visible = RuntimeError("visible validation wrapper")
    visible.__context__ = hidden
    visible.__cause__ = explicit

    encoded = workflow_runner_module._bounded_feedback(visible)
    feedback = json.loads(encoded)

    assert feedback["error_kinds"] == ["ValidationFailure", "ValidationFailure"]
    assert feedback["diagnostics"] == [
        {
            "kind": "ValidationFailure",
            "message": "candidate validation failed",
            "code": "ValidationFailure",
        },
        {
            "kind": "ValidationFailure",
            "message": "candidate validation failed",
            "code": "ValidationFailure",
        },
    ]
    assert "IMPLICIT_CONTEXT_SENTINEL" not in encoded
    assert "implicit.py" not in encoded
    assert workflow_runner_module._failure_type_names(visible) == (
        "RuntimeError",
        "ValueError",
    )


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

    assert "HTTP helper timed out" not in feedback
    assert "host-only-target-digest" not in feedback
    assert "pool:auto" not in feedback


def test_validation_feedback_unknown_lifecycle_subclass_uses_fixed_fallback() -> None:
    class CandidateNamedLifecycleFailure(LifecycleContractError):
        pass

    feedback = workflow_runner_module._bounded_feedback(
        CandidateNamedLifecycleFailure("BODY_AND_INSTRUCTION_SENTINEL")
    )

    assert json.loads(feedback)["diagnostics"] == [
        {
            "kind": "ValidationFailure",
            "message": "candidate validation failed",
            "code": "ValidationFailure",
        }
    ]
    assert "CandidateNamedLifecycleFailure" not in feedback
    assert "BODY_AND_INSTRUCTION_SENTINEL" not in feedback


@pytest.mark.parametrize(
    "message",
    (
        "prepare_helper has an unrelated contract problem",
        "trial_tools has an unrelated contract problem",
    ),
)
def test_validation_feedback_does_not_infer_contract_issue_from_text(
    message: str,
) -> None:
    feedback = workflow_runner_module._bounded_feedback(LifecycleContractError(message))

    assert json.loads(feedback)["diagnostics"] == [
        {
            "kind": "ValidationFailure",
            "message": "candidate validation failed",
            "code": "LifecycleContractError",
            "issue": "invalid_contract",
        }
    ]
    assert message not in feedback


def test_validation_feedback_fingerprint_rejects_noncanonical_input() -> None:
    with pytest.raises(ValueError):
        workflow_runner_module._validation_feedback_fingerprint(
            '{"status":"failed","feedback":"DYNAMIC_SENTINEL"}'
        )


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
        assert package.is_active is True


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
        assert db.get(SiteAiPackage, package_id).is_active is True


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


def test_review_revalidation_revision_uses_common_admission_before_model(
    harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = harness["build_runner"]()
    job_id = _open_job(harness)
    first.run_once(job_id)
    original = _snapshot(harness, job_id)
    assert harness["candidates"].discard_reviewed(
        job_id,
        expected_package_id=original.target_package_id,
    )
    monkeypatch.setattr(
        workflow_runner_module,
        "validate_lifecycle",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("reviewed candidate needs repair")
        ),
    )

    class StoppingGenerator(Generator):
        def __init__(self) -> None:
            super().__init__()
            self.admissions: list[ValidationRevisionAdmissionRequest] = []

        def admit_validation_revision(
            self,
            request: ValidationRevisionAdmissionRequest,
        ) -> ValidationRevisionAdmission:
            self.admissions.append(request)
            return ValidationRevisionAdmission.STOP_WITH_CURRENT_CANDIDATE

    generator = StoppingGenerator()
    restarted = harness["build_runner"](
        active_generator=generator,
        owner="review-revalidator",
    )

    assert restarted.run_once(job_id) is True

    validating = _snapshot(harness, job_id)
    assert validating.state == "validating"
    assert validating.candidate_digest == original.candidate_digest
    assert validating.claim_owner is None
    assert generator.requests == []
    assert generator.admissions == []

    with pytest.raises(ValidationRevisionBudgetStop) as raised:
        restarted.run_once(job_id)

    stopped = _snapshot(harness, job_id)
    assert stopped.state == "validating"
    assert stopped.candidate_digest == original.candidate_digest
    assert stopped.candidate_digest == raised.value.candidate_digest
    assert stopped.claim_owner is None
    assert generator.requests == []
    assert generator.admissions == [
        ValidationRevisionAdmissionRequest(
            candidate_digest=raised.value.candidate_digest,
            validation_fingerprint=raised.value.validation_fingerprint,
        )
    ]


def test_missing_review_seal_stays_fenced_for_operator_recovery(harness) -> None:
    runner = harness["build_runner"]()
    job_id = _open_job(harness)
    runner.run_once(job_id)
    original = _snapshot(harness, job_id)
    harness["candidates"].discard_job(
        job_id,
        expected_package_id=original.target_package_id,
    )

    restarted = harness["build_runner"](owner="runner-after-loss")
    with pytest.raises(PublicationRetry, match="review candidate validation"):
        restarted.run_once(job_id)

    recovered = _snapshot(harness, job_id)
    assert recovered.state == "validating"
    assert recovered.candidate_digest == original.candidate_digest
    assert recovered.claim_owner is None
    assert len(harness["generator"].requests) == 1

    with pytest.raises(PublicationRetry, match="interrupted candidate validation"):
        restarted.run_once(job_id)

    retried = _snapshot(harness, job_id)
    assert retried.state == "validating"
    assert retried.candidate_digest == original.candidate_digest
    assert retried.claim_owner is None
    assert len(harness["generator"].requests) == 1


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
        assert db.get(SiteAiPackage, 1).is_active is False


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
        assert db.get(SiteAiPackage, 1).is_active is False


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
    assert harness["knowledge_cleanups"] == []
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
    assert harness["knowledge_cleanups"] == []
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
        db.add(SiteAiPackage(id=package_id + 100, is_active=False))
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


def test_storage_reconciler_never_mutates_artifacts_for_invalid_coordination_status(
    harness,
    monkeypatch: pytest.MonkeyPatch,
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

    original_list = WorkflowStore.list_package_coordination

    def invalid_coordination(store: WorkflowStore):
        return tuple(
            replace(package, status="corrupt") if package.package_id == 1 else package
            for package in original_list(store)
        )

    monkeypatch.setattr(
        WorkflowStore,
        "list_package_coordination",
        invalid_coordination,
    )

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
                db.add(SiteAiPackage(id=package_id, is_active=True))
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
                db.get(SiteAiPackage, 1).is_active = False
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
                db.add(SiteAiPackage(id=package_id, is_active=True))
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
