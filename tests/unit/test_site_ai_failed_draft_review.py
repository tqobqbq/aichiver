from __future__ import annotations

from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
import socket
import subprocess
import sys
from threading import Thread

import pytest

from scripts import review_site_ai_failed_draft
from webarchiver.site_ai import failed_draft_review as failed_draft_review_module
from webarchiver.site_ai.candidate_review_isolation import (
    CandidateReviewCapabilityError,
    execute_isolated_report_candidate,
)
from webarchiver.site_ai.candidate_visibility import (
    CANDIDATE_VISIBILITY_ATTESTATION_PROFILE,
    CandidateVisibilityAttestationError,
    audit_candidate_visibility,
    attest_candidate_visibility,
    require_candidate_visibility_attestation,
)
from webarchiver.site_ai.failed_draft_review import (
    FAILED_DRAFT_REVIEW_PROFILE,
    FailedDraftCapabilityError,
    FailedDraftReadCapability,
    FailedDraftReportChanged,
    FailedDraftReviewError,
    FailedDraftSourceChanged,
    list_failed_report_candidate,
    open_failed_report_candidate,
    read_failed_report_candidate,
)
from webarchiver.site_ai.package_tree import (
    REGULAR_FILE_MODE,
    PackageTree,
    PackageTreeEntry,
)


def _tree(files: dict[str, bytes]) -> PackageTree:
    return PackageTree.from_entries(
        tuple(
            PackageTreeEntry(path, REGULAR_FILE_MODE, payload)
            for path, payload in files.items()
        )
    )


def _candidate_receipt(candidate: Path) -> dict[str, object]:
    tree = PackageTree.capture(candidate)
    return {
        "digest": tree.digest,
        "file_count": len(tree.entries),
        "bytes": sum(len(entry.data) for entry in tree.entries),
        "files": [entry.path for entry in tree.entries],
        "quality_signals": {
            "fetch_time": True,
            "durable_progress": True,
            "deduplication": True,
            "periodic_entrypoint": True,
            "artifact_handling": False,
        },
        "visibility_attestation": attest_candidate_visibility(
            tree,
            forbidden_values={
                "proxy_endpoint": ("http://127.0.0.1:29999",),
                "host_path": ("/private/evaluation/root",),
            },
        ),
    }


def _write_failed_report(
    root: Path,
    *,
    candidate_source: bytes = b"VALUE = 7\n",
) -> tuple[Path, Path, dict[str, object]]:
    candidate = root / "candidate"
    candidate.mkdir(parents=True)
    (candidate / "module.py").write_bytes(candidate_source)
    receipt = _candidate_receipt(candidate)
    report_document: dict[str, object] = {
        "profile": "webarchiver-site-ai-real-generation-v1",
        "round": "r117",
        "mode": "run",
        "harness_sha256": "a" * 64,
        "uses_real_llm": True,
        "status": "failed",
        "candidate_outcome": "failed_with_audited_draft",
        "workflow": {
            "status": "failed",
            "job_id": 1,
            "candidate": receipt,
        },
        "sections": {
            "preflight_receipt": {
                "profile": "webarchiver-site-ai-preflight-receipt-binding-v1",
                "status": "ready",
                "binding": "verified",
                "preflight_round": "r117-preflight",
                "report_sha256": "b" * 64,
                "harness_sha256": "a" * 64,
            },
            "database_cleanup": {
                "profile": "webarchiver-site-ai-database-cleanup-v1",
                "status": "ready",
                "database_absent": True,
                "roles_absent": True,
                "verified_role_count": 4,
            },
        },
    }
    report = root / "report.json"
    report.write_text(
        json.dumps(report_document, sort_keys=True),
        encoding="utf-8",
    )
    return report, candidate, report_document


def _rewrite_report(report: Path, document: dict[str, object]) -> None:
    report.write_text(json.dumps(document, sort_keys=True), encoding="utf-8")


@pytest.mark.parametrize("state", ("missing", "pending", "failed", "malformed"))
def test_failed_draft_capability_requires_verified_preflight_receipt(
    tmp_path: Path,
    state: str,
) -> None:
    report, _candidate, document = _write_failed_report(tmp_path)
    sections = document["sections"]
    assert isinstance(sections, dict)
    if state == "missing":
        sections.pop("preflight_receipt")
    else:
        receipt = sections["preflight_receipt"]
        assert isinstance(receipt, dict)
        if state == "pending":
            receipt["status"], receipt["binding"] = "pending", "pending"
        elif state == "failed":
            receipt["status"], receipt["binding"] = "failed", "failed"
        else:
            receipt["harness_sha256"] = "invalid"
    _rewrite_report(report, document)

    with pytest.raises(FailedDraftReviewError):
        with open_failed_report_candidate(report):
            pytest.fail("unverified report must not issue a capability")


