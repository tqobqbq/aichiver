from __future__ import annotations

import json
import base64

import httpx
import pytest
from pathlib import Path
from types import SimpleNamespace
from contextlib import nullcontext

import local_experiments.site_ai.pixiv.run_round as run_round
from aichiver.authoring.llm import LLMError, TurnMetrics
from aichiver.cli.http_client import OperatorHttpClient, OperatorHttpError
from local_experiments.site_ai.pixiv.run_round import (
    _collect_candidate,
    _classify_exception_status,
    _checkpoint_audit_metrics,
    _configure_environment,
    _codex_source_state_changed_components,
    _exception_summary,
    _files_contain_marker,
    _finalize_report_artifacts,
    _formal_authoring_input_changes,
    _formal_authoring_input_summary,
    _mark_inconclusive,
    _provider_event_summary,
    _without_report_hash_fields,
)


def _event(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(value, ensure_ascii=False) + "\n")


def test_cli_defaults_only_limit_each_cli_turn(monkeypatch) -> None:
    monkeypatch.setattr(run_round.sys, "argv", ["run_round", "--round-id", "test"])

    args = run_round._arguments()

    assert args.turn_timeout_seconds == 18000
    assert (args.adapter, args.model, args.effort) == ("claude", "claude-haiku-5-5", "max")
    assert args.poll_seconds == 3000
    assert not hasattr(args, "max_authoring_seconds")


@pytest.mark.parametrize("option", ["--turn-timeout-seconds", "--poll-seconds"])
@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf"])
def test_cli_rejects_invalid_durations_before_preparation(monkeypatch, option, value) -> None:
    monkeypatch.setattr(run_round.sys, "argv", ["run_round", "--round-id", "test", option, value])

    with pytest.raises(SystemExit) as raised:
        run_round._arguments()

    assert raised.value.code == 2


def test_model_proxy_pool_contains_only_the_ephemeral_relay(
    tmp_path: Path,
    monkeypatch,
) -> None:
    for name in (
        "AICHIVER_APPLICATION_DEPLOYMENT_REVISION",
        "AICHIVER_DATABASE_URL",
        "AICHIVER_DATABASE_OWNER_ROLE",
    ):
        monkeypatch.setenv(name, "configured")
    upstream = "http://127.0.0.1:20171"
    relay = "http://127.0.0.1:41234"
    args = SimpleNamespace(
        adapter="codex",
        proxy_route="capture-proxy",
        proxy_url=upstream,
        model="gpt-6-luna",
        effort="max",
        turn_timeout_seconds=10800,
    )
    monkeypatch.setenv("AICHIVER_BACKGROUND_CRAWL_ENABLED", "true")

    environment = _configure_environment(args, tmp_path, model_proxy_url=relay)

    encoded = run_round.os.environ[
        "AICHIVER_SITE_AI_AUTHORING_PROXY_POOL_JSON"
    ]
    assert upstream not in encoded
    assert run_round.os.environ["AICHIVER_SITE_AI_LLM_MODEL"] == "gpt-6-luna"
    assert environment["AICHIVER_BACKGROUND_CRAWL_ENABLED"] == "false"
    assert environment["AICHIVER_SITE_AI_TURN_TIMEOUT_SECONDS"] == "10800"
    assert json.loads(encoded) == {
        "routes": [{"name": "capture-proxy", "url": relay}]
    }


