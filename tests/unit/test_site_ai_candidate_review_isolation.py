from __future__ import annotations

import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from threading import Thread
import time

import pytest

from scripts import (
    review_site_ai_awaiting_candidate,
    review_site_ai_report_candidate,
)
from webarchiver.site_ai import candidate_review_isolation as isolation_module
from webarchiver.site_ai.candidate_review_isolation import (
    AWAITING_CANDIDATE_READ_MAX_BYTES,
    AWAITING_CANDIDATE_READ_PROFILE,
    AwaitingCandidateCapabilityError,
    AwaitingCandidateReadCapability,
    AwaitingCandidateListing,
    CandidateReviewCapability,
    CandidateReviewCapabilityError,
    CandidateReviewCopyChanged,
    CandidateReviewExecutionError,
    CandidateReviewExecutionTimeout,
    CandidateReviewIsolationError,
    CandidateReviewOsIsolationUnavailable,
    CandidateReviewReportChanged,
    CandidateReviewSourceChanged,
    REAL_GENERATION_REPORT_PROFILE,
    REVIEW_CANDIDATE_ROOT_ENV,
    REVIEW_EXECUTION_ISOLATION_PROFILE,
    REVIEW_EXECUTION_NETWORK_ALLOWED_PROFILE,
    REVIEW_ISOLATION_PROFILE_ENV,
    execute_isolated_report_candidate,
    isolated_report_candidate,
    list_awaiting_report_candidate,
    open_awaiting_report_candidate,
    read_awaiting_report_candidate,
)
from webarchiver.site_ai.package_tree import PackageTree
from webarchiver.site_ai.resolver_boundary import (
    resolver_cleanup_receipt,
    resolver_static_receipt,
    safe_resolver_config_generation_sha256,
)

_DELETE = object()


def _export_candidate(
    report_dir: Path,
    *,
    name: str = "candidate",
    source: str = "VALUE = 7\n",
) -> tuple[Path, dict[str, object]]:
    candidate = report_dir / name
    candidate.mkdir(parents=True)
    (candidate / "model.py").write_text(source, encoding="utf-8")
    tree = PackageTree.capture(candidate)
    declaration: dict[str, object] = {
        "digest": tree.digest,
        "file_count": len(tree.entries),
        "bytes": sum(len(entry.data) for entry in tree.entries),
        "files": [entry.path for entry in tree.entries],
        "quality_signals": {
            "fetch_time": True,
            "durable_progress": True,
            "deduplication": True,
            "periodic_entrypoint": True,
            "artifact_handling": True,
        },
    }
    return candidate, declaration


def _write_report(
    report_dir: Path,
    workflow: dict[str, object],
) -> Path:
    workflow = dict(workflow)
    declaration = workflow.get("candidate-after-review")
    if not isinstance(declaration, dict):
        revision = workflow.get("revision")
        declaration = (
            revision.get("candidate-after-review")
            if isinstance(revision, dict)
            else None
        )
    if not isinstance(declaration, dict):
        declaration = workflow.get("candidate")
    assert isinstance(declaration, dict)
    digest = declaration["digest"]
    assert isinstance(digest, str)
    resolver_config = resolver_static_receipt()
    resolver_config_sha256 = safe_resolver_config_generation_sha256(
        resolver_config
    )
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
    workflow.setdefault("status", "awaiting_review")
    workflow.setdefault("job_id", 1)
    workflow.setdefault(
        "job",
        {
            "job_id": 1,
            "state": "awaiting_review",
            "candidate_digest": digest,
            "claim_epoch": 1,
            "review": {
                "candidate_digest": digest,
                "reviewed_epoch": 1,
                "matches_candidate": True,
            },
        },
    )
    report = report_dir / "report.json"
    report.write_text(
        json.dumps(
            {
                "profile": REAL_GENERATION_REPORT_PROFILE,
                "round": "r117",
                "mode": "run",
                "harness_sha256": "a" * 64,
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
                        "harness_sha256": "a" * 64,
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
        ),
        encoding="utf-8",
    )
    return report


def _processes_with_cmdline_marker(marker: str) -> list[int]:
    survivors: list[int] = []
    for process_dir in Path("/proc").iterdir():
        if not process_dir.name.isdigit():
            continue
        try:
            command = (process_dir / "cmdline").read_bytes()
        except OSError:
            continue
        if marker.encode() in command:
            survivors.append(int(process_dir.name))
    return survivors


def test_isolated_report_candidate_executes_only_through_opaque_one_use_capability(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_dir = tmp_path / "r90"
    source, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    before = PackageTree.capture(source)
    temporary_parent = tmp_path / "review-roots"
    temporary_parent.mkdir()
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "host-value")
    monkeypatch.setenv(REVIEW_CANDIDATE_ROOT_ENV, "/host/candidate")
    child = (
        "import importlib.util, os, pathlib, sys; "
        "candidate=pathlib.Path.cwd(); "
        "spec=importlib.util.spec_from_file_location('reviewed_model', candidate/'model.py'); "
        "module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module); "
        "ok=(candidate==pathlib.Path('/candidate') and module.VALUE==7 "
        "and os.environ.get('WEBARCHIVER_SITE_AI_REVIEW_CANDIDATE_ROOT')=='/candidate' "
        "and os.environ.get('PYTHONDONTWRITEBYTECODE')=='1' "
        "and os.environ.get('PYTHONPYCACHEPREFIX')=='/tmp/pycache' "
        "and os.environ.get('PYTHONSAFEPATH')=='1' "
        "and os.environ.get('WEBARCHIVER_SITE_AI_REVIEW_ISOLATION_PROFILE')==sys.argv[1]); "
        "sys.exit(0 if ok else 90)"
    )

    with isolated_report_candidate(
        report,
        temporary_parent=temporary_parent,
    ) as capability:
        assert type(capability) is CandidateReviewCapability
        assert repr(capability) == "<CandidateReviewCapability>"
        assert not hasattr(capability, "path")
        assert (
            execute_isolated_report_candidate(
                capability,
                [sys.executable, "-c", child, REVIEW_EXECUTION_ISOLATION_PROFILE],
            )
            == 0
        )

    assert list(temporary_parent.iterdir()) == []
    assert PackageTree.capture(source) == before
    assert not (source / "__pycache__").exists()
    assert os.environ["PYTHONDONTWRITEBYTECODE"] == "host-value"
    assert os.environ[REVIEW_CANDIDATE_ROOT_ENV] == "/host/candidate"


def test_isolated_report_candidate_prefers_declared_post_revision_candidate(
    tmp_path: Path,
) -> None:
    report_dir = tmp_path / "round"
    _, initial = _export_candidate(report_dir, source="VALUE = 'initial'\n")
    _, revised = _export_candidate(
        report_dir,
        name="candidate-after-review",
        source="VALUE = 'revised'\n",
    )
    report = _write_report(
        report_dir,
        {"candidate": initial, "candidate-after-review": revised},
    )
    with isolated_report_candidate(report) as capability:
        assert (
            execute_isolated_report_candidate(
                capability,
                [
                    sys.executable,
                    "-c",
                    "import pathlib,sys; sys.exit(0 if "
                    "pathlib.Path('model.py').read_text(encoding='utf-8')"
                    "==\"VALUE = 'revised'\\n\" else 92)",
                ],
            )
            == 0
        )


def test_awaiting_review_read_capability_lists_and_reads_only_bounded_ranges(
    tmp_path: Path,
) -> None:
    report_dir = tmp_path / "round"
    source, declaration = _export_candidate(
        report_dir,
        source="VALUE = 'immutable review source'\n",
    )
    (source / "nested.txt").parent.mkdir(exist_ok=True)
    (source / "nested.txt").write_bytes(b"0123456789")
    tree = PackageTree.capture(source)
    declaration = {
        **declaration,
        "digest": tree.digest,
        "file_count": len(tree.entries),
        "bytes": sum(len(entry.data) for entry in tree.entries),
        "files": [entry.path for entry in tree.entries],
    }
    report = _write_report(report_dir, {"candidate": declaration})

    with open_awaiting_report_candidate(report) as capability:
        listing = list_awaiting_report_candidate(capability)
        assert type(listing) is AwaitingCandidateListing
        assert listing.profile == AWAITING_CANDIDATE_READ_PROFILE
        assert listing.file_count == 2
        assert listing.total_bytes == sum(item.byte_count for item in listing.files)
        assert tuple(item.path for item in listing.files) == (
            "model.py",
            "nested.txt",
        )
        assert not hasattr(listing, "candidate_digest")
        assert (
            read_awaiting_report_candidate(
                capability,
                "nested.txt",
                offset=3,
                max_bytes=4,
            )
            == b"3456"
        )
        assert (
            read_awaiting_report_candidate(
                capability,
                "nested.txt",
                offset=3,
                max_bytes=4,
            )
            == b"3456"
        )
        assert (
            read_awaiting_report_candidate(
                capability,
                "nested.txt",
                offset=10,
                max_bytes=1,
            )
            == b""
        )


def test_awaiting_read_capability_has_no_execution_or_setup_authority(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})

    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("read-only awaiting review reached execution setup")

    monkeypatch.setattr(isolation_module, "_materialize_tree", forbidden)
    monkeypatch.setattr(isolation_module, "_write_private_config", forbidden)
    monkeypatch.setattr(isolation_module, "_sanitized_resolver_config", forbidden)
    monkeypatch.setattr(isolation_module, "_run_process_group", forbidden)

    with open_awaiting_report_candidate(report) as capability:
        assert type(capability) is AwaitingCandidateReadCapability
        assert repr(capability) == "<AwaitingCandidateReadCapability>"
        assert not hasattr(capability, "path")
        with pytest.raises(
            CandidateReviewCapabilityError,
            match=r"^candidate review capability is unavailable$",
        ):
            execute_isolated_report_candidate(  # type: ignore[arg-type]
                capability,
                [sys.executable, "-c", "pass"],
                allow_network=True,
            )
        assert (
            read_awaiting_report_candidate(
                capability,
                "model.py",
                offset=0,
                max_bytes=5,
            )
            == b"VALUE"
        )


