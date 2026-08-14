from __future__ import annotations

import gc
from threading import Thread

import pytest

from webarchiver.site_ai.acceptance_source_set import capture_acceptance_source_set
from webarchiver.site_ai.disposable_acceptance import (
    AcceptanceCleanup,
    AcceptanceExecutionRequest,
    AcceptanceObservation,
    DisposableAcceptanceCapabilityError,
    _ProductionAdmissionToken,
    _ProductionQualificationBinding,
)
from webarchiver.site_ai.package_tree import (
    REGULAR_FILE_MODE,
    PackageTree,
    PackageTreeEntry,
)
import webarchiver.site_ai.production_disposable_acceptance as production


def _tree() -> PackageTree:
    return PackageTree.from_entries(
        (
            PackageTreeEntry(
                path="candidate.txt",
                mode=REGULAR_FILE_MODE,
                data=b"candidate",
            ),
        )
    )


def _binding(tree: PackageTree, *, marker: str = "a") -> _ProductionQualificationBinding:
    return _ProductionQualificationBinding(
        generation_report_sha256=marker * 64,
        harness_sha256="b" * 64,
        candidate_digest=tree.digest,
        target_spec_sha256="c" * 64,
        acceptance_contract_sha256="d" * 64,
        acceptance_source_set_sha256=capture_acceptance_source_set().sha256,
    )


def _request(tree: PackageTree) -> AcceptanceExecutionRequest:
    return AcceptanceExecutionRequest(
        candidate=tree,
        apex_domain_id=1,
        target_apex="www.pixiv.net",
        target_subject="マリア様がみてる",
        entry_urls=(
            "https://www.pixiv.net/tags/マリア様がみてる/novels",
            "https://www.pixiv.net/tags/マリア様がみてる/manga",
            "https://www.pixiv.net/tags/マリア様がみてる/illustrations",
        ),
    )


def _observation() -> AcceptanceObservation:
    return AcceptanceObservation(
        production_runtime=True,
        targets_exercised=3,
        qualification_plan_probe_attempts=6,
        successful_qualification_plan_probe_attempts=6,
        durable_content=True,
        fetch_time=True,
        invocations=1,
        new_table_count=1,
        saved_row_count=3,
        artifact_count=1,
        capture_count=1,
        crawl_plan_count=3,
    )


def _cleanup() -> AcceptanceCleanup:
    return AcceptanceCleanup(
        database_absent=True,
        roles_absent=True,
        verified_role_count=4,
        candidate_absent=True,
        release_absent=True,
        runtime_root_absent=True,
        invocation_root_absent=True,
        artifact_root_absent=True,
        cgroup_empty=True,
        processes_absent=True,
        sockets_absent=True,
        accepted_ref_unchanged=True,
        runtime_pointer_unchanged=True,
    )


class _Backend:
    def __init__(
        self,
        *,
        classification: str = "qualified",
        fail_cleanup: bool = False,
    ) -> None:
        self.classification = classification
        self.fail_cleanup = fail_cleanup
        self.cleanup_calls = 0
        self.emergency_calls = 0

    def run(self, request, binding):
        del request, binding
        observation = None if self.classification == "candidate_failure" else _observation()
        return production._FixtureRunEvidence(
            classification=self.classification,
            observation=observation,
            business_proof=object(),
            oracle_proof=object(),
            issuer=production._RUN_EVIDENCE_ISSUER,
        )

    def cleanup(self):
        self.cleanup_calls += 1
        if self.fail_cleanup:
            raise RuntimeError("cleanup failed")
        return production._FixtureCleanupEvidence(
            cleanup=_cleanup(),
            absence_proof=object(),
            issuer=production._CLEANUP_EVIDENCE_ISSUER,
        )

    def emergency_cleanup(self):
        self.emergency_calls += 1


def _executor(monkeypatch, backend: _Backend):
    fixture = production._ProductionFixture(production._FIXTURE_ISSUER, backend)
    monkeypatch.setattr(production, "_create_production_fixture", lambda: fixture)
    monkeypatch.setattr(
        production,
        "_claim_production_admission_for_executor",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        production,
        "_revoke_production_admission",
        lambda *_args, **_kwargs: None,
    )
    return production.build_production_disposable_executor()


def _bind(monkeypatch, executor, binding):
    admission = object.__new__(_ProductionAdmissionToken)
    monkeypatch.setattr(
        production,
        "_consume_transferred_production_admission",
        lambda *_args, **_kwargs: None,
    )
    production._bind_production_acceptance_admission(executor, admission, binding)
    return admission


