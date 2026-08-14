from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from scripts import accept_site_ai_awaiting_candidate as acceptance_cli
from webarchiver.site_ai import disposable_acceptance as acceptance_boundary
from webarchiver.site_ai.disposable_acceptance import (
    ACCEPTANCE_WALL_SECONDS,
    CLEANUP_SECONDS,
    GENERATION_TIMEOUT_SECONDS,
    QUALIFICATION_PLAN_PROBE_ATTEMPTS,
    QUALIFICATION_PLAN_PROBES_PER_ENTRY,
    SLICE_WALL_SECONDS,
    AcceptanceCleanup,
    AcceptanceIdentity,
    AcceptanceObservation,
    DisposableAcceptanceCapability,
    DisposableAcceptanceCapabilityError,
    DisposableAcceptanceError,
    DisposableAcceptanceUnavailable,
    admit_disposable_acceptance,
    execute_disposable_acceptance,
    write_receipt_exclusive,
)
from webarchiver.site_ai.package_tree import PackageTree
from webarchiver.site_ai.resolver_boundary import (
    resolver_cleanup_receipt,
    resolver_static_receipt,
    safe_resolver_config_generation_sha256,
)

_ACCEPTANCE_SOURCE_SET_SHA256 = "f" * 64


@pytest.fixture(autouse=True)
def _stable_acceptance_source_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        acceptance_boundary,
        "_current_acceptance_source_set_sha256",
        lambda: _ACCEPTANCE_SOURCE_SET_SHA256,
    )

    def require(expected_sha256: object) -> None:
        if expected_sha256 != _ACCEPTANCE_SOURCE_SET_SHA256:
            raise DisposableAcceptanceCapabilityError(
                "acceptance source set binding is unavailable"
            )

    monkeypatch.setattr(
        acceptance_boundary,
        "_require_current_acceptance_source_set",
        require,
    )


def _harness_sha256() -> str:
    harness = (
        Path(__file__).resolve().parents[2]
        / "scripts"
        / ("benchmark_site_ai_real_generation.py")
    )
    return hashlib.sha256(harness.read_bytes()).hexdigest()


def _report(tmp_path: Path, *, revised: bool = False) -> tuple[Path, PackageTree]:
    report_dir = tmp_path / "round"
    candidate_name = "candidate-after-review" if revised else "candidate"
    candidate = report_dir / candidate_name
    candidate.mkdir(parents=True)
    (candidate / "router.py").write_text(
        "def run(ctx, request):\n    return None\n",
        encoding="utf-8",
    )
    (candidate / "lifecycle.py").write_text(
        'LIMITS={"validation":{},"runtime":{}}\n'
        "def prepare(ctx):\n    return None\n"
        "def trial(ctx):\n    return None\n",
        encoding="utf-8",
    )
    tree = PackageTree.capture(candidate)
    declaration = {
        "digest": tree.digest,
        "file_count": len(tree.entries),
        "bytes": sum(len(entry.data) for entry in tree.entries),
        "files": [entry.path for entry in tree.entries],
    }
    workflow = {
        "status": "awaiting_review",
        "job_id": 9,
        candidate_name: declaration,
        "job": {
            "job_id": 9,
            "state": "awaiting_review",
            "candidate_digest": tree.digest,
            "claim_epoch": 4,
            "review": {
                "candidate_digest": tree.digest,
                "reviewed_epoch": 4,
                "matches_candidate": True,
            },
        },
    }
    harness = _harness_sha256()
    resolver_config = resolver_static_receipt()
    resolver_config_sha256 = safe_resolver_config_generation_sha256(resolver_config)
    assert resolver_config_sha256 is not None
    resolver_observation = {
        "status": "ready",
        "profile": "webarchiver-site-ai-resolver-observation-v1",
        "config_generation_sha256": resolver_config_sha256,
        "activation_id_sha256": "c" * 64,
        "fresh_daemon_observed": True,
        "service_active_observed": True,
        "main_pid_observed": True,
        "cgroup_membership_observed": True,
        "environment_file_absent_observed": True,
        "direct_dns_answer_observed": True,
        "mount_namespace_private_observed": True,
        "resolv_conf_read_only_observed": True,
        "getaddrinfo_observed": True,
        "application_dns_only": True,
        "connection_level_ssrf_closed": False,
        "proxy_secondary_resolution_pinned": False,
    }
    document = {
        "profile": "webarchiver-site-ai-real-generation-v1",
        "round": "r117",
        "mode": "run",
        "model": "gpt-5.6-luna",
        "reasoning_effort": "max",
        "generation_budget_profile": "time_only",
        "requested_limits": {"timeout_seconds": GENERATION_TIMEOUT_SECONDS},
        "harness_sha256": harness,
        "apex_id": 1,
        "uses_real_llm": True,
        "status": "complete",
        "candidate_outcome": "awaiting_review",
        "workflow": workflow,
        "sections": {
            "preflight_receipt": {
                "profile": "webarchiver-site-ai-preflight-receipt-binding-v1",
                "status": "ready",
                "binding": "verified",
                "preflight_round": "r117-preflight",
                "report_sha256": "b" * 64,
                "harness_sha256": harness,
            },
            "database_cleanup": {
                "profile": "webarchiver-site-ai-database-cleanup-v1",
                "status": "ready",
                "database_absent": True,
                "roles_absent": True,
                "verified_role_count": 4,
            },
            "resolver_config_generation": resolver_config,
            "resolver_observation": resolver_observation,
            "resolver_cleanup": resolver_cleanup_receipt(ready=True),
        },
    }
    report = report_dir / "report.json"
    report.write_text(json.dumps(document), encoding="utf-8")
    return report, tree