def test_awaiting_read_capability_rejects_forgery_cross_thread_and_replay(
    tmp_path: Path,
) -> None:
    report_dir = tmp_path / "round"
    source, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    observed: list[BaseException] = []

    with pytest.raises(
        AwaitingCandidateCapabilityError,
        match=r"^awaiting-candidate read capability is unavailable$",
    ):
        AwaitingCandidateReadCapability()
    with pytest.raises(
        AwaitingCandidateCapabilityError,
        match=r"^awaiting-candidate read capability is unavailable$",
    ):
        list_awaiting_report_candidate(source)  # type: ignore[arg-type]

    with open_awaiting_report_candidate(report) as capability:

        def read_from_other_thread() -> None:
            try:
                read_awaiting_report_candidate(
                    capability,
                    "model.py",
                    offset=0,
                    max_bytes=1,
                )
            except BaseException as exc:
                observed.append(exc)

        thread = Thread(target=read_from_other_thread)
        thread.start()
        thread.join(timeout=5)
        assert thread.is_alive() is False
        assert len(observed) == 1
        assert isinstance(observed[0], AwaitingCandidateCapabilityError)
        assert list_awaiting_report_candidate(capability).file_count == 1

    with pytest.raises(
        AwaitingCandidateCapabilityError,
        match=r"^awaiting-candidate read capability is unavailable$",
    ):
        read_awaiting_report_candidate(
            capability,
            "model.py",
            offset=0,
            max_bytes=1,
        )