def test_failed_no_candidate_never_issues_failed_draft_capability(
    tmp_path: Path,
) -> None:
    report, _candidate, document = _write_failed_report(tmp_path)
    document["candidate_outcome"] = "failed_no_candidate"
    _rewrite_report(report, document)

    with pytest.raises(FailedDraftReviewError):
        with open_failed_report_candidate(report):
            pytest.fail("no-candidate outcome must not issue a capability")


def test_candidate_visibility_attestation_binds_one_immutable_tree() -> None:
    tree = _tree(
        {
            "a.py": b"A = 1\n",
            "nested/b.py": b"B = 2\n",
        }
    )

    attestation = attest_candidate_visibility(tree)

    assert attestation["profile"] == CANDIDATE_VISIBILITY_ATTESTATION_PROFILE
    assert attestation["candidate_digest"] == tree.digest
    assert attestation["file_count"] == 2
    assert attestation["bytes"] == 12
    assert attestation["audit"] == {
        "profile": "webarchiver-model-visibility-audit-v2",
        "passed": True,
        "violation_count": 0,
        "category_counts": {},
        "detector_counts": {},
        "source_class_counts": {"model_authored_source": 2},
        "checked_sources": 2,
        "checked_chars": 12,
    }


def test_candidate_visibility_attestation_rejects_a_forbidden_value() -> None:
    tree = _tree({"module.py": b"PROXY = 'http://127.0.0.1:29999'\n"})

    raw = audit_candidate_visibility(
        tree,
        forbidden_values={
            "proxy_endpoint": ("http://127.0.0.1:29999",),
        },
    )
    audit = raw["audit"]
    assert isinstance(audit, dict)
    assert audit["passed"] is False
    assert audit["violation_count"] >= 1

    with pytest.raises(
        CandidateVisibilityAttestationError,
        match="candidate visibility attestation is invalid",
    ):
        attest_candidate_visibility(
            tree,
            forbidden_values={
                "proxy_endpoint": ("http://127.0.0.1:29999",),
            },
        )


@pytest.mark.parametrize(
    ("path", "replacement"),
    (
        (("candidate_digest",), "0" * 64),
        (("file_count",), 2),
        (("bytes",), 999),
        (("audit", "passed"), False),
        (("audit", "violation_count"), 1),
        (("audit", "category_counts"), {"proxy_endpoint": 1}),
        (("audit", "detector_counts"), {"exact_forbidden_literal": 1}),
        (("audit", "source_class_counts"), {"model_authored_source": 2}),
        (("audit", "checked_sources"), 2),
        (("audit", "checked_chars"), 999),
    ),
)
def test_candidate_visibility_attestation_rejects_unbound_or_failing_fields(
    path: tuple[str, ...],
    replacement: object,
) -> None:
    tree = _tree({"module.py": b"VALUE = 7\n"})
    attestation = attest_candidate_visibility(tree)
    target = attestation
    for key in path[:-1]:
        nested = target[key]
        assert isinstance(nested, dict)
        target = nested
    target[path[-1]] = replacement

    with pytest.raises(CandidateVisibilityAttestationError):
        require_candidate_visibility_attestation(
            attestation,
            candidate_digest=tree.digest,
            file_count=1,
            total_bytes=10,
        )


def test_failed_draft_capability_lists_and_reads_only_immutable_bytes(
    tmp_path: Path,
) -> None:
    report, candidate, document = _write_failed_report(tmp_path)
    receipt = document["workflow"]["candidate"]  # type: ignore[index]
    assert isinstance(receipt, dict)

    with open_failed_report_candidate(report) as capability:
        assert type(capability) is FailedDraftReadCapability
        assert repr(capability) == "<FailedDraftReadCapability>"
        assert not hasattr(capability, "path")
        listing = list_failed_report_candidate(capability)
        assert listing.profile == FAILED_DRAFT_REVIEW_PROFILE
        assert listing.candidate_digest == receipt["digest"]
        assert listing.file_count == 1
        assert listing.total_bytes == 10
        assert tuple(file.path for file in listing.files) == ("module.py",)
        assert read_failed_report_candidate(capability, "module.py") == b"VALUE = 7\n"
        with pytest.raises(FailedDraftReviewError, match="file is unavailable"):
            read_failed_report_candidate(capability, "../module.py")

    assert (candidate / "module.py").read_bytes() == b"VALUE = 7\n"
    with pytest.raises(FailedDraftCapabilityError):
        list_failed_report_candidate(capability)