def _identity() -> AcceptanceIdentity:
    return AcceptanceIdentity(
        round="r117",
        model="gpt-5.6-luna",
        reasoning_effort="max",
    )


def _cleanup(**changes: object) -> AcceptanceCleanup:
    values: dict[str, object] = {
        "database_absent": True,
        "roles_absent": True,
        "verified_role_count": 4,
        "candidate_absent": True,
        "release_absent": True,
        "runtime_root_absent": True,
        "invocation_root_absent": True,
        "artifact_root_absent": True,
        "cgroup_empty": True,
        "processes_absent": True,
        "sockets_absent": True,
        "accepted_ref_unchanged": True,
        "runtime_pointer_unchanged": True,
    }
    values.update(changes)
    return AcceptanceCleanup(**values)  # type: ignore[arg-type]


def _observation(**changes: object) -> AcceptanceObservation:
    values: dict[str, object] = {
        "production_runtime": True,
        "targets_exercised": 3,
        "qualification_plan_probe_attempts": 6,
        "successful_qualification_plan_probe_attempts": 6,
        "durable_content": True,
        "fetch_time": True,
        "new_table_count": 2,
        "saved_row_count": 5,
    }
    values.update(changes)
    return AcceptanceObservation(**values)  # type: ignore[arg-type]


class _Executor:
    def __init__(
        self,
        *,
        observation: AcceptanceObservation | None = None,
        cleanup: AcceptanceCleanup | None = None,
        fail: bool = False,
    ) -> None:
        self.observation = observation or _observation()
        self.cleanup_proof = cleanup or _cleanup()
        self.fail = fail
        self.requests = []
        self.cleanup_calls = 0

    def run_rollback_only(self, request):
        self.requests.append(request)
        if self.fail:
            raise RuntimeError("sensitive production failure")
        return self.observation

    def cleanup(self):
        self.cleanup_calls += 1
        return self.cleanup_proof