@pytest.mark.parametrize(
    ("relative_path", "offset", "max_bytes"),
    (
        ("../model.py", 0, 1),
        ("missing.py", 0, 1),
        ("model.py", True, 1),
        ("model.py", -1, 1),
        ("model.py", 1 << 63, 1),
        ("model.py", 0, True),
        ("model.py", 0, 0),
        ("model.py", 0, AWAITING_CANDIDATE_READ_MAX_BYTES + 1),
    ),
)
def test_awaiting_review_read_capability_rejects_unbounded_or_invalid_reads(
    tmp_path: Path,
    relative_path: str,
    offset: int,
    max_bytes: int,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    with open_awaiting_report_candidate(report) as capability:
        with pytest.raises(CandidateReviewIsolationError):
            read_awaiting_report_candidate(
                capability,
                relative_path,
                offset=offset,
                max_bytes=max_bytes,
            )


def test_awaiting_review_read_cli_uses_final_candidate_and_requires_bounds(
    tmp_path: Path,
) -> None:
    report_dir = tmp_path / "round"
    _, initial = _export_candidate(report_dir, source="INITIAL\n")
    revised_source, revised = _export_candidate(
        report_dir,
        name="candidate-after-review",
        source="REVISED-CONTENT\n",
    )
    report = _write_report(
        report_dir,
        {"candidate": initial, "candidate-after-review": revised},
    )

    inventory_output = io.BytesIO()
    assert (
        review_site_ai_awaiting_candidate.main(
            [os.fspath(report), "list"],
            output=inventory_output,
        )
        == 0
    )
    inventory = json.loads(inventory_output.getvalue())
    assert set(inventory) == {"profile", "file_count", "total_bytes", "files"}
    assert inventory["profile"] == AWAITING_CANDIDATE_READ_PROFILE
    assert inventory["files"] == [
        {
            "byte_count": len(b"REVISED-CONTENT\n"),
            "mode": 0o100644,
            "path": "model.py",
        }
    ]
    inventory_bytes = inventory_output.getvalue()
    assert b"digest" not in inventory_bytes
    assert str(revised["digest"]).encode("ascii") not in inventory_bytes
    assert os.fsencode(revised_source) not in inventory_bytes

    content_output = io.BytesIO()
    assert (
        review_site_ai_awaiting_candidate.main(
            [
                os.fspath(report),
                "read",
                "model.py",
                "--offset",
                "8",
                "--max-bytes",
                "7",
            ],
            output=content_output,
        )
        == 0
    )
    assert content_output.getvalue() == b"CONTENT"

    with pytest.raises(SystemExit) as missing_bounds:
        review_site_ai_awaiting_candidate.main(
            [os.fspath(report), "read", "model.py"],
            output=io.BytesIO(),
        )
    assert missing_bounds.value.code == 2


@pytest.mark.parametrize(
    "operation",
    (
        ("--allow-network", "list"),
        ("list", "--", "/PRIVATE_COMMAND_PATH"),
        (
            "read",
            "../PRIVATE_TRAVERSAL_PATH",
            "--offset",
            "0",
            "--max-bytes",
            "1",
        ),
        (
            "read",
            "model.py",
            "--offset",
            str(1 << 63),
            "--max-bytes",
            "1",
        ),
        (
            "read",
            "model.py",
            "--offset",
            "0",
            "--max-bytes",
            str(AWAITING_CANDIDATE_READ_MAX_BYTES + 1),
        ),
    ),
)
def test_awaiting_read_cli_rejects_extra_authority_and_bad_ranges_generically(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    operation: tuple[str, ...],
) -> None:
    report_dir = tmp_path / "PRIVATE_REPORT_HOST_PATH"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    output = io.BytesIO()

    with pytest.raises(SystemExit) as raised:
        review_site_ai_awaiting_candidate.main(
            [os.fspath(report), *operation],
            output=output,
        )

    captured = capsys.readouterr()
    assert raised.value.code == 2
    assert output.getvalue() == b""
    assert captured.out == ""
    assert captured.err == "awaiting-candidate review is unavailable\n"
    for forbidden in (
        os.fspath(report),
        str(declaration["digest"]),
        "PRIVATE_COMMAND_PATH",
        "PRIVATE_TRAVERSAL_PATH",
    ):
        assert forbidden not in captured.err


def test_awaiting_read_cli_maps_adversarial_json_depth_to_a_fixed_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    report_dir = tmp_path / "PRIVATE_DEEP_REPORT_PATH"
    report_dir.mkdir()
    report = report_dir / "report.json"
    report.write_text(
        '{"profile":"webarchiver-site-ai-real-generation-v1",'
        '"workflow":{},"PRIVATE_NESTED_VALUE":' + "[" * 2_000 + "0" + "]" * 2_000 + "}",
        encoding="utf-8",
    )
    output = io.BytesIO()

    with pytest.raises(SystemExit) as raised:
        review_site_ai_awaiting_candidate.main(
            [os.fspath(report), "list"],
            output=output,
        )

    captured = capsys.readouterr()
    assert raised.value.code == 2
    assert output.getvalue() == b""
    assert captured.out == ""
    assert captured.err == "awaiting-candidate review is unavailable\n"
    assert os.fspath(report) not in captured.err
    assert "PRIVATE_NESTED_VALUE" not in captured.err


def test_awaiting_read_cli_emits_nothing_when_source_changes_before_context_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    report_dir = tmp_path / "round"
    source, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    original_list = list_awaiting_report_candidate

    def list_then_mutate(
        capability: AwaitingCandidateReadCapability,
    ) -> AwaitingCandidateListing:
        listing = original_list(capability)
        (source / "model.py").write_text("CHANGED\n", encoding="utf-8")
        return listing

    monkeypatch.setattr(
        review_site_ai_awaiting_candidate,
        "list_awaiting_report_candidate",
        list_then_mutate,
    )
    output = io.BytesIO()

    with pytest.raises(SystemExit) as raised:
        review_site_ai_awaiting_candidate.main(
            [os.fspath(report), "list"],
            output=output,
        )

    captured = capsys.readouterr()
    assert raised.value.code == 2
    assert output.getvalue() == b""
    assert captured.out == ""
    assert captured.err == "awaiting-candidate review is unavailable\n"


def test_awaiting_review_read_detects_report_or_source_changes(
    tmp_path: Path,
) -> None:
    report_dir = tmp_path / "round"
    source, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    context = open_awaiting_report_candidate(report)
    capability = context.__enter__()
    report.write_text("{}", encoding="utf-8")
    with pytest.raises(CandidateReviewReportChanged):
        list_awaiting_report_candidate(capability)
    with pytest.raises(CandidateReviewReportChanged):
        context.__exit__(None, None, None)

    source, declaration = _export_candidate(tmp_path / "second")
    report = _write_report(tmp_path / "second", {"candidate": declaration})
    context = open_awaiting_report_candidate(report)
    capability = context.__enter__()
    (source / "model.py").write_text("CHANGED\n", encoding="utf-8")
    with pytest.raises(CandidateReviewSourceChanged):
        read_awaiting_report_candidate(
            capability,
            "model.py",
            offset=0,
            max_bytes=1,
        )
    with pytest.raises(CandidateReviewSourceChanged):
        context.__exit__(None, None, None)


@pytest.mark.parametrize(
    ("path", "replacement"),
    (
        (("status",), "failed"),
        (("status",), _DELETE),
        (("candidate_outcome",), _DELETE),
        (("candidate_outcome",), "refused_with_audited_draft"),
        (("workflow", "status"), "failed"),
        (("workflow", "status"), _DELETE),
        (("workflow", "job_id"), 2),
        (("workflow", "job"), _DELETE),
        (("workflow", "job", "state"), "validating"),
        (("workflow", "job", "state"), _DELETE),
        (("workflow", "job", "candidate_digest"), "0" * 64),
        (("workflow", "job", "candidate_digest"), _DELETE),
        (("workflow", "candidate", "digest"), "0" * 64),
        (("workflow", "job", "claim_epoch"), True),
        (("workflow", "job", "claim_epoch"), _DELETE),
        (("workflow", "job", "review"), _DELETE),
        (("workflow", "job", "review", "candidate_digest"), "0" * 64),
        (("workflow", "job", "review", "candidate_digest"), _DELETE),
        (("workflow", "job", "review", "matches_candidate"), False),
        (("workflow", "job", "review", "matches_candidate"), _DELETE),
        (("workflow", "job", "review", "reviewed_epoch"), 2),
        (("workflow", "job", "review", "reviewed_epoch"), _DELETE),
        (("sections", "database_cleanup"), _DELETE),
        (("sections", "database_cleanup", "profile"), "unsupported"),
        (("sections", "database_cleanup", "status"), "failed"),
        (("sections", "database_cleanup", "status"), _DELETE),
        (("sections", "database_cleanup", "database_absent"), False),
        (("sections", "database_cleanup", "roles_absent"), False),
        (("sections", "database_cleanup", "verified_role_count"), 3),
    ),
)
def test_release_gate_rejects_incomplete_or_unbound_reports_without_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    path: tuple[str, ...],
    replacement: object,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    document = json.loads(report.read_text(encoding="utf-8"))
    target = document
    for key in path[:-1]:
        target = target[key]
        assert isinstance(target, dict)
    if replacement is _DELETE:
        del target[path[-1]]
    else:
        target[path[-1]] = replacement
    report.write_text(json.dumps(document), encoding="utf-8")
    command_executed = False

    def observe_execution(*args: object, **kwargs: object) -> int:
        nonlocal command_executed
        command_executed = True
        return 0

    monkeypatch.setattr(isolation_module, "_run_process_group", observe_execution)
    with pytest.raises(
        CandidateReviewIsolationError,
        match=r"^real-generation report is not ready for candidate review$",
    ):
        with isolated_report_candidate(report) as capability:
            execute_isolated_report_candidate(
                capability,
                [sys.executable, "-c", "pass"],
            )
    assert command_executed is False


def test_release_gate_requires_exact_database_cleanup_receipt_shape(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    document = json.loads(report.read_text(encoding="utf-8"))
    document["sections"]["database_cleanup"]["untrusted_extension"] = True
    report.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(
        isolation_module,
        "_run_process_group",
        lambda *_args, **_kwargs: pytest.fail("unready report executed a command"),
    )

    with pytest.raises(
        CandidateReviewIsolationError,
        match=r"^real-generation report is not ready for candidate review$",
    ):
        with isolated_report_candidate(report):
            pytest.fail("unready report issued a review capability")


@pytest.mark.parametrize(
    ("section", "mutation"),
    (
        ("resolver_config_generation", "missing"),
        ("resolver_config_generation", "extra"),
        ("resolver_config_generation", "weakened"),
        ("resolver_observation", "missing"),
        ("resolver_observation", "wrong_generation"),
        ("resolver_observation", "not_ready"),
        ("resolver_cleanup", "missing"),
        ("resolver_cleanup", "extra"),
        ("resolver_cleanup", "not_ready"),
    ),
)
def test_release_gate_requires_exact_bound_resolver_evidence_before_read_or_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    section: str,
    mutation: str,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    document = json.loads(report.read_text(encoding="utf-8"))
    sections = document["sections"]
    assert isinstance(sections, dict)
    if mutation == "missing":
        del sections[section]
    else:
        evidence = sections[section]
        assert isinstance(evidence, dict)
        if mutation == "extra":
            evidence["untrusted_extension"] = True
        elif mutation == "weakened":
            evidence["application_dns_only"] = False
        elif mutation == "wrong_generation":
            evidence["config_generation_sha256"] = "f" * 64
        elif mutation == "not_ready":
            evidence["status"] = "failed"
        else:  # pragma: no cover - guarded by the parameter table
            raise AssertionError(mutation)
    report.write_text(json.dumps(document), encoding="utf-8")

    monkeypatch.setattr(
        isolation_module,
        "_capture_tree_or_fixed_error",
        lambda *_args, **_kwargs: pytest.fail(
            "unready resolver evidence reached candidate reader"
        ),
    )
    monkeypatch.setattr(
        isolation_module,
        "_run_process_group",
        lambda *_args, **_kwargs: pytest.fail(
            "unready resolver evidence executed a review command"
        ),
    )

    with pytest.raises(
        CandidateReviewIsolationError,
        match=r"^real-generation report is not ready for candidate review$",
    ):
        with open_awaiting_report_candidate(report):
            pytest.fail("unready resolver evidence issued a read capability")
    with pytest.raises(
        CandidateReviewIsolationError,
        match=r"^real-generation report is not ready for candidate review$",
    ):
        with isolated_report_candidate(report):
            pytest.fail("unready resolver evidence issued an execution capability")


@pytest.mark.parametrize(
    "uses_real_llm",
    (_DELETE, False, 1),
    ids=("missing", "false", "integer-one"),
)
def test_release_gate_requires_exact_real_llm_attestation_before_candidate_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    uses_real_llm: object,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    document = json.loads(report.read_text(encoding="utf-8"))
    if uses_real_llm is _DELETE:
        del document["uses_real_llm"]
    else:
        document["uses_real_llm"] = uses_real_llm
    report.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(
        isolation_module,
        "_capture_tree_or_fixed_error",
        lambda *_args, **_kwargs: pytest.fail(
            "non-real report reached candidate tree capture"
        ),
    )
    monkeypatch.setattr(
        isolation_module,
        "_run_process_group",
        lambda *_args, **_kwargs: pytest.fail(
            "non-real report executed a review command"
        ),
    )

    with pytest.raises(
        CandidateReviewIsolationError,
        match=r"^real-generation report is not ready for candidate review$",
    ):
        with isolated_report_candidate(report):
            pytest.fail("non-real report issued a review capability")


@pytest.mark.parametrize("generated_cache", [False, True])
def test_isolated_report_candidate_rejects_any_undeclared_source_file_before_copy(
    tmp_path: Path,
    generated_cache: bool,
) -> None:
    report_dir = tmp_path / "round"
    source, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    temporary_parent = tmp_path / "review-roots"
    temporary_parent.mkdir()
    if generated_cache:
        cache = source / "__pycache__"
        cache.mkdir()
        (cache / "model.cpython-311.pyc").write_bytes(b"not-bytecode")
    else:
        (source / "undeclared.txt").write_text("extra", encoding="utf-8")

    with pytest.raises(
        CandidateReviewIsolationError,
        match=("clean package tree" if generated_cache else "declared inventory"),
    ):
        with isolated_report_candidate(
            report,
            temporary_parent=temporary_parent,
        ):
            pytest.fail("a contaminated source must not be exposed")

    assert list(temporary_parent.iterdir()) == []


def test_isolated_report_candidate_rechecks_source_when_reviewer_raises(
    tmp_path: Path,
) -> None:
    report_dir = tmp_path / "round"
    source, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})

    with pytest.raises(
        CandidateReviewSourceChanged,
        match="changed during isolated review",
    ) as raised:
        with isolated_report_candidate(report):
            (source / "reviewer-pollution.txt").write_text(
                "must be detected",
                encoding="utf-8",
            )
            raise LookupError("review failed")

    assert isinstance(raised.value.__context__, LookupError)