def test_failed_normal_cleanup_still_runs_emergency(monkeypatch) -> None:
    backend = _Backend(fail_cleanup=True)
    executor = _executor(monkeypatch, backend)
    tree = _tree()
    binding = _binding(tree)
    _bind(monkeypatch, executor, binding)
    executor.run_rollback_only(_request(tree))

    with pytest.raises(RuntimeError, match="cleanup failed"):
        executor.cleanup()
    production._revoke_production_acceptance_seal(executor)

    assert backend.cleanup_calls == 1
    assert backend.emergency_calls == 1


def test_outer_cleanup_timing_is_required_before_seal(monkeypatch) -> None:
    backend = _Backend()
    executor = _executor(monkeypatch, backend)
    tree = _tree()
    binding = _binding(tree)
    _bind(monkeypatch, executor, binding)
    observation = executor.run_rollback_only(_request(tree))
    cleanup = executor.cleanup()

    with pytest.raises(DisposableAcceptanceCapabilityError):
        production._consume_production_acceptance_seal(
            executor,
            binding,
            observation,
            cleanup,
            execution_failed=False,
            cleanup_failed=False,
            live_elapsed_seconds=1.0,
            cleanup_elapsed_seconds=30.001,
        )
    assert production._EXECUTOR_STATES[executor].phase == "cleanup_attested"
    production._revoke_production_acceptance_seal(executor)


def test_candidate_failure_cannot_transfer_qualification(monkeypatch) -> None:
    backend = _Backend(classification="candidate_failure")
    executor = _executor(monkeypatch, backend)
    tree = _tree()
    binding = _binding(tree)
    _bind(monkeypatch, executor, binding)
    with pytest.raises(production._AttestedCandidateFailure):
        executor.run_rollback_only(_request(tree))
    cleanup = executor.cleanup()

    classification = production._consume_production_acceptance_seal(
        executor,
        binding,
        None,
        cleanup,
        execution_failed=True,
        cleanup_failed=False,
        live_elapsed_seconds=1.0,
        cleanup_elapsed_seconds=1.0,
    )
    assert classification == "candidate_failure"
    with pytest.raises(DisposableAcceptanceCapabilityError):
        production._claim_consumed_production_acceptance_binding(executor, binding)
    assert executor in production._EXECUTOR_STATES
    production._revoke_production_acceptance_seal(executor)


def test_invalid_claim_does_not_pop_consumed_qualified_seal(monkeypatch) -> None:
    backend = _Backend()
    executor = _executor(monkeypatch, backend)
    tree = _tree()
    binding = _binding(tree)
    wrong_binding = _binding(tree, marker="e")
    _bind(monkeypatch, executor, binding)
    observation = executor.run_rollback_only(_request(tree))
    cleanup = executor.cleanup()
    assert production._consume_production_acceptance_seal(
        executor,
        binding,
        observation,
        cleanup,
        execution_failed=False,
        cleanup_failed=False,
        live_elapsed_seconds=1.0,
        cleanup_elapsed_seconds=1.0,
    ) == "qualified"

    with pytest.raises(DisposableAcceptanceCapabilityError):
        production._claim_consumed_production_acceptance_binding(
            executor,
            wrong_binding,
        )
    assert executor in production._EXECUTOR_STATES
    production._claim_consumed_production_acceptance_binding(executor, binding)
    assert executor not in production._EXECUTOR_STATES


def test_dropped_raw_executor_runs_weakref_emergency_cleanup(monkeypatch) -> None:
    backend = _Backend()
    executor = _executor(monkeypatch, backend)
    assert executor in production._EXECUTOR_STATES

    del executor
    for _ in range(3):
        gc.collect()

    assert backend.emergency_calls == 1


def test_revoke_from_another_thread_runs_process_bound_emergency(monkeypatch) -> None:
    backend = _Backend()
    executor = _executor(monkeypatch, backend)
    failures: list[BaseException] = []

    def revoke() -> None:
        try:
            production._revoke_production_acceptance_seal(executor)
        except BaseException as exc:  # pragma: no cover - assertion below
            failures.append(exc)

    thread = Thread(target=revoke)
    thread.start()
    thread.join()

    assert failures == []
    assert backend.emergency_calls == 1


def test_run_evidence_rejects_one_object_as_two_proofs() -> None:
    shared = object()
    with pytest.raises(ValueError, match="run evidence"):
        production._FixtureRunEvidence(
            classification="qualified",
            observation=_observation(),
            business_proof=shared,
            oracle_proof=shared,
            issuer=production._RUN_EVIDENCE_ISSUER,
        )