def test_marker_scan_detects_values_split_across_chunks(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    marker = b"http://127.0.0.1:20171"
    path.write_bytes(b"x" * (64 * 1024 - 8) + marker + b"tail")

    assert _files_contain_marker([path], marker) is True
    assert _files_contain_marker([path], b"not-present") is False


def test_formal_input_snapshot_uses_direct_structure_not_decorative_hashes() -> None:
    before = {
        "profile": "aichiver-site-ai-formal-input-snapshot-v1",
        "git_head": "a" * 40,
        "file_count": 1,
        "total_bytes": 4,
        "files": [
            {
                "path": "src/example.py",
                "bytes": 4,
                "mtime_ns": 10,
                "ctime_ns": 11,
                "mode": 33188,
            }
        ],
    }
    after = json.loads(json.dumps(before))

    assert _formal_authoring_input_changes(before, after) == []
    assert _formal_authoring_input_summary(before) == {
        "profile": "aichiver-site-ai-formal-input-snapshot-v1",
        "git_head": "a" * 40,
        "file_count": 1,
        "total_bytes": 4,
    }
    assert "sha" not in json.dumps(before).casefold()

    after["files"][0]["ctime_ns"] = 12
    assert _formal_authoring_input_changes(before, after) == [
        "src/example.py"
    ]


def test_formal_input_change_is_inconclusive_not_failed() -> None:
    report = {
        "status": "running",
        "formal_inputs_changed_during_round": True,
    }

    status = _classify_exception_status(report)

    assert status == "inconclusive"
    assert report["status"] == "inconclusive"
    assert report["inconclusive_reason"] == "formal_input_changed_during_round"


def test_codex_source_state_changed_components_are_value_free() -> None:
    before = {
        "config": {"selected_provider": "provider-a", "bytes": 1},
        "transport": {"present": True, "bytes": 2},
        "auth": {"present": True, "bytes": 3},
    }
    after = {
        "config": {"selected_provider": "provider-b", "bytes": 1},
        "transport": {"present": True, "bytes": 2},
        "auth": {"present": True, "bytes": 4},
    }

    assert _codex_source_state_changed_components(before, after) == (
        "config",
        "auth",
    )


def test_codex_source_state_change_before_model_is_inconclusive() -> None:
    report = {
        "status": "running",
        "codex_source_state_changed_before_model": True,
    }

    status = _classify_exception_status(report)

    assert status == "inconclusive"
    assert report["status"] == "inconclusive"
    assert report["inconclusive_reason"] == "codex_source_state_changed_before_model"


def test_finalize_marks_provider_state_change_without_overwriting_failure(
    tmp_path: Path,
    monkeypatch,
) -> None:
    output_root = tmp_path / "output"
    output_root.mkdir()
    (output_root / "formal-inputs-before.json").write_text("{}", encoding="utf-8")
    external_round = tmp_path / "external"
    external_round.mkdir()
    before = {
        "config": {"selected_provider": "provider-a"},
        "transport": {"present": True},
        "auth": {"present": True, "bytes": 3},
    }
    after = {
        "config": {"selected_provider": "provider-a"},
        "transport": {"present": True},
        "auth": {"present": True, "bytes": 4},
    }
    report = {
        "status": "failed",
        "failure": {"kind": "AgentGenerationError"},
        "codex_source_state_before": before,
    }

    monkeypatch.setattr(
        run_round,
        "_formal_authoring_input_snapshot",
        lambda *args, **kwargs: {},
    )
    monkeypatch.setattr(run_round, "_formal_authoring_input_changes", lambda *args: [])
    monkeypatch.setattr(
        run_round,
        "_formal_authoring_input_content_changes",
        lambda *args: [],
    )
    monkeypatch.setattr(run_round, "_codex_source_state_snapshot", lambda: after)
    monkeypatch.setattr(run_round, "_schema_snapshot", lambda: {"tables": {}})
    monkeypatch.setattr(run_round, "_copy_agent_audit", lambda *args: [])
    monkeypatch.setattr(run_round, "_prompt_exposure_audit", lambda *args: {})
    monkeypatch.setattr(run_round, "_provider_event_summary", lambda *args: {})

    _finalize_report_artifacts(
        args=SimpleNamespace(proxy_url=""),
        output_root=output_root,
        external_round=external_round,
        report=report,
    )

    assert report["status"] == "inconclusive"
    assert report["inconclusive_reason"] == "codex_source_state_changed_during_round"
    assert report["codex_source_state_changed_components"] == ["auth"]
    assert report["failure"] == {"kind": "AgentGenerationError"}


def test_pre_model_input_change_takes_precedence_and_keeps_failure_diagnostics() -> None:
    report = {
        "status": "running",
        "formal_inputs_changed_before_model": True,
        "failure": {"kind": "RuntimeError"},
    }

    status = _classify_exception_status(report)

    assert status == "inconclusive"
    assert report["inconclusive_reason"] == "formal_input_changed_before_model"
    assert report["failure"] == {"kind": "RuntimeError"}


def test_ordinary_exception_remains_failed() -> None:
    report = {"status": "running"}

    assert _classify_exception_status(report) == "failed"
    assert report["status"] == "failed"


def test_codex_provider_usage_limit_is_inconclusive() -> None:
    failure = LLMError(
        "provider interrupted",
        metrics=TurnMetrics(
            adapter="codex", model="test", effort="high", elapsed_seconds=1,
            failure_category="usage_limit",
        ),
    )
    report = {
        "status": "running",
        "failure": _exception_summary(failure),
    }

    status = _classify_exception_status(report)

    assert status == "inconclusive"
    assert report["inconclusive_reason"] == "codex_provider_usage_limit"
    assert report["failure"] == {
        "kind": "LLMError",
        "exception_chain": ["LLMError"],
        "adapter": "codex",
        "provider_failure_category": "usage_limit",
        "inconclusive": True,
    }


def test_codex_turn_timeout_is_inconclusive() -> None:
    failure = LLMError(
        "provider timed out",
        metrics=TurnMetrics(
            adapter="codex", model="test", effort="high", elapsed_seconds=1,
            timed_out=True,
        ),
    )
    report = {
        "status": "running",
        "failure": _exception_summary(failure),
    }

    status = _classify_exception_status(report)

    assert status == "inconclusive"
    assert report["status"] == "inconclusive"
    assert report["inconclusive_reason"] == "codex_turn_timeout"
    assert report["failure"]["timed_out"] is True


def test_nested_llm_error_preserves_structured_timeout_evidence() -> None:
    failure = RuntimeError("authoring could not complete")
    failure.__cause__ = LLMError(
        "provider timed out",
        metrics=TurnMetrics(
            adapter="codex", model="test", effort="high", elapsed_seconds=1,
            timed_out=True,
        ),
    )
    report = {
        "status": "running",
        "failure": _exception_summary(failure),
    }

    status = _classify_exception_status(report)

    assert status == "inconclusive"
    assert report["inconclusive_reason"] == "codex_turn_timeout"


def test_non_codex_timeout_remains_failed() -> None:
    report = {
        "status": "running",
        "failure": {
            "kind": "TimeoutExpired",
            "exception_chain": ["TimeoutExpired"],
        },
    }

    assert _classify_exception_status(report) == "failed"
    assert report["status"] == "failed"


def test_server_audit_metrics_are_checkpointed_for_the_exact_job(tmp_path: Path) -> None:
    report = {"status": "running", "final_job": {"job_id": 7}}
    run_root = tmp_path / "runs"
    for name, turns in (
        ("job-7-authoring-a", [TurnMetrics(adapter="fake", model="m", effort="high", elapsed_seconds=2, timed_out=True).as_dict()]),
        ("job-7-discovery-b", [TurnMetrics(adapter="fake", model="m", effort="high", elapsed_seconds=1).as_dict()]),
        ("job-8-authoring-c", [TurnMetrics(adapter="fake", model="m", effort="high", elapsed_seconds=100).as_dict()]),
    ):
        target = run_root / name
        target.mkdir(parents=True)
        target.joinpath("result.json").write_text(json.dumps({"turns": turns}), encoding="utf-8")

    _checkpoint_audit_metrics(tmp_path, report, run_root)

    partial = json.loads((tmp_path / "round-report.partial.json").read_text())
    assert partial["generation_metrics"]["turns"] == 1
    assert partial["generation_metrics"]["elapsed_seconds"] == 2
    assert partial["generation_metrics"]["timed_out"] is True
    assert partial["discovery_metrics"]["elapsed_seconds"] == 1
    assert partial["failure"]["timed_out"] is True


def test_mark_inconclusive_keeps_first_reason() -> None:
    report = {
        "status": "inconclusive",
        "inconclusive_reason": "workflow_step_limit",
    }

    _mark_inconclusive(report, reason="formal_input_changed_during_round")

    assert report == {
        "status": "inconclusive",
        "inconclusive_reason": "workflow_step_limit",
    }


def test_report_hash_scrub_preserves_git_identity_and_bytes() -> None:
    value = {
        "candidate_commit_oid": "a" * 40,
        "bytes": 12,
        "knowledge_manifest_sha256": "legacy",
        "nested": {"digest": "legacy", "path": "router.py"},
        "rows": [{"sha256": "legacy", "count": 1}],
    }

    scrubbed = _without_report_hash_fields(value)

    assert scrubbed == {
        "candidate_commit_oid": "a" * 40,
        "bytes": 12,
        "nested": {"path": "router.py"},
        "rows": [{"count": 1}],
    }


def test_provider_event_summary_exposes_shape_without_model_content(
    tmp_path: Path,
) -> None:
    first = tmp_path / "run-a" / "events.jsonl"
    second = tmp_path / "run-b" / "events.jsonl"
    _event(first, {"type": "thread.started", "thread_id": "secret-thread"})
    _event(
        first,
        {
            "type": "item.completed",
            "item": {
                "type": "command_execution",
                "command": "curl https://secret.example/private",
                "status": "completed",
            },
        },
    )
    _event(
        second,
        {
            "type": "item.completed",
            "item": {
                "type": "reasoning",
                "text": "private chain content",
                "status": "failed",
            },
        },
    )
    with second.open("ab") as handle:
        handle.write(b"not-json\n")

    result = _provider_event_summary(tmp_path)

    assert result == {
        "event_files": [
            "run-a/events.jsonl",
            "run-b/events.jsonl",
        ],
        "event_count": 3,
        "malformed_event_count": 1,
        "event_bytes": first.stat().st_size + second.stat().st_size,
        "event_type_counts": {
            "item.completed": 2,
            "thread.started": 1,
        },
        "item_type_counts": {
            "command_execution": 1,
            "reasoning": 1,
        },
        "failed_event_count": 1,
        "first_event_type": "thread.started",
        "last_event_type": "item.completed",
    }
    encoded = json.dumps(result, ensure_ascii=False)
    assert "secret-thread" not in encoded
    assert "secret.example" not in encoded
    assert "private chain content" not in encoded


def test_provider_event_summary_counts_combined_failure_record_once(
    tmp_path: Path,
) -> None:
    events = tmp_path / "run" / "events.jsonl"
    _event(
        events,
        {
            "type": "turn.failed",
            "item": {"type": "command_execution", "status": "failed"},
        },
    )

    result = _provider_event_summary(tmp_path)

    assert result["event_count"] == 1
    assert result["failed_event_count"] == 1


def test_collect_candidate_exports_exact_paginated_utf8_and_binary_over_http(tmp_path: Path) -> None:
    commit = "a" * 40
    notes = tmp_path / "report" / "notes" / "global-notes.md"
    notes.parent.mkdir(parents=True)
    notes.write_text("Round draft", encoding="utf-8")
    text = "你好\n".encode()
    binary = b"\x00\xffimage"
    files = {"router.py": text, "assets/image.bin": binary}
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request):
        seen.append(request)
        assert request.method == "GET"
        assert request.url.params["candidate_commit_oid"] == commit
        offset = int(request.url.params["offset"])
        common = {"candidate_commit_oid": commit, "offset": offset}
        if request.url.path.endswith("/candidate/files"):
            relative = tuple(files)[offset]
            return httpx.Response(200, json={
                **common, "items": [{"path": relative, "size": len(files[relative]), "executable": relative == "router.py"}],
                "total": 2, "has_more": offset == 0, "next_offset": 1 if offset == 0 else None,
            })
        relative = request.url.path.split("/candidate/files/", 1)[1]
        data = files[relative]
        end = min(offset + (3 if relative == "router.py" else 2), len(data))
        chunk = data[offset:end]
        return httpx.Response(200, json={
            **common, "path": relative, "size": len(data),
            "encoding": "utf-8" if relative == "router.py" else "base64",
            "content": chunk.decode() if relative == "router.py" else base64.b64encode(chunk).decode(),
            "content_bytes": len(chunk), "has_more": end < len(data),
            "next_offset": end if end < len(data) else None,
        })

    with OperatorHttpClient("http://test", transport=httpx.MockTransport(handler)) as client:
        result = _collect_candidate(
            client=client,
            snapshot={"candidate_commit_oid": commit, "claim_epoch": 2, "job_id": 7},
            output_root=tmp_path / "report",
        )

    candidate = tmp_path / "report" / "candidate"
    assert candidate.joinpath("router.py").read_bytes() == text
    assert candidate.joinpath("assets/image.bin").read_bytes() == binary
    assert candidate.joinpath("router.py").stat().st_mode & 0o111
    assert not candidate.joinpath("assets/image.bin").stat().st_mode & 0o111
    assert result["global_notes_path"] == str(notes)
    assert result["global_notes_scope"] == "round_local_only"
    assert len(seen) == 9