def test_review_candidate_cli_requires_bubblewrap_and_a_minimal_clean_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_dir = tmp_path / "round"
    source, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    sentinels = {
        "OPENAI_API_KEY": "secret-openai",
        "AWS_SECRET_ACCESS_KEY": "secret-aws",
        "CODEX_HOME": "/secret/codex-home",
        "CODEX_INSTRUCTIONS": "secret-instructions",
        "AGENTS_MD": "secret-agents",
        "SKILLS_PATH": "/secret/skills",
        "CODEX_PLUGIN_PATH": "/secret/plugins",
        "CODEX_HOOK": "/secret/hook",
        "WEBARCHIVER_DATABASE_URL": "postgresql://secret",
        "HTTP_PROXY": "http://secret-proxy",
        "PYTHONPATH": "/secret/pythonpath",
        "PYTHONSTARTUP": "/secret/startup.py",
        "BASH_ENV": "/secret/bash-env",
        "ENV": "/secret/shell-env",
    }
    for key, value in sentinels.items():
        monkeypatch.setenv(key, value)
    expected_keys = {
        "HOME",
        "LANG",
        "LC_ALL",
        "PATH",
        "PWD",
        "PYTHONDONTWRITEBYTECODE",
        "PYTHONHASHSEED",
        "PYTHONNOUSERSITE",
        "PYTHONPYCACHEPREFIX",
        "PYTHONSAFEPATH",
        REVIEW_CANDIDATE_ROOT_ENV,
        REVIEW_ISOLATION_PROFILE_ENV,
        "TEMP",
        "TMP",
        "TMPDIR",
        "TZ",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
    }
    child = (
        "import json,os,pathlib,sys; env=dict(os.environ); "
        "expected=set(json.loads(sys.argv[1])); forbidden=set(json.loads(sys.argv[2])); "
        "paths=('HOME','PYTHONPYCACHEPREFIX','XDG_CACHE_HOME',"
        "'XDG_CONFIG_HOME','XDG_DATA_HOME'); "
        "ok=(pathlib.Path.cwd()==pathlib.Path('/candidate') "
        "and env.get('WEBARCHIVER_SITE_AI_REVIEW_CANDIDATE_ROOT')=='/candidate' "
        "and env.get('WEBARCHIVER_SITE_AI_REVIEW_ISOLATION_PROFILE')==sys.argv[3] "
        "and env.get('PWD')=='/candidate' "
        "and set(env)==expected and not forbidden.intersection(env) "
        "and all(env.get(name)=='/tmp' for name in ('TEMP','TMP','TMPDIR')) "
        "and all(env.get(name,'').startswith('/tmp/') for name in paths) "
        "and pathlib.Path('model.py').read_text(encoding='utf-8').strip()=='VALUE = 7' "
        "and not pathlib.Path('/root').exists()); "
        "sys.exit(0 if ok else 91)"
    )

    result = review_site_ai_report_candidate.main(
        [
            os.fspath(report),
            "--candidate",
            "candidate",
            "--timeout-seconds",
            "10",
            "--",
            sys.executable,
            "-c",
            child,
            json.dumps(sorted(expected_keys)),
            json.dumps(sorted(sentinels)),
            REVIEW_EXECUTION_ISOLATION_PROFILE,
        ]
    )

    assert result == 0
    assert PackageTree.capture(source).digest == declaration["digest"]
    assert not (source / "__pycache__").exists()