def test_failed_draft_capability_accepts_exact_attested_fallback_receipt(
    tmp_path: Path,
) -> None:
    report, _, document = _write_failed_report(tmp_path)
    workflow = document["workflow"]
    assert isinstance(workflow, dict)
    receipt = workflow["candidate"]
    assert isinstance(receipt, dict)
    del receipt["quality_signals"]
    receipt["source"] = "last_static_and_visibility_audited_draft"
    _rewrite_report(report, document)

    with open_failed_report_candidate(report) as capability:
        assert read_failed_report_candidate(capability, "module.py") == b"VALUE = 7\n"


def test_failed_draft_capability_cannot_enter_candidate_execution_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report, _, _ = _write_failed_report(tmp_path)
    executed = False

    def fail_execution(*_args: object, **_kwargs: object) -> int:
        nonlocal executed
        executed = True
        return 0

    monkeypatch.setattr(subprocess, "Popen", fail_execution)
    with open_failed_report_candidate(report) as capability:
        with pytest.raises(
            CandidateReviewCapabilityError,
            match="candidate review capability is unavailable",
        ):
            execute_isolated_report_candidate(
                capability,  # type: ignore[arg-type]
                [sys.executable, "-c", "pass"],
            )
    assert executed is False


def test_failed_draft_read_boundary_never_creates_process_or_network_socket(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report, _, _ = _write_failed_report(tmp_path)

    def forbidden(*_args: object, **_kwargs: object) -> object:
        pytest.fail("read-only failed-draft review used process or network authority")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    with open_failed_report_candidate(report) as capability:
        list_failed_report_candidate(capability)
        assert read_failed_report_candidate(capability, "module.py")


@pytest.mark.parametrize(
    ("path", "replacement"),
    (
        (("status",), "complete"),
        (("candidate_outcome",), "awaiting_review"),
        (("candidate_outcome",), "refused_with_audited_draft"),
        (("workflow", "status"), "awaiting_review"),
        (("sections", "database_cleanup", "status"), "failed"),
        (("sections", "database_cleanup", "database_absent"), False),
        (("sections", "database_cleanup", "roles_absent"), False),
        (("sections", "database_cleanup", "verified_role_count"), 3),
    ),
)
def test_failed_draft_gate_rejects_every_nonfailed_or_unclean_report(
    tmp_path: Path,
    path: tuple[str, ...],
    replacement: object,
) -> None:
    report, _, document = _write_failed_report(tmp_path)
    target = document
    for key in path[:-1]:
        nested = target[key]
        assert isinstance(nested, dict)
        target = nested
    target[path[-1]] = replacement
    _rewrite_report(report, document)

    with pytest.raises(
        FailedDraftReviewError,
        match="not ready for failed-draft review",
    ):
        with open_failed_report_candidate(report):
            pytest.fail("an ineligible report issued a failed-draft capability")


@pytest.mark.parametrize(
    "uses_real_llm",
    (None, False, 1),
    ids=("missing", "false", "integer-one"),
)
def test_failed_draft_gate_requires_exact_real_llm_attestation_before_candidate_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    uses_real_llm: object,
) -> None:
    report, _, document = _write_failed_report(tmp_path)
    if uses_real_llm is None:
        del document["uses_real_llm"]
    else:
        document["uses_real_llm"] = uses_real_llm
    _rewrite_report(report, document)
    monkeypatch.setattr(
        failed_draft_review_module,
        "_capture_tree_or_fixed_error",
        lambda *_args, **_kwargs: pytest.fail(
            "non-real failed report reached candidate tree capture"
        ),
    )

    with pytest.raises(
        FailedDraftReviewError,
        match=r"^real-generation report is not ready for failed-draft review$",
    ):
        with open_failed_report_candidate(report):
            pytest.fail("non-real failed report issued a review capability")


