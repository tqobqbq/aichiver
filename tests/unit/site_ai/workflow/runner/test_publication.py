from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import aichiver.site_ai.workflow.runner.publication as runner_module
from aichiver.db.enums import LlmState
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.package.tree import (
    PackageTree,
    PackageTreeEntry,
    REGULAR_FILE_MODE,
)
from aichiver.site_ai.runtime.protocol.codec import (
    encode_operation_envelope,
    encode_operation_result,
)
from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    OperationEnvelope,
)
from aichiver.site_ai.runtime.protocol.results import ActivationPrepareCommitted
from aichiver.site_ai.source.contracts import PackageReleaseError
from aichiver.site_ai.source.releases import PackageReleaseStore
from aichiver.site_ai.source.repository import (
    PackageRepository,
    PackageRepositoryError,
)
from aichiver.site_ai.workflow.runner.models import (
    ActivationRuntime,
    PublicationOutcomeUnknown,
    PublicationRetry,
)
from aichiver.site_ai.workflow.runner.recovery import (
    ActivationFacts,
    ActivationReadback,
)
from aichiver.site_ai.workflow.runner.runner import WorkflowRunner
from aichiver.site_ai.workflow.state import ClaimLease, ClaimToken

from tests.unit.site_ai.workflow.runner.support import (
    _Heartbeat,
    _Worker,
    _activation_job,
    _activation_operation,
    _backend_terminated,
)


@pytest.mark.parametrize(
    "failure",
    (
        PackageRepositoryError("accepted ref unavailable"),
        PackageReleaseError("runtime pointer unavailable"),
    ),
)
def test_publish_release_failure_releases_the_stopped_claim(
    failure: Exception,
) -> None:
    runner = object.__new__(WorkflowRunner)
    token = ClaimToken(7, "worker-1", 3)
    released: list[ClaimToken] = []

    class Repository:
        def advance_accepted(self, _prepared):
            if isinstance(failure, PackageRepositoryError):
                raise failure

    class Releases:
        def activate(self, _release, *, expected_current):
            assert expected_current == "a" * 40
            if isinstance(failure, PackageReleaseError):
                raise failure

    runner.repository = Repository()
    runner.releases = Releases()
    runner._release_claim_if_current = released.append  # type: ignore[method-assign]

    with pytest.raises(PublicationRetry, match="storage is unavailable"):
        runner._publish_release(  # type: ignore[arg-type]
            SimpleNamespace(runtime_predecessor_oid="a" * 40),
            object(),
            token=token,
        )

    assert released == [token]


def test_unclassified_publish_failure_releases_claim_without_hiding_error() -> None:
    runner = object.__new__(WorkflowRunner)
    token = ClaimToken(7, "worker-1", 3)
    failure = OSError("pointer fsync failed")
    released: list[ClaimToken] = []

    runner.repository = SimpleNamespace(advance_accepted=lambda _prepared: None)

    def fail_activation(_release, *, expected_current):
        assert expected_current == "a" * 40
        raise failure

    runner.releases = SimpleNamespace(activate=fail_activation)
    runner._release_claim_if_current = released.append  # type: ignore[method-assign]

    with pytest.raises(OSError) as caught:
        runner._publish_release(  # type: ignore[arg-type]
            SimpleNamespace(runtime_predecessor_oid="a" * 40),
            object(),
            token=token,
        )

    assert caught.value is failure
    assert released == [token]


def test_runner_resumes_a_publishing_claim_before_attempting_a_new_epoch() -> None:
    runner = object.__new__(WorkflowRunner)
    runner.clock = lambda: datetime(2026, 8, 18, tzinfo=UTC)
    runner.claim_ttl = timedelta(minutes=5)
    runner.owner = "worker-2"
    expected = SimpleNamespace(token=ClaimToken(7, "worker-1", 3))
    events: list[str] = []

    class Store:
        def resume_publishing_claim(self, *_args, **_kwargs):
            events.append("resume")
            return expected

        def take_claim(self, *_args, **_kwargs):
            events.append("take")
            raise AssertionError("publishing recovery must not create a new token")

    runner._write = lambda callback: callback(Store())  # type: ignore[method-assign]

    assert runner._take_claim(7, states=(LlmState.PUBLISHING,)) is expected
    assert events == ["resume"]