def test_review_candidate_cli_rejects_removed_os_isolation_toggle(
    tmp_path: Path,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})

    with pytest.raises(SystemExit) as raised:
        review_site_ai_report_candidate.main(
            [
                os.fspath(report),
                "--require-os-isolation",
                "--",
                sys.executable,
                "-c",
                "pass",
            ]
        )
    assert raised.value.code == 2


def test_review_candidate_cli_only_retains_network_with_explicit_flag(
    tmp_path: Path,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    child = (
        "import os,sys; ok=(os.stat('/proc/self/ns/net').st_ino==int(sys.argv[1]) "
        "and os.environ.get('WEBARCHIVER_SITE_AI_REVIEW_ISOLATION_PROFILE')"
        "==sys.argv[2]); sys.exit(0 if ok else 94)"
    )

    assert (
        review_site_ai_report_candidate.main(
            [
                os.fspath(report),
                "--allow-network",
                "--timeout-seconds",
                "10",
                "--",
                sys.executable,
                "-c",
                child,
                str(os.stat("/proc/self/ns/net").st_ino),
                REVIEW_EXECUTION_NETWORK_ALLOWED_PROFILE,
            ]
        )
        == 0
    )


def test_execution_rejects_raw_paths_and_forged_capabilities(tmp_path: Path) -> None:
    report_dir = tmp_path / "round"
    source, declaration = _export_candidate(report_dir)
    _write_report(report_dir, {"candidate": declaration})
    marker = tmp_path / "must-not-run"

    with pytest.raises(
        CandidateReviewCapabilityError,
        match=r"^candidate review capability is unavailable$",
    ):
        execute_isolated_report_candidate(  # type: ignore[arg-type]
            source,
            [
                sys.executable,
                "-c",
                "import pathlib,sys; pathlib.Path(sys.argv[1]).touch()",
                os.fspath(marker),
            ],
        )
    with pytest.raises(
        CandidateReviewCapabilityError,
        match=r"^candidate review capability is unavailable$",
    ):
        CandidateReviewCapability()
    assert not marker.exists()


def test_execution_capability_is_consumed_exactly_once(tmp_path: Path) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})

    with isolated_report_candidate(report) as capability:
        assert (
            execute_isolated_report_candidate(
                capability,
                [sys.executable, "-c", "pass"],
            )
            == 0
        )
        with pytest.raises(
            CandidateReviewCapabilityError,
            match=r"^candidate review capability is unavailable$",
        ):
            execute_isolated_report_candidate(
                capability,
                [sys.executable, "-c", "pass"],
            )


def test_unused_capability_expires_with_its_isolation_context(tmp_path: Path) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})

    with isolated_report_candidate(report) as capability:
        pass
    with pytest.raises(
        CandidateReviewCapabilityError,
        match=r"^candidate review capability is unavailable$",
    ):
        execute_isolated_report_candidate(
            capability,
            [sys.executable, "-c", "pass"],
        )


def test_capability_is_bound_to_the_issuing_thread(tmp_path: Path) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    observed: list[BaseException] = []

    with isolated_report_candidate(report) as capability:

        def consume_from_other_thread() -> None:
            try:
                execute_isolated_report_candidate(
                    capability,
                    [sys.executable, "-c", "pass"],
                )
            except BaseException as exc:
                observed.append(exc)

        thread = Thread(target=consume_from_other_thread)
        thread.start()
        thread.join(timeout=5)
        assert thread.is_alive() is False
        assert len(observed) == 1
        assert isinstance(observed[0], CandidateReviewCapabilityError)
        assert (
            execute_isolated_report_candidate(
                capability,
                [sys.executable, "-c", "pass"],
            )
            == 0
        )


def test_public_execution_fails_closed_when_bubblewrap_is_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    monkeypatch.setattr(isolation_module, "_BWRAP_PATH", tmp_path / "missing-bwrap")
    monkeypatch.setattr(
        isolation_module,
        "_run_process_group",
        lambda *_args, **_kwargs: pytest.fail("unavailable backend spawned a command"),
    )
    with isolated_report_candidate(report) as capability:
        with pytest.raises(
            CandidateReviewOsIsolationUnavailable,
            match=r"^candidate review OS isolation is unavailable$",
        ):
            execute_isolated_report_candidate(
                capability,
                [sys.executable, "-c", "pass"],
            )