def test_report_bound_capability_is_opaque_one_use_and_fixes_all_budgets(
    tmp_path: Path,
) -> None:
    report, candidate = _report(tmp_path, revised=True)
    executor = _Executor()

    with pytest.raises(DisposableAcceptanceCapabilityError):
        DisposableAcceptanceCapability()
    with admit_disposable_acceptance(report, identity=_identity()) as capability:
        assert type(capability) is DisposableAcceptanceCapability
        assert repr(capability) == "<DisposableAcceptanceCapability>"
        assert not hasattr(capability, "path")
        receipt = execute_disposable_acceptance(capability, executor)
        with pytest.raises(DisposableAcceptanceCapabilityError):
            execute_disposable_acceptance(capability, executor)

    assert len(executor.requests) == 1
    request = executor.requests[0]
    assert request.candidate == candidate
    assert (
        request.qualification_plan_probe_attempts
        == QUALIFICATION_PLAN_PROBE_ATTEMPTS
        == 6
    )
    assert (
        request.qualification_plan_probes_per_entry
        == QUALIFICATION_PLAN_PROBES_PER_ENTRY
        == 2
    )
    assert request.wall_seconds == ACCEPTANCE_WALL_SECONDS == 120.0
    assert request.slice_wall_seconds == SLICE_WALL_SECONDS == 30.0
    assert request.cleanup_seconds == CLEANUP_SECONDS == 30.0
    assert executor.cleanup_calls == 1
    assert receipt["status"] == "complete"
    assert receipt["verdict"] == "not_qualified"
    assert receipt["production_attestation"] == "not_verified"
    assert receipt["formal_acceptance_performed"] is False
    assert receipt["publication_exercised"] is False
    assert receipt["binding"]["acceptance_source_set_profile"] == (
        "webarchiver-site-ai-acceptance-source-set-v2"
    )
    assert receipt["binding"]["acceptance_source_set_sha256"] == (
        _ACCEPTANCE_SOURCE_SET_SHA256
    )
    assert "candidate" not in receipt
    encoded = json.dumps(receipt, ensure_ascii=True)
    assert "pixiv" not in encoded
    assert "マリア" not in encoded


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("round", "r118"),
        ("model", "gpt-5.6-terra"),
        ("reasoning_effort", "ultra"),
    ],
)
def test_identity_mismatch_rejects_before_executor(
    tmp_path: Path,
    field: str,
    value: str,
) -> None:
    report, _ = _report(tmp_path)
    values = {
        "round": "r117",
        "model": "gpt-5.6-luna",
        "reasoning_effort": "max",
    }
    values[field] = value
    executor = _Executor()
    with pytest.raises(DisposableAcceptanceError):
        with admit_disposable_acceptance(
            report,
            identity=AcceptanceIdentity(**values),
        ):
            pytest.fail("mismatched report obtained an execution capability")
    assert executor.requests == []


def test_timeout_preflight_and_candidate_digest_tampering_fail_closed(
    tmp_path: Path,
) -> None:
    mutators = (
        lambda document: document["requested_limits"].__setitem__(
            "timeout_seconds", 5_399
        ),
        lambda document: document["sections"]["preflight_receipt"].__setitem__(
            "binding", "pending"
        ),
        lambda document: document["workflow"]["job"].__setitem__(
            "candidate_digest", "0" * 64
        ),
    )
    for index, mutate in enumerate(mutators):
        root = tmp_path / str(index)
        report, _ = _report(root)
        document = json.loads(report.read_text(encoding="utf-8"))
        mutate(document)
        report.write_text(json.dumps(document), encoding="utf-8")
        with pytest.raises(DisposableAcceptanceError):
            with admit_disposable_acceptance(report, identity=_identity()):
                pytest.fail("tampered report obtained an execution capability")


def test_cleanup_failure_forces_inconclusive_and_never_qualified(
    tmp_path: Path,
) -> None:
    report, _ = _report(tmp_path)
    executor = _Executor(cleanup=_cleanup(cgroup_empty=False))
    with admit_disposable_acceptance(report, identity=_identity()) as capability:
        receipt = execute_disposable_acceptance(capability, executor)
    assert receipt["status"] == "cleanup_failed"
    assert receipt["verdict"] == "inconclusive"
    assert receipt["cleanup"]["status"] == "failed"
    assert receipt["publication_exercised"] is False


def test_execution_failure_is_redacted_but_cleanup_still_runs(
    tmp_path: Path,
) -> None:
    report, _ = _report(tmp_path)
    executor = _Executor(fail=True)
    with admit_disposable_acceptance(report, identity=_identity()) as capability:
        receipt = execute_disposable_acceptance(capability, executor)
    assert executor.cleanup_calls == 1
    assert receipt["status"] == "failed"
    assert receipt["verdict"] == "inconclusive"
    assert "sensitive production failure" not in json.dumps(receipt)


def test_receipt_writer_never_overwrites_or_follows_output(tmp_path: Path) -> None:
    output = tmp_path / "receipt.json"
    receipt = {"status": "complete", "publication_exercised": False}
    write_receipt_exclusive(output, receipt)
    before = output.read_bytes()
    with pytest.raises(FileExistsError):
        write_receipt_exclusive(output, {"status": "different"})
    assert output.read_bytes() == before

    target = tmp_path / "target.json"
    target.write_text("preserve", encoding="ascii")
    link = tmp_path / "link.json"
    link.symlink_to(target)
    with pytest.raises(FileExistsError):
        write_receipt_exclusive(link, receipt)
    assert target.read_text(encoding="ascii") == "preserve"