def test_resumed_publication_without_candidate_ref_reuses_claim_for_first_publish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = object.__new__(WorkflowRunner)
    operation = _activation_operation()
    job = _activation_job()
    expected_token = ClaimToken(7, "worker-1", 3)
    expected_heartbeat = _Heartbeat()
    events: list[str] = []

    class Tree:
        digest = job.candidate_digest

        def require_digest(self, expected):
            assert expected == self.digest

    tree = Tree()
    prepared = SimpleNamespace(
        runtime_predecessor_oid=operation.expected_pointer_predecessor,
    )
    release = SimpleNamespace(
        commit_oid=operation.expected_commit,
        digest=operation.reviewed_digest,
    )

    class Repository:
        layout = object()

        def publishing_candidate(self, package_id, job_id):
            assert (package_id, job_id) == (9, "7")
            events.append("journal-empty")
            return None

        def prepare_accepted(self, **kwargs):
            assert kwargs == {
                "package_id": 9,
                "job_id": "7",
                "candidate": tree,
                "expected_digest": job.candidate_digest,
                "is_new_package": False,
            }
            events.append("prepare")
            return prepared

    class Releases:
        def materialize_prepared(self, actual):
            assert actual is prepared
            events.append("materialize")
            return release

    class Candidates:
        def fence_claim(self, scope, **kwargs):
            assert (scope.job_id, scope.claim_epoch) == (7, 3)
            assert kwargs == {"package_id": 9, "retain_reviewed": True}
            events.append("fence-candidate")

    class Store:
        def assert_publication_fence(self, claimed, *, expected_digest):
            assert claimed is expected_token
            assert expected_digest == job.candidate_digest

    @contextmanager
    def asset_lock(*_args, **_kwargs):
        yield SimpleNamespace()

    @contextmanager
    def resumed_claim(*_args, **_kwargs):
        yield ClaimLease(expected_token, 2, job, resumed=True), expected_heartbeat

    def publish(prepared_publication, immutable_release, *, token: ClaimToken):
        assert prepared_publication is prepared
        assert immutable_release is release
        assert token is expected_token
        events.append("publish")

    dispatched: list[tuple[ClaimToken, ActivationPrepareOperation]] = []

    def dispatch(current_job, claimed, recovered, *, heartbeat):
        assert current_job is job
        assert claimed is expected_token
        assert heartbeat is expected_heartbeat
        dispatched.append((claimed, recovered))
        events.append("dispatch")
        return True

    finished: list[ClaimToken] = []

    def finish(claimed, *, heartbeat):
        assert claimed is expected_token
        assert heartbeat is expected_heartbeat
        finished.append(claimed)

    monkeypatch.setattr(runner_module, "package_asset_lock", asset_lock)
    runner.repository = Repository()
    runner.releases = Releases()
    runner.candidates = Candidates()
    runner._claim_under_asset = resumed_claim  # type: ignore[method-assign]
    runner._read = lambda callback: job  # type: ignore[method-assign]
    runner._write = lambda callback: callback(Store())  # type: ignore[method-assign]
    runner._publishing_tree = lambda current: tree  # type: ignore[method-assign]
    runner._publication_contract = lambda current, candidate: None  # type: ignore[method-assign]
    runner._publish_release = publish  # type: ignore[method-assign]
    runner._dispatch_activation_prepare_with_recovery = dispatch  # type: ignore[method-assign]
    runner._finish_activation = finish  # type: ignore[method-assign]

    runner._run_publication(job.job_id)

    assert events == [
        "journal-empty",
        "fence-candidate",
        "prepare",
        "materialize",
        "publish",
        "dispatch",
    ]
    assert dispatched == [(expected_token, operation)]
    assert finished == [expected_token]
    assert expected_heartbeat.events == ["renew", "stop", "check"]