@pytest.mark.parametrize(
    "backend_attribute",
    ("_SYSTEMD_RUN_PATH", "_SYSTEMCTL_PATH", "_PRLIMIT_PATH"),
)
def test_public_execution_fails_closed_without_resource_backend(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend_attribute: str,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    monkeypatch.setattr(
        isolation_module,
        backend_attribute,
        tmp_path / f"missing-{backend_attribute}",
    )
    monkeypatch.setattr(
        isolation_module,
        "_run_process_group",
        lambda *_args, **_kwargs: pytest.fail("unbounded command was spawned"),
    )

    with isolated_report_candidate(report) as capability:
        with pytest.raises(
            CandidateReviewOsIsolationUnavailable,
            match=r"^candidate review OS isolation is unavailable$",
        ):
            execute_isolated_report_candidate(
                capability,
                [sys.executable, "-c", "pass"],
            )


def test_network_opt_in_requires_an_exact_boolean(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    monkeypatch.setattr(
        isolation_module,
        "_run_process_group",
        lambda *_args, **_kwargs: pytest.fail("invalid network policy was executed"),
    )

    with isolated_report_candidate(report) as capability:
        with pytest.raises(
            CandidateReviewExecutionError,
            match=r"^candidate review network policy is invalid$",
        ):
            execute_isolated_report_candidate(
                capability,
                [sys.executable, "-c", "pass"],
                allow_network=1,  # type: ignore[arg-type]
            )


def test_bubblewrap_backend_assembles_only_the_minimal_isolated_surface(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    captured: dict[str, object] = {}

    def capture_process(
        argv: tuple[str, ...],
        *,
        cwd: Path,
        environment: dict[str, str],
        scope_unit: str,
        timeout_seconds: float,
    ) -> int:
        captured.update(
            argv=argv,
            cwd=cwd,
            environment=dict(environment),
            scope_unit=scope_unit,
            timeout_seconds=timeout_seconds,
        )
        return 0

    monkeypatch.setattr(isolation_module, "_run_process_group", capture_process)
    with isolated_report_candidate(report) as capability:
        assert (
            execute_isolated_report_candidate(
                capability,
                [sys.executable, "-c", "pass"],
                timeout_seconds=17,
            )
            == 0
        )

    resource_argv = captured["argv"]
    assert isinstance(resource_argv, tuple)
    bwrap_index = resource_argv.index(os.fspath(isolation_module._BWRAP_PATH))
    argv = resource_argv[bwrap_index:]
    for required in (
        "--die-with-parent",
        "--new-session",
        "--unshare-user",
        "--disable-userns",
        "--assert-userns-disabled",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-cgroup",
        "--cap-drop",
        "--clearenv",
        "--proc",
        "--dev",
        "--tmpfs",
        "--remount-ro",
    ):
        assert required in argv
    assert "--unshare-net" in argv
    hostname_index = argv.index("--hostname")
    assert argv[hostname_index + 1] == isolation_module._FIXED_HOSTNAME
    tmpfs_index = argv.index("--tmpfs")
    assert argv[tmpfs_index - 2 : tmpfs_index] == (
        "--size",
        str(isolation_module._TMPFS_BYTES),
    )
    bind_sources = [
        Path(argv[index + 1])
        for index, value in enumerate(argv[:-2])
        if value == "--ro-bind"
    ]
    assert bind_sources
    assert all(
        source != Path("/root") and not source.is_relative_to(Path("/root"))
        for source in bind_sources
    )
    assert Path("/etc/hosts") not in bind_sources
    assert Path("/etc/resolv.conf") not in bind_sources
    assert "/etc/resolv.conf" not in argv
    assert os.fspath(isolation_module._SYSTEMD_RUN_PATH) == resource_argv[0]
    assert os.fspath(isolation_module._PRLIMIT_PATH) in resource_argv
    for required_limit in (
        f"--property=MemoryMax={isolation_module._RESOURCE_MEMORY_BYTES}",
        f"--property=TasksMax={isolation_module._RESOURCE_TASKS}",
        "--property=MemorySwapMax=0",
        "--property=CPUQuota=100%",
        (
            f"--as={isolation_module._RESOURCE_ADDRESS_SPACE_BYTES}:"
            f"{isolation_module._RESOURCE_ADDRESS_SPACE_BYTES}"
        ),
        (
            f"--nproc={isolation_module._RESOURCE_NPROC}:"
            f"{isolation_module._RESOURCE_NPROC}"
        ),
        "--core=0:0",
    ):
        assert required_limit in resource_argv
    assert captured["timeout_seconds"] == 17.0
    assert captured["environment"] == {
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PATH": os.pathsep.join(dict.fromkeys(isolation_module._SAFE_PATH_PARTS)),
    }
    assert isinstance(captured["scope_unit"], str)
    assert isolation_module._SCOPE_UNIT_RE.fullmatch(captured["scope_unit"])
    profile_index = argv.index(REVIEW_ISOLATION_PROFILE_ENV)
    assert argv[profile_index + 1] == REVIEW_EXECUTION_ISOLATION_PROFILE


def test_network_retention_requires_explicit_opt_in_and_uses_sanitized_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    captured: dict[str, object] = {}

    def capture_process(
        argv: tuple[str, ...],
        **kwargs: object,
    ) -> int:
        bwrap_index = argv.index(os.fspath(isolation_module._BWRAP_PATH))
        bwrap = argv[bwrap_index:]
        captured["argv"] = bwrap
        for index, value in enumerate(bwrap[:-2]):
            if value != "--ro-bind":
                continue
            source = Path(bwrap[index + 1])
            target = bwrap[index + 2]
            if target in {"/etc/hosts", "/etc/nsswitch.conf", "/etc/resolv.conf"}:
                captured[target] = source.read_text(encoding="ascii")
                captured[f"{target}-source"] = source
        return 0

    monkeypatch.setattr(isolation_module, "_run_process_group", capture_process)
    with isolated_report_candidate(report) as capability:
        assert (
            execute_isolated_report_candidate(
                capability,
                [sys.executable, "-c", "pass"],
                allow_network=True,
            )
            == 0
        )

    argv = captured["argv"]
    assert isinstance(argv, tuple)
    assert "--unshare-net" not in argv
    assert captured["/etc/hosts"] == isolation_module._FIXED_HOSTS
    assert captured["/etc/nsswitch.conf"] == isolation_module._FIXED_NSSWITCH
    resolver = captured["/etc/resolv.conf"]
    assert isinstance(resolver, str)
    assert all(line.startswith("nameserver ") for line in resolver.splitlines())
    for target in ("/etc/hosts", "/etc/nsswitch.conf", "/etc/resolv.conf"):
        assert captured[f"{target}-source"] != Path(target)
    profile_index = argv.index(REVIEW_ISOLATION_PROFILE_ENV)
    assert argv[profile_index + 1] == REVIEW_EXECUTION_NETWORK_ALLOWED_PROFILE


def test_python_safe_path_blocks_candidate_cwd_stdlib_shadowing(
    tmp_path: Path,
) -> None:
    report_dir = tmp_path / "round"
    source, _ = _export_candidate(report_dir)
    (source / "json.py").write_text("raise SystemExit(99)\n", encoding="utf-8")
    tree = PackageTree.capture(source)
    declaration = {
        "digest": tree.digest,
        "file_count": len(tree.entries),
        "bytes": sum(len(entry.data) for entry in tree.entries),
        "files": [entry.path for entry in tree.entries],
    }
    report = _write_report(report_dir, {"candidate": declaration})
    child = (
        "import json,os,pathlib,sys; "
        "shadow=pathlib.Path('/candidate/json.py'); "
        "loaded=pathlib.Path(json.__file__).resolve(); "
        "ok=(os.environ.get('PYTHONSAFEPATH')=='1' and loaded!=shadow); "
        "sys.exit(0 if ok else 98)"
    )

    with isolated_report_candidate(report) as capability:
        assert (
            execute_isolated_report_candidate(
                capability,
                [sys.executable, "-E", "-c", child],
            )
            == 0
        )


def test_os_sandbox_applies_hostname_rlimits_and_bounded_tmpfs(
    tmp_path: Path,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    child = (
        "import json,os,pathlib,resource,socket,sys; "
        "names=('RLIMIT_AS','RLIMIT_CPU','RLIMIT_FSIZE','RLIMIT_NOFILE',"
        "'RLIMIT_NPROC','RLIMIT_CORE'); "
        "observed=[list(resource.getrlimit(getattr(resource,name))) for name in names]; "
        "expected=json.loads(sys.argv[1]); fs=os.statvfs('/tmp'); "
        "ok=(observed==expected and socket.gethostname()==sys.argv[2] "
        "and pathlib.Path('/etc/hosts').read_text(encoding='ascii')==sys.argv[3] "
        "and not pathlib.Path('/etc/resolv.conf').exists() "
        "and fs.f_frsize*fs.f_blocks<=int(sys.argv[4])); "
        "sys.exit(0 if ok else 96)"
    )
    limits = [
        [
            isolation_module._RESOURCE_ADDRESS_SPACE_BYTES,
            isolation_module._RESOURCE_ADDRESS_SPACE_BYTES,
        ],
        [isolation_module._RESOURCE_CPU_SECONDS] * 2,
        [isolation_module._RESOURCE_FILE_BYTES] * 2,
        [isolation_module._RESOURCE_OPEN_FILES] * 2,
        [isolation_module._RESOURCE_NPROC] * 2,
        [0, 0],
    ]

    with isolated_report_candidate(report) as capability:
        assert (
            execute_isolated_report_candidate(
                capability,
                [
                    sys.executable,
                    "-c",
                    child,
                    json.dumps(limits),
                    isolation_module._FIXED_HOSTNAME,
                    isolation_module._FIXED_HOSTS,
                    str(isolation_module._TMPFS_BYTES),
                ],
            )
            == 0
        )


def test_cgroup_tasks_limit_stops_root_owned_process_fanout(
    tmp_path: Path,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    child = (
        "import os,subprocess,sys; children=[]; blocked=False; "
        "limit=int(sys.argv[1]); "
        'exec("try:\\n'
        " for _ in range(limit*2):\\n"
        "  children.append(subprocess.Popen(['/usr/bin/sleep','5']))\\n"
        'except OSError:\\n blocked=True\\n"); '
        "[process.terminate() for process in children]; "
        "[process.wait(timeout=2) for process in children]; "
        "sys.exit(0 if os.getuid()==0 and blocked and len(children)<limit else 97)"
    )

    with isolated_report_candidate(report) as capability:
        assert (
            execute_isolated_report_candidate(
                capability,
                [
                    sys.executable,
                    "-c",
                    child,
                    str(isolation_module._RESOURCE_TASKS),
                ],
                timeout_seconds=10,
            )
            == 0
        )


def test_bubblewrap_hides_host_sentinel_and_root_but_exposes_candidate(
    tmp_path: Path,
) -> None:
    report_dir = tmp_path / "round"
    source, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    host_sentinel = tmp_path / "host-secret-sentinel"
    host_sentinel.write_text("must-not-be-visible", encoding="utf-8")
    before = PackageTree.capture(source)
    child = (
        "import os,pathlib,subprocess,sys; forbidden=pathlib.Path(sys.argv[1]); "
        "status=dict(line.split(':',1) for line in "
        "pathlib.Path('/proc/self/status').read_text(encoding='utf-8').splitlines() "
        "if ':' in line); "
        "nested=subprocess.run(['/usr/bin/unshare','--user','/usr/bin/true'],"
        "check=False).returncode; "
        "ok=(not forbidden.exists() and not pathlib.Path('/root').exists() "
        "and pathlib.Path.cwd()==pathlib.Path('/candidate') "
        "and pathlib.Path('model.py').read_text(encoding='utf-8').strip()=='VALUE = 7' "
        "and int(status.get('CapEff','-1').strip(),16)==0 "
        "and status.get('NoNewPrivs','').strip()=='1' and nested!=0 "
        "and os.stat('/proc/self/ns/net').st_ino!=int(sys.argv[3]) "
        "and os.environ.get('WEBARCHIVER_SITE_AI_REVIEW_ISOLATION_PROFILE')==sys.argv[2]); "
        "sys.exit(0 if ok else 93)"
    )

    with isolated_report_candidate(report) as capability:
        assert (
            execute_isolated_report_candidate(
                capability,
                [
                    sys.executable,
                    "-c",
                    child,
                    os.fspath(host_sentinel),
                    REVIEW_EXECUTION_ISOLATION_PROFILE,
                    str(os.stat("/proc/self/ns/net").st_ino),
                ],
                timeout_seconds=10,
            )
            == 0
        )
    assert PackageTree.capture(source) == before


def test_report_digest_change_before_execution_fails_closed(
    tmp_path: Path,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    marker = tmp_path / "must-not-run"

    with pytest.raises(
        CandidateReviewReportChanged,
        match=r"^real-generation report changed during isolated review$",
    ):
        with isolated_report_candidate(report) as capability:
            report.write_text("{}", encoding="utf-8")
            execute_isolated_report_candidate(
                capability,
                [
                    sys.executable,
                    "-c",
                    "import pathlib,sys; pathlib.Path(sys.argv[1]).touch()",
                    os.fspath(marker),
                ],
            )
    assert not marker.exists()


def test_report_digest_change_during_execution_is_detected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})

    def mutate_report(*args: object, **kwargs: object) -> int:
        report.write_text("{}", encoding="utf-8")
        return 0

    monkeypatch.setattr(isolation_module, "_run_process_group", mutate_report)
    with pytest.raises(
        CandidateReviewReportChanged,
        match=r"^real-generation report changed during isolated review$",
    ):
        with isolated_report_candidate(report) as capability:
            execute_isolated_report_candidate(
                capability,
                [sys.executable, "-c", "pass"],
            )


def test_source_digest_change_during_execution_is_detected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_dir = tmp_path / "round"
    source, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})

    def mutate_source(*args: object, **kwargs: object) -> int:
        (source / "model.py").write_text("VALUE = 99\n", encoding="utf-8")
        return 0

    monkeypatch.setattr(isolation_module, "_run_process_group", mutate_source)
    with pytest.raises(
        CandidateReviewSourceChanged,
        match=r"^report candidate changed during isolated review$",
    ):
        with isolated_report_candidate(report) as capability:
            execute_isolated_report_candidate(
                capability,
                [sys.executable, "-c", "pass"],
            )


def test_disposable_copy_change_during_execution_is_detected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})

    def mutate_copy(
        *args: object,
        **kwargs: object,
    ) -> int:
        argv = args[0]
        assert isinstance(argv, tuple)
        candidate_target = argv.index("/candidate")
        candidate = Path(argv[candidate_target - 1])
        (candidate / "model.py").write_text("VALUE = 99\n", encoding="utf-8")
        return 0

    monkeypatch.setattr(isolation_module, "_run_process_group", mutate_copy)
    with pytest.raises(
        CandidateReviewCopyChanged,
        match=r"^isolated candidate copy changed during review$",
    ):
        with isolated_report_candidate(report) as capability:
            execute_isolated_report_candidate(
                capability,
                [sys.executable, "-c", "pass"],
            )