def _job(state: str, job_id: int = 7) -> dict:
    return {"job_id": job_id, "state": state, "claim_epoch": 2, "candidate_commit_oid": "a" * 40}


@pytest.mark.parametrize("job_id", [7, 0, -7])
def test_authoring_submits_once_and_only_polls_http(tmp_path: Path, job_id: int) -> None:
    states = iter(["generating", "validating", "awaiting_review"])
    calls = []
    report = {"apex_domain_id": 11}

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.method == "POST":
            assert json.loads(request.content) == {
                "apex_domain_id": 11, "operation": "select", "target_package_id": None, "instruction": None,
            }
            return httpx.Response(200, json=_job("queued", job_id))
        return httpx.Response(200, json=_job(next(states), job_id))

    with OperatorHttpClient("http://test", transport=httpx.MockTransport(handler)) as client:
        final = run_round._wait_for_authoring(
            client, args=SimpleNamespace(poll_seconds=0.001),
            report=report, output_root=tmp_path,
        )

    assert final == _job("awaiting_review", job_id)
    assert calls == [("POST", "/api/site-ai/jobs")] + [("GET", f"/api/site-ai/jobs/{job_id}")] * 3
    assert "inconclusive_reason" not in report


def test_authoring_wait_has_no_cumulative_timeout_or_manual_revision(tmp_path: Path, monkeypatch) -> None:
    elapsed = 0.0
    sleeps = []

    def sleep(seconds):
        nonlocal elapsed
        sleeps.append(seconds)
        elapsed += 86400.0

    monkeypatch.setattr(run_round.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(run_round.time, "sleep", sleep)
    states = iter(["generating", "generating", "validating", "awaiting_review"])
    calls = []
    report = {"apex_domain_id": 11}

    def handler(request):
        calls.append((request.method, request.url.path))
        state = "queued" if request.method == "POST" else next(states)
        return httpx.Response(200, json=_job(state))

    with OperatorHttpClient("http://test", transport=httpx.MockTransport(handler)) as client:
        run_round._wait_for_authoring(
            client, args=SimpleNamespace(poll_seconds=1800), report=report, output_root=tmp_path,
        )

    assert calls == [("POST", "/api/site-ai/jobs")] + [("GET", "/api/site-ai/jobs/7")] * 4
    assert sleeps == [1800, 1800, 1800]
    assert elapsed > 10800 * 2
    assert report["final_job"] == _job("awaiting_review")
    assert report["authoring_observation"] == {
        "poll_interval_seconds": 1800, "overall_timeout_seconds": None,
    }
    assert "inconclusive_reason" not in report
    observations = [json.loads(line) for line in tmp_path.joinpath("progress.jsonl").read_text().splitlines()]
    assert len(observations) == 4
    assert all(set(item) == {"at", "event", "job_id", "state", "claim_epoch"} for item in observations)


def test_authoring_lost_submission_is_not_retried_on_rerun(tmp_path: Path) -> None:
    calls = []
    report = {"apex_domain_id": 11}

    def handler(request):
        calls.append(request.method)
        raise httpx.ReadError("response lost", request=request)

    with OperatorHttpClient("http://test", transport=httpx.MockTransport(handler)) as client:
        args = SimpleNamespace(poll_seconds=0.1)
        with pytest.raises(OperatorHttpError):
            run_round._wait_for_authoring(client, args=args, report=report, output_root=tmp_path)
        persisted = json.loads(tmp_path.joinpath("round-report.partial.json").read_text())
        with pytest.raises(RuntimeError, match="outcome is unknown"):
            run_round._wait_for_authoring(client, args=args, report=persisted, output_root=tmp_path)

    assert calls == ["POST"]


def test_authoring_resumes_known_job_without_another_post(tmp_path: Path) -> None:
    calls = []
    report = {"apex_domain_id": 11, "submission_started": True, "start_receipt": _job("queued")}

    def handler(request):
        calls.append(request.method)
        return httpx.Response(200, json=_job("failed"))

    with OperatorHttpClient("http://test", transport=httpx.MockTransport(handler)) as client:
        final = run_round._wait_for_authoring(
            client, args=SimpleNamespace(poll_seconds=0.1), report=report, output_root=tmp_path,
        )

    assert calls == ["GET"]
    assert final["state"] == "failed"
    assert "inconclusive_reason" not in report


def test_interrupted_candidate_download_can_be_repeated_without_partial_files(tmp_path: Path) -> None:
    interrupted = True

    def handler(request):
        nonlocal interrupted
        common = {"candidate_commit_oid": "a" * 40, "offset": 0, "has_more": False, "next_offset": None}
        if request.url.path.endswith("/candidate/files"):
            return httpx.Response(200, json={
                **common, "total": 1,
                "items": [{"path": "router.py", "size": 4, "executable": False}],
            })
        if interrupted:
            interrupted = False
            raise httpx.ReadError("download interrupted", request=request)
        return httpx.Response(200, json={
            **common, "path": "router.py", "size": 4, "encoding": "utf-8",
            "content": "pass", "content_bytes": 4,
        })

    with OperatorHttpClient("http://test", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(OperatorHttpError):
            _collect_candidate(client=client, snapshot=_job("awaiting_review"), output_root=tmp_path)
        assert list(tmp_path.iterdir()) == []
        _collect_candidate(client=client, snapshot=_job("awaiting_review"), output_root=tmp_path)
    assert tmp_path.joinpath("candidate", "router.py").read_text() == "pass"


@pytest.mark.parametrize("turn_timeout_seconds", [10800, 14400])
def test_prepare_preserves_seed_storage_and_writes_private_round_configuration(
    tmp_path: Path, monkeypatch, turn_timeout_seconds: float,
) -> None:
    from aichiver.db import session

    monkeypatch.setattr(run_round.os, "environ", dict(run_round.os.environ))
    artifacts = tmp_path / "captured-artifacts"
    package_store = tmp_path / "captured-packages"
    for name, value in {
        "AICHIVER_APPLICATION_DEPLOYMENT_REVISION": "prepared-test",
        "AICHIVER_DATABASE_URL": "postgresql+psycopg://user:secret@localhost/test",
        "AICHIVER_DATABASE_OWNER_ROLE": "test_owner",
        "AICHIVER_LOCAL_ARTIFACT_ROOT": str(artifacts),
        "AICHIVER_SITE_AI_PACKAGE_STORE_ROOT": str(package_store),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(run_round, "ROUNDS_ROOT", tmp_path / "rounds")
    monkeypatch.setattr(session, "SessionLocal", lambda: nullcontext(SimpleNamespace(scalar=lambda statement: 11)))
    monkeypatch.setattr(run_round, "_topic_profile_contract", lambda: {"seed_urls": list(run_round.SEED_URLS)})
    monkeypatch.setattr(run_round, "_schema_snapshot", lambda: {"tables": {"capture": []}})
    monkeypatch.setattr(run_round, "_codex_source_state_snapshot", lambda: {})
    monkeypatch.setattr(run_round, "prepare_codex_home", lambda path: {"CODEX_HOME": str(path)})

    def source_snapshot(*, copy_root):
        copy_root.mkdir()
        return {"file_count": 0, "files": [], "total_bytes": 0, "git_head": "a" * 40}

    def data_snapshot(source, destination):
        assert source == artifacts / "packfiles"
        destination.mkdir()
        return {"tables": {"public.capture": [{"id": 1}]}}

    monkeypatch.setattr(run_round, "_formal_authoring_input_snapshot", source_snapshot)
    monkeypatch.setattr(run_round, "_initial_data_snapshot", data_snapshot)
    args = SimpleNamespace(
        round_id="test-round", external_root=tmp_path / "external",
        adapter="codex",
        model="gpt-6-luna", effort="max", proxy_url="http://127.0.0.1:20171", proxy_route="capture",
        turn_timeout_seconds=turn_timeout_seconds,
    )

    report = run_round._prepare(args)

    descriptor_path = Path(report["round_config"])
    descriptor = json.loads(descriptor_path.read_text())
    assert report["status"] == "prepared"
    assert report["apex_domain_id"] == 11
    assert report["codex_turn_timeout_seconds"] == turn_timeout_seconds
    assert float(descriptor["environment"]["AICHIVER_SITE_AI_TURN_TIMEOUT_SECONDS"]) == turn_timeout_seconds
    assert descriptor["environment"]["AICHIVER_LOCAL_ARTIFACT_ROOT"] == str(artifacts)
    assert descriptor["environment"]["AICHIVER_SITE_AI_PACKAGE_STORE_ROOT"] == str(package_store)
    assert descriptor["environment"]["AICHIVER_SITE_AI_AUTHORING_RUN_ROOT"] == str(tmp_path / "external" / "test-round" / "agent-runs")
    assert descriptor["llm"] == {"adapter": "codex", "model": "gpt-6-luna", "effort": "max", "command": None, "extra_args": []}
    assert descriptor["codex_environment"]["CODEX_HOME"] == str(tmp_path / "external" / "test-round" / "codex-home")
    assert descriptor_path.stat().st_mode & 0o777 == 0o600
    assert "secret" not in json.dumps(report)
    assert json.loads(Path(descriptor["initial_data_path"]).read_text())["tables"] == {"public.capture": [{"id": 1}]}


@pytest.mark.parametrize("relative", ["../outside.py", "/absolute.py", "a/../../outside.py", "a\\b.py"])
def test_candidate_export_rejects_paths_outside_its_root(tmp_path: Path, relative: str) -> None:
    def handler(request):
        return httpx.Response(200, json={
            "candidate_commit_oid": "a" * 40, "offset": 0,
            "items": [{"path": relative, "size": 0, "executable": False}],
            "total": 1, "has_more": False, "next_offset": None,
        })

    with OperatorHttpClient("http://test", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RuntimeError, match="unsafe candidate path"):
            _collect_candidate(
                client=client, snapshot=_job("awaiting_review"), output_root=tmp_path,
            )
    assert not tmp_path.parent.joinpath("outside.py").exists()