def test_activation_journal_materializes_missing_release_exactly() -> None:
    runner = object.__new__(WorkflowRunner)
    expected = _activation_operation()
    job = _activation_job()
    token = ClaimToken(7, "worker-1", 3)

    class Tree:
        digest = expected.reviewed_digest

        def require_digest(self, digest):
            assert digest == self.digest

    tree = Tree()
    prepared = SimpleNamespace(
        package_id=expected.package_id,
        job_id=expected.job_id,
        commit_oid=expected.expected_commit,
        tree_oid="d" * 40,
        digest=expected.reviewed_digest,
        is_new_package=False,
        runtime_predecessor_oid=expected.expected_pointer_predecessor,
    )
    materialized: dict[str, object] = {}

    class Repository:
        def publishing_candidate(self, package_id, job_id):
            assert (package_id, job_id) == (9, "7")
            return expected.expected_commit

        def tree_for_commit(self, commit):
            assert commit == expected.expected_commit
            return tree

        def prepare_accepted(self, **kwargs):
            assert kwargs == {
                "package_id": 9,
                "job_id": "7",
                "candidate": tree,
                "expected_digest": expected.reviewed_digest,
                "is_new_package": False,
            }
            return prepared

    class Releases:
        def materialize_prepared(self, recovered):
            assert recovered is prepared
            assert expected.expected_commit not in materialized
            release = SimpleNamespace(
                package_id=expected.package_id,
                commit_oid=expected.expected_commit,
                tree_oid=prepared.tree_oid,
                digest=expected.reviewed_digest,
            )
            materialized[expected.expected_commit] = release
            return release

    runner.repository = Repository()
    runner.releases = Releases()

    assert runner._activation_operation_from_journal(job, token) == expected
    assert tuple(materialized) == (expected.expected_commit,)


def test_activation_journal_checks_prepared_identity_before_materializing() -> None:
    runner = object.__new__(WorkflowRunner)
    expected = _activation_operation()

    class Tree:
        def require_digest(self, digest):
            assert digest == expected.reviewed_digest

    runner.repository = SimpleNamespace(
        publishing_candidate=lambda *_args: expected.expected_commit,
        tree_for_commit=lambda _commit: Tree(),
        prepare_accepted=lambda **_kwargs: SimpleNamespace(
            package_id=expected.package_id + 1,
            job_id=expected.job_id,
            commit_oid=expected.expected_commit,
            digest=expected.reviewed_digest,
            is_new_package=False,
        ),
    )
    runner.releases = SimpleNamespace(
        materialize_prepared=lambda _prepared: (_ for _ in ()).throw(
            AssertionError("invalid prepared identity must not reach release storage")
        )
    )

    with pytest.raises(
        PublicationOutcomeUnknown,
        match="prepared publication differs",
    ):
        runner._activation_operation_from_journal(
            _activation_job(),
            ClaimToken(7, "worker-1", 3),
        )


def test_activation_journal_recovers_latest_multi_revision_predecessor(
    tmp_path: Path,
) -> None:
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

    def tree(contents: bytes) -> PackageTree:
        return PackageTree.from_entries(
            (
                PackageTreeEntry(
                    path="router.py",
                    mode=REGULAR_FILE_MODE,
                    data=contents,
                ),
            )
        )

    package_id = 9
    job_id = "7"
    tree_a = tree(b"A\n")
    revision_a = repository.prepare_accepted(
        package_id=package_id,
        job_id="initial",
        candidate=tree_a,
        expected_digest=tree_a.digest,
        is_new_package=True,
    )
    repository.advance_accepted(revision_a)
    repository.retain_publication_base(package_id, job_id)

    tree_b = tree(b"B\n")
    revision_b = repository.prepare_accepted(
        package_id=package_id,
        job_id=job_id,
        candidate=tree_b,
        expected_digest=tree_b.digest,
        is_new_package=False,
    )
    repository.advance_accepted(revision_b)

    tree_c = tree(b"C\n")
    revision_c = repository.prepare_accepted(
        package_id=package_id,
        job_id=job_id,
        candidate=tree_c,
        expected_digest=tree_c.digest,
        is_new_package=False,
    )
    assert repository.publishing_base(package_id, job_id) == revision_a.commit_oid
    assert repository.accepted_commit(package_id) == revision_b.commit_oid
    assert repository.publishing_candidate(package_id, job_id) == revision_c.commit_oid

    runner = object.__new__(WorkflowRunner)
    runner.repository = repository
    runner.releases = releases
    token = ClaimToken(7, "worker-1", 3)
    operation = runner._activation_operation_from_journal(
        _activation_job(candidate_digest=tree_c.digest),
        token,
    )

    assert operation is not None
    assert operation.expected_commit == revision_c.commit_oid
    assert operation.reviewed_digest == tree_c.digest
    assert operation.expected_pointer_predecessor == revision_b.commit_oid
    assert operation.expected_pointer_predecessor != revision_a.commit_oid
    releases.verify_release(
        package_id=package_id,
        commit_oid=revision_c.commit_oid,
        expected_digest=tree_c.digest,
    )