def test_spawn_failure_is_fixed_and_does_not_leak_host_details(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    secret = "/host/private/codex/secret-token"

    def fail_spawn(*args: object, **kwargs: object) -> object:
        raise OSError(secret)

    monkeypatch.setattr(isolation_module.subprocess, "Popen", fail_spawn)
    with pytest.raises(
        CandidateReviewExecutionError,
        match=r"^candidate review command could not be started$",
    ) as raised:
        with isolated_report_candidate(report) as capability:
            execute_isolated_report_candidate(
                capability,
                [sys.executable, "-c", "pass"],
            )
    assert secret not in str(raised.value)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


def test_timeout_terminates_and_reaps_the_entire_process_group(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signals: list[tuple[int, int]] = []

    class Process:
        pid = 424242
        waits = 0

        def wait(self, timeout: float) -> int:
            self.waits += 1
            if self.waits == 1:
                raise subprocess.TimeoutExpired("secret-command", timeout)
            return -15

    process = Process()
    monkeypatch.setattr(
        isolation_module.subprocess,
        "Popen",
        lambda *_args, **_kwargs: process,
    )
    monkeypatch.setattr(
        isolation_module.os,
        "killpg",
        lambda pid, sent_signal: signals.append((pid, sent_signal)),
    )
    scope_signals: list[signal.Signals] = []
    monkeypatch.setattr(
        isolation_module,
        "_signal_resource_scope",
        lambda _unit, sent_signal: scope_signals.append(sent_signal),
    )
    monkeypatch.setattr(
        isolation_module,
        "_wait_resource_scope_inactive",
        lambda _unit: True,
    )

    with pytest.raises(
        CandidateReviewExecutionTimeout,
        match=r"^candidate review command timed out$",
    ) as raised:
        isolation_module._run_process_group(
            (sys.executable, "-c", "pass"),
            cwd=tmp_path,
            environment={},
            scope_unit="webarchiver-site-ai-review-1-0123456789abcdef.scope",
            timeout_seconds=0.1,
        )
    assert signals == [
        (process.pid, isolation_module.signal.SIGTERM),
        (process.pid, isolation_module.signal.SIGKILL),
    ]
    assert scope_signals == [
        isolation_module.signal.SIGTERM,
        isolation_module.signal.SIGKILL,
    ]
    assert process.waits == 3
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


def test_timeout_kills_detached_descendants_in_the_resource_scope(
    tmp_path: Path,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    marker = f"webarchiver-detached-probe-{os.getpid()}-{time.time_ns()}"
    child = (
        "import os,sys,time; pid=os.fork(); "
        'exec("if pid==0:\\n os.setsid()\\n time.sleep(30)\\n'
        'else:\\n time.sleep(30)\\n")'
    )

    with pytest.raises(
        CandidateReviewExecutionTimeout,
        match=r"^candidate review command timed out$",
    ):
        with isolated_report_candidate(report) as capability:
            execute_isolated_report_candidate(
                capability,
                [sys.executable, "-c", child, marker],
                timeout_seconds=0.5,
            )

    deadline = time.monotonic() + 2.0
    while True:
        survivors = _processes_with_cmdline_marker(marker)
        if not survivors or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    assert survivors == []


def test_wait_cancellation_cleans_scope_before_reraising(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signals: list[signal.Signals] = []

    class Process:
        pid = 424245
        waits = 0

        def wait(self, timeout: float) -> int:
            self.waits += 1
            if self.waits == 1:
                raise KeyboardInterrupt
            return -15

    process = Process()
    monkeypatch.setattr(
        isolation_module.subprocess,
        "Popen",
        lambda *_args, **_kwargs: process,
    )
    monkeypatch.setattr(isolation_module.os, "killpg", lambda *_args: None)
    monkeypatch.setattr(
        isolation_module,
        "_signal_resource_scope",
        lambda _unit, sent_signal: signals.append(sent_signal),
    )
    monkeypatch.setattr(
        isolation_module,
        "_wait_resource_scope_inactive",
        lambda _unit: True,
    )

    with pytest.raises(KeyboardInterrupt):
        isolation_module._run_process_group(
            (sys.executable, "-c", "pass"),
            cwd=tmp_path,
            environment={},
            scope_unit="webarchiver-site-ai-review-1-0123456789abcdef.scope",
            timeout_seconds=1,
        )
    assert signals == [signal.SIGTERM, signal.SIGKILL]
    assert process.waits == 3


def test_wait_os_error_cleans_scope_and_returns_only_a_fixed_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "/host/private/wait-secret"

    class Process:
        pid = 424246
        waits = 0

        def wait(self, timeout: float) -> int:
            self.waits += 1
            if self.waits == 1:
                raise OSError(secret)
            return -15

    process = Process()
    monkeypatch.setattr(
        isolation_module.subprocess,
        "Popen",
        lambda *_args, **_kwargs: process,
    )
    monkeypatch.setattr(isolation_module.os, "killpg", lambda *_args: None)
    monkeypatch.setattr(
        isolation_module,
        "_signal_resource_scope",
        lambda *_args: None,
    )
    monkeypatch.setattr(
        isolation_module,
        "_wait_resource_scope_inactive",
        lambda _unit: True,
    )

    with pytest.raises(
        CandidateReviewExecutionError,
        match=r"^candidate review command failed$",
    ) as raised:
        isolation_module._run_process_group(
            (sys.executable, "-c", "pass"),
            cwd=tmp_path,
            environment={},
            scope_unit="webarchiver-site-ai-review-1-0123456789abcdef.scope",
            timeout_seconds=1,
        )
    assert secret not in str(raised.value)
    assert process.waits == 3


def test_real_sigint_cancellation_leaves_no_detached_scope_descendant(
    tmp_path: Path,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    marker = f"webarchiver-cancelled-probe-{os.getpid()}-{time.time_ns()}"
    child = (
        "import os,time; pid=os.fork(); "
        'exec("if pid==0:\\n os.setsid()\\n time.sleep(30)\\n'
        'else:\\n time.sleep(30)\\n")'
    )

    def interrupt_host() -> None:
        time.sleep(0.5)
        os.kill(os.getpid(), signal.SIGINT)

    interrupter = Thread(target=interrupt_host)
    interrupter.start()
    try:
        with pytest.raises(KeyboardInterrupt):
            with isolated_report_candidate(report) as capability:
                execute_isolated_report_candidate(
                    capability,
                    [sys.executable, "-c", child, marker],
                    timeout_seconds=10,
                )
    finally:
        interrupter.join(timeout=2)
    assert interrupter.is_alive() is False

    deadline = time.monotonic() + 2.0
    while True:
        survivors = _processes_with_cmdline_marker(marker)
        if not survivors or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    assert survivors == []


def test_normal_leader_exit_cannot_leave_a_detached_scope_descendant(
    tmp_path: Path,
) -> None:
    report_dir = tmp_path / "round"
    _, declaration = _export_candidate(report_dir)
    report = _write_report(report_dir, {"candidate": declaration})
    marker = f"webarchiver-short-detached-probe-{os.getpid()}-{time.time_ns()}"
    child = (
        "import os,sys,time; pid=os.fork(); "
        'exec("if pid==0:\\n os.setsid()\\n time.sleep(30)\\n'
        'else:\\n time.sleep(0.1)\\n sys.exit(0)\\n")'
    )
    started = time.monotonic()

    with isolated_report_candidate(report) as capability:
        assert (
            execute_isolated_report_candidate(
                capability,
                [sys.executable, "-c", child, marker],
                timeout_seconds=5,
            )
            == 0
        )

    elapsed = time.monotonic() - started
    assert 0.08 <= elapsed < 5
    assert _processes_with_cmdline_marker(marker) == []


def test_scope_status_verification_failure_is_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Process:
        pid = 424244

        def wait(self, timeout: float) -> int:
            return 0

    monkeypatch.setattr(
        isolation_module.subprocess,
        "Popen",
        lambda *_args, **_kwargs: Process(),
    )
    monkeypatch.setattr(
        isolation_module,
        "_wait_resource_scope_inactive",
        lambda _unit: False,
    )
    monkeypatch.setattr(
        isolation_module,
        "_signal_resource_scope",
        lambda *_args, **_kwargs: None,
    )

    with pytest.raises(
        CandidateReviewExecutionError,
        match=r"^candidate review resource scope could not be cleaned$",
    ):
        isolation_module._run_process_group(
            (sys.executable, "-c", "pass"),
            cwd=tmp_path,
            environment={},
            scope_unit="webarchiver-site-ai-review-1-0123456789abcdef.scope",
            timeout_seconds=1,
        )


def test_process_standard_streams_are_disconnected_from_untrusted_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: dict[str, object] = {}

    class Process:
        pid = 424243

        def wait(self, timeout: float) -> int:
            observed["timeout"] = timeout
            return 0

    def capture_popen(*args: object, **kwargs: object) -> Process:
        observed.update(kwargs)
        return Process()

    monkeypatch.setattr(isolation_module.subprocess, "Popen", capture_popen)
    monkeypatch.setattr(
        isolation_module,
        "_wait_resource_scope_inactive",
        lambda _unit: True,
    )

    assert (
        isolation_module._run_process_group(
            (sys.executable, "-c", "pass"),
            cwd=tmp_path,
            environment={},
            scope_unit="webarchiver-site-ai-review-1-0123456789abcdef.scope",
            timeout_seconds=1.0,
        )
        == 0
    )
    assert observed["stdin"] is subprocess.DEVNULL
    assert observed["stdout"] is subprocess.DEVNULL
    assert observed["stderr"] is subprocess.DEVNULL
    assert observed["close_fds"] is True
    assert observed["start_new_session"] is True


@pytest.mark.parametrize("raw", ("0", "-1", "nan", "inf", "3600.1"))
def test_review_cli_rejects_unbounded_or_invalid_timeouts(raw: str) -> None:
    with pytest.raises(SystemExit) as raised:
        review_site_ai_report_candidate.build_parser().parse_args(
            ["report.json", "--timeout-seconds", raw]
        )
    assert raised.value.code == 2