@pytest.mark.parametrize(
    "mutation",
    (
        "missing_attestation",
        "attestation_digest",
        "attestation_extra_key",
        "receipt_extra_key",
        "noncanonical_files",
    ),
)
def test_failed_draft_gate_rejects_unbound_or_noncanonical_receipts(
    tmp_path: Path,
    mutation: str,
) -> None:
    report, _, document = _write_failed_report(tmp_path)
    workflow = document["workflow"]
    assert isinstance(workflow, dict)
    receipt = workflow["candidate"]
    assert isinstance(receipt, dict)
    if mutation == "missing_attestation":
        del receipt["visibility_attestation"]
    elif mutation == "attestation_digest":
        attestation = receipt["visibility_attestation"]
        assert isinstance(attestation, dict)
        attestation["candidate_digest"] = "0" * 64
    elif mutation == "attestation_extra_key":
        attestation = receipt["visibility_attestation"]
        assert isinstance(attestation, dict)
        attestation["unexpected"] = True
    elif mutation == "receipt_extra_key":
        receipt["unexpected"] = True
    elif mutation == "noncanonical_files":
        receipt["file_count"] = 2
        receipt["files"] = ["z.py", "module.py"]
    _rewrite_report(report, document)

    with pytest.raises(FailedDraftReviewError):
        with open_failed_report_candidate(report):
            pytest.fail("an invalid receipt issued a failed-draft capability")


def test_failed_draft_gate_rejects_source_not_matching_inventory(
    tmp_path: Path,
) -> None:
    report, candidate, _ = _write_failed_report(tmp_path)
    (candidate / "undeclared.py").write_text("UNDECLARED = 1\n", encoding="utf-8")

    with pytest.raises(
        FailedDraftReviewError,
        match="does not match its declared inventory",
    ):
        with open_failed_report_candidate(report):
            pytest.fail("a changed source issued a failed-draft capability")


def test_failed_draft_context_rechecks_source_and_report_on_exit(
    tmp_path: Path,
) -> None:
    source_round = tmp_path / "source"
    source_round.mkdir()
    report, candidate, _ = _write_failed_report(source_round)
    with pytest.raises(FailedDraftSourceChanged, match="changed during"):
        with open_failed_report_candidate(report):
            (candidate / "module.py").write_text("VALUE = 8\n", encoding="utf-8")

    report_round = tmp_path / "report"
    report_round.mkdir()
    report, _, document = _write_failed_report(report_round)
    with pytest.raises(FailedDraftReportChanged, match="changed during"):
        with open_failed_report_candidate(report):
            document["message"] = "changed"
            _rewrite_report(report, document)


def test_failed_draft_capability_is_bound_to_issuing_thread(
    tmp_path: Path,
) -> None:
    report, _, _ = _write_failed_report(tmp_path)
    failures: list[BaseException] = []

    with open_failed_report_candidate(report) as capability:

        def cross_thread_read() -> None:
            try:
                list_failed_report_candidate(capability)
            except BaseException as exc:
                failures.append(exc)

        worker = Thread(target=cross_thread_read)
        worker.start()
        worker.join()

    assert len(failures) == 1
    assert isinstance(failures[0], FailedDraftCapabilityError)


def test_failed_draft_cli_has_fixed_list_and_read_operations_only(
    tmp_path: Path,
) -> None:
    report, _, document = _write_failed_report(tmp_path)
    workflow = document["workflow"]
    assert isinstance(workflow, dict)
    receipt = workflow["candidate"]
    assert isinstance(receipt, dict)

    listing_output = BytesIO()
    assert (
        review_site_ai_failed_draft.main(
            [str(report), "list"],
            output=listing_output,
        )
        == 0
    )
    listing = json.loads(listing_output.getvalue())
    assert listing["candidate_digest"] == receipt["digest"]
    assert listing["files"][0]["path"] == "module.py"

    source_output = BytesIO()
    assert (
        review_site_ai_failed_draft.main(
            [str(report), "read", "module.py"],
            output=source_output,
        )
        == 0
    )
    assert source_output.getvalue() == b"VALUE = 7\n"

    with pytest.raises(SystemExit) as network:
        review_site_ai_failed_draft.main(
            [str(report), "--allow-network", "list"],
            output=BytesIO(),
        )
    assert network.value.code == 2
    with pytest.raises(SystemExit) as command:
        review_site_ai_failed_draft.main(
            [str(report), "list", "--", "/usr/bin/true"],
            output=BytesIO(),
        )
    assert command.value.code == 2