@pytest.mark.parametrize("backend_terminated", (False, True))
def test_resumed_publication_waits_then_dispatches_the_exact_frozen_envelope(
    monkeypatch: pytest.MonkeyPatch,
    backend_terminated: bool,
) -> None:
    runner = object.__new__(WorkflowRunner)
    operation = _activation_operation()
    job = _activation_job()
    token = ClaimToken(7, "worker-1", 3)
    heartbeat = _Heartbeat()
    worker = _Worker(encode_operation_result(ActivationPrepareCommitted()))
    runner.activation = ActivationRuntime(
        operation_executor=worker,
        backend_probe=_backend_terminated,
    )

    class Tree:
        digest = operation.reviewed_digest

        def require_digest(self, expected):
            assert expected == self.digest

    tree = Tree()
    prepared = SimpleNamespace(
        package_id=operation.package_id,
        job_id=operation.job_id,
        commit_oid=operation.expected_commit,
        tree_oid="d" * 40,
        digest=operation.reviewed_digest,
        is_new_package=False,
        runtime_predecessor_oid=operation.expected_pointer_predecessor,
    )

    def prepare_accepted(**kwargs):
        assert kwargs == {
            "package_id": operation.package_id,
            "job_id": operation.job_id,
            "candidate": tree,
            "expected_digest": operation.reviewed_digest,
            "is_new_package": False,
        }
        return prepared

    def materialize_prepared(recovered):
        assert recovered is prepared
        return SimpleNamespace(
            package_id=operation.package_id,
            commit_oid=operation.expected_commit,
            tree_oid=prepared.tree_oid,
            digest=operation.reviewed_digest,
        )

    runner.repository = SimpleNamespace(
        layout=object(),
        publishing_candidate=lambda package_id, job_id: operation.expected_commit,
        tree_for_commit=lambda commit: tree,
        prepare_accepted=prepare_accepted,
    )
    runner.releases = SimpleNamespace(materialize_prepared=materialize_prepared)
    runner.candidates = SimpleNamespace(
        fence_claim=lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("resumed activation must not revisit candidate state")
        )
    )

    @contextmanager
    def asset_lock(*_args, **_kwargs):
        yield SimpleNamespace()

    @contextmanager
    def resumed_claim(*_args, **_kwargs):
        yield ClaimLease(token, 2, job, resumed=True), heartbeat

    monkeypatch.setattr(runner_module, "package_asset_lock", asset_lock)
    runner._claim_under_asset = resumed_claim  # type: ignore[method-assign]
    runner._read = lambda callback: job  # type: ignore[method-assign]
    runner._write = lambda callback: callback(  # type: ignore[method-assign]
        SimpleNamespace(assert_publication_fence=lambda *_args, **_kwargs: None)
    )
    runner._activation_readback = lambda *_args: ActivationReadback(  # type: ignore[method-assign]
        operation.expected_commit,
        operation.expected_commit,
        ActivationFacts.PRE_ACTIVATION,
        backend_terminated=backend_terminated,
    )
    finished: list[ClaimToken] = []
    runner._finish_activation = (  # type: ignore[method-assign]
        lambda settled, *, heartbeat: finished.append(settled)
    )

    if not backend_terminated:
        with pytest.raises(
            PublicationOutcomeUnknown, match="backend has not terminated"
        ):
            runner._run_publication(job.job_id)
        assert worker.envelopes == []
        assert finished == []
        return

    runner._run_publication(job.job_id)
    assert worker.envelopes == [
        encode_operation_envelope(
            OperationEnvelope(
                operation,
                trace_id="activation-7-3",
            )
        )
    ]
    assert finished == [token]