def test_cli_surface_has_no_network_candidate_or_budget_authority() -> None:
    parser = acceptance_cli.build_parser()
    option_strings = {
        option for action in parser._actions for option in action.option_strings
    }
    assert option_strings == {
        "-h",
        "--help",
        "--round",
        "--model",
        "--effort",
        "--output",
        "--compact",
    }
    forbidden = {
        "--candidate",
        "--url",
        "--topic",
        "--subject",
        "--proxy",
        "--allow-network",
        "--command",
        "--sql",
        "--max-fetches",
        "--max-seconds",
        "--timeout-seconds",
    }
    assert option_strings.isdisjoint(forbidden)


def test_cli_writes_only_receipt_and_keeps_stdout_value_free(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    report, _ = _report(tmp_path)
    output = tmp_path / "receipt.json"
    executor = _Executor()
    monkeypatch.setattr(
        acceptance_cli,
        "build_production_disposable_executor",
        lambda: executor,
    )
    result = acceptance_cli.main(
        [
            str(report),
            "--round",
            "r117",
            "--model",
            "gpt-5.6-luna",
            "--effort",
            "max",
            "--output",
            str(output),
            "--compact",
        ]
    )
    streams = capsys.readouterr()
    assert result == 2
    assert streams.out == ""
    assert streams.err == ""
    receipt = json.loads(output.read_text(encoding="ascii"))
    assert receipt["verdict"] == "not_qualified"
    assert receipt["production_attestation"] == "not_verified"
    assert receipt["publication_exercised"] is False


def test_cli_adapter_unavailable_writes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    report, _ = _report(tmp_path)
    output = tmp_path / "receipt.json"
    monkeypatch.setattr(
        acceptance_cli,
        "build_production_disposable_executor",
        lambda: (_ for _ in ()).throw(DisposableAcceptanceUnavailable("secret")),
    )
    assert (
        acceptance_cli.main(
            [
                str(report),
                "--round",
                "r117",
                "--model",
                "gpt-5.6-luna",
                "--effort",
                "max",
                "--output",
                str(output),
            ]
        )
        == 3
    )
    streams = capsys.readouterr()
    assert streams.out == ""
    assert streams.err == ""
    assert not output.exists()


def test_same_process_forge_surface_is_absent_and_builder_fails_closed() -> None:
    forbidden = {
        "_PRODUCTION_ISSUER",
        "_ProductionEvidenceIssuer",
        "_register_production_executor",
        "_seal_production_observation",
        "_seal_production_cleanup",
        "_consume_observation_seal",
        "_consume_cleanup_seal",
    }
    assert all(not hasattr(acceptance_boundary, name) for name in forbidden)
    with pytest.raises(DisposableAcceptanceUnavailable):
        acceptance_boundary.build_production_disposable_executor()


def test_production_qualification_cannot_be_directly_issued_from_binding() -> None:
    binding = acceptance_boundary._ProductionQualificationBinding(
        generation_report_sha256="a" * 64,
        harness_sha256="b" * 64,
        acceptance_source_set_sha256=_ACCEPTANCE_SOURCE_SET_SHA256,
        candidate_digest="c" * 64,
        target_spec_sha256="d" * 64,
        acceptance_contract_sha256=(
            acceptance_boundary._PRODUCTION_ACCEPTANCE_CONTRACT_SHA256
        ),
    )
    assert not hasattr(acceptance_boundary, "_issue_production_qualification")
    with pytest.raises(DisposableAcceptanceCapabilityError):
        acceptance_boundary._issue_production_qualification_from_attested_binding(
            binding,
            executor=object(),
        )


def test_freely_constructed_binding_is_not_active_callback_authority() -> None:
    binding = acceptance_boundary._ProductionQualificationBinding(
        generation_report_sha256="a" * 64,
        harness_sha256="b" * 64,
        acceptance_source_set_sha256=_ACCEPTANCE_SOURCE_SET_SHA256,
        candidate_digest="c" * 64,
        target_spec_sha256="d" * 64,
        acceptance_contract_sha256=(
            acceptance_boundary._PRODUCTION_ACCEPTANCE_CONTRACT_SHA256
        ),
    )
    with pytest.raises(DisposableAcceptanceCapabilityError):
        acceptance_boundary._claim_active_production_qualification_binding(binding)


def test_perfect_custom_self_report_and_cleanup_cannot_mint_qualification(
    tmp_path: Path,
) -> None:
    report, _ = _report(tmp_path)
    executor = _Executor(observation=_observation(), cleanup=_cleanup())
    with admit_disposable_acceptance(report, identity=_identity()) as capability:
        receipt = execute_disposable_acceptance(capability, executor)

    assert receipt["status"] == "complete"
    assert receipt["verdict"] == "not_qualified"
    assert receipt["production_attestation"] == "not_verified"
    assert acceptance_boundary._PRODUCTION_QUALIFICATIONS == {}


def test_serialized_qualified_receipt_and_constructed_binding_are_not_authority() -> (
    None
):
    forged_receipt = {
        "verdict": "qualified",
        "production_attestation": "verified",
    }
    binding = acceptance_boundary._ProductionQualificationBinding(
        generation_report_sha256="a" * 64,
        harness_sha256="b" * 64,
        acceptance_source_set_sha256=_ACCEPTANCE_SOURCE_SET_SHA256,
        candidate_digest="c" * 64,
        target_spec_sha256="d" * 64,
        acceptance_contract_sha256=(
            acceptance_boundary._PRODUCTION_ACCEPTANCE_CONTRACT_SHA256
        ),
    )
    assert json.loads(json.dumps(forged_receipt))["verdict"] == "qualified"
    with pytest.raises(DisposableAcceptanceCapabilityError):
        acceptance_boundary._consume_production_qualification(
            binding,
            lambda _binding: pytest.fail("constructed binding unlocked matrix"),
        )
    with pytest.raises(DisposableAcceptanceCapabilityError):
        acceptance_boundary._consume_production_qualification(
            forged_receipt,
            lambda _binding: pytest.fail("receipt JSON unlocked matrix"),
        )


def _binding_for_capability(
    capability: DisposableAcceptanceCapability,
) -> object:
    state = acceptance_boundary._peek_capability_state(capability)
    return acceptance_boundary._ProductionQualificationBinding(
        generation_report_sha256=state.report_sha256,
        harness_sha256=state.harness_sha256,
        acceptance_source_set_sha256=state.acceptance_source_set_sha256,
        candidate_digest=state.candidate.digest,
        target_spec_sha256=acceptance_boundary._TARGET_SPEC_SHA256,
        acceptance_contract_sha256=(
            acceptance_boundary._PRODUCTION_ACCEPTANCE_CONTRACT_SHA256
        ),
    )


def test_source_set_drift_revokes_live_report_capability(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report, _ = _report(tmp_path)
    observed = iter((_ACCEPTANCE_SOURCE_SET_SHA256, "e" * 64))
    monkeypatch.setattr(
        acceptance_boundary,
        "_current_acceptance_source_set_sha256",
        lambda: next(observed),
    )

    with pytest.raises(
        DisposableAcceptanceError,
        match="source set changed",
    ):
        with admit_disposable_acceptance(report, identity=_identity()) as capability:
            assert capability in acceptance_boundary._CAPABILITIES

    assert acceptance_boundary._CAPABILITIES == {}
    assert acceptance_boundary._PRODUCTION_ADMISSIONS == {}
    assert acceptance_boundary._CAPABILITY_PRODUCTION_ADMISSIONS == {}


def test_source_set_drift_after_admission_issue_revokes_every_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report, _ = _report(tmp_path)
    executor = object()
    with admit_disposable_acceptance(report, identity=_identity()) as capability:
        binding = _binding_for_capability(capability)
        checks = 0

        def require(_expected: object) -> None:
            nonlocal checks
            checks += 1
            if checks == 2:
                raise DisposableAcceptanceCapabilityError(
                    "acceptance source set binding is unavailable"
                )

        monkeypatch.setattr(
            acceptance_boundary,
            "_require_current_acceptance_source_set",
            require,
        )
        with pytest.raises(DisposableAcceptanceCapabilityError):
            acceptance_boundary._issue_production_admission(
                capability,
                executor=executor,
                binding=binding,
            )
        assert capability not in acceptance_boundary._CAPABILITY_PRODUCTION_ADMISSIONS
        assert acceptance_boundary._PRODUCTION_ADMISSIONS == {}


def test_source_set_drift_after_admission_claim_revokes_transfer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report, _ = _report(tmp_path)
    executor = object()
    with admit_disposable_acceptance(report, identity=_identity()) as capability:
        binding = _binding_for_capability(capability)
        token = acceptance_boundary._issue_production_admission(
            capability,
            executor=executor,
            binding=binding,
        )
        checks = 0

        def require(_expected: object) -> None:
            nonlocal checks
            checks += 1
            if checks == 2:
                raise DisposableAcceptanceCapabilityError(
                    "acceptance source set binding is unavailable"
                )

        monkeypatch.setattr(
            acceptance_boundary,
            "_require_current_acceptance_source_set",
            require,
        )
        with pytest.raises(DisposableAcceptanceCapabilityError):
            acceptance_boundary._claim_production_admission_for_executor(
                token,
                executor=executor,
                binding=binding,
            )
        assert token not in acceptance_boundary._PRODUCTION_ADMISSIONS
        assert capability not in acceptance_boundary._CAPABILITY_PRODUCTION_ADMISSIONS


def test_source_set_drift_during_capability_transfer_consumes_and_revokes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report, _ = _report(tmp_path)
    executor = object()
    with admit_disposable_acceptance(report, identity=_identity()) as capability:
        binding = _binding_for_capability(capability)
        token = acceptance_boundary._issue_production_admission(
            capability,
            executor=executor,
            binding=binding,
        )
        acceptance_boundary._claim_production_admission_for_executor(
            token,
            executor=executor,
            binding=binding,
        )
        checks = 0

        def require(_expected: object) -> None:
            nonlocal checks
            checks += 1
            if checks == 2:
                raise DisposableAcceptanceCapabilityError(
                    "acceptance source set binding is unavailable"
                )

        monkeypatch.setattr(
            acceptance_boundary,
            "_require_current_acceptance_source_set",
            require,
        )
        with pytest.raises(DisposableAcceptanceCapabilityError):
            acceptance_boundary._consume_capability(capability)
        assert capability not in acceptance_boundary._CAPABILITIES
        assert token not in acceptance_boundary._PRODUCTION_ADMISSIONS
        assert capability not in acceptance_boundary._CAPABILITY_PRODUCTION_ADMISSIONS


def test_revoke_clears_orphaned_capability_to_admission_mapping(
    tmp_path: Path,
) -> None:
    report, _ = _report(tmp_path)
    executor = object()
    with admit_disposable_acceptance(report, identity=_identity()) as capability:
        binding = _binding_for_capability(capability)
        token = acceptance_boundary._issue_production_admission(
            capability,
            executor=executor,
            binding=binding,
        )
        with acceptance_boundary._CAPABILITY_LOCK:
            acceptance_boundary._PRODUCTION_ADMISSIONS.pop(token)
        assert (
            acceptance_boundary._CAPABILITY_PRODUCTION_ADMISSIONS.get(capability)
            is token
        )

        acceptance_boundary._revoke_production_admission(token)

        assert capability not in acceptance_boundary._CAPABILITY_PRODUCTION_ADMISSIONS
        assert token not in acceptance_boundary._PRODUCTION_ADMISSIONS


def test_source_set_drift_consumes_qualification_before_callback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    binding = acceptance_boundary._ProductionQualificationBinding(
        generation_report_sha256="a" * 64,
        harness_sha256="b" * 64,
        acceptance_source_set_sha256=_ACCEPTANCE_SOURCE_SET_SHA256,
        candidate_digest="c" * 64,
        target_spec_sha256="d" * 64,
        acceptance_contract_sha256=(
            acceptance_boundary._PRODUCTION_ACCEPTANCE_CONTRACT_SHA256
        ),
    )
    nonce = b"n" * 32
    capability = acceptance_boundary._ProductionQualification(
        acceptance_boundary._PRODUCTION_QUALIFICATION_ISSUER,
        nonce,
    )
    acceptance_boundary._PRODUCTION_QUALIFICATIONS[capability] = (
        acceptance_boundary._ProductionQualificationState(
            owner_pid=acceptance_boundary.os.getpid(),
            owner_thread=acceptance_boundary.current_thread(),
            nonce=nonce,
            binding=binding,
        )
    )
    called = False

    def reject(_expected: object) -> None:
        raise DisposableAcceptanceCapabilityError(
            "acceptance source set binding is unavailable"
        )

    def callback(_binding: object) -> None:
        nonlocal called
        called = True

    monkeypatch.setattr(
        acceptance_boundary,
        "_require_current_acceptance_source_set",
        reject,
    )
    with pytest.raises(DisposableAcceptanceCapabilityError):
        acceptance_boundary._consume_production_qualification(
            capability,
            callback,
        )

    assert called is False
    assert capability not in acceptance_boundary._PRODUCTION_QUALIFICATIONS
    assert acceptance_boundary._ACTIVE_PRODUCTION_BINDINGS == {}
