from __future__ import annotations

import hashlib
import json
import os
import shutil
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import benchmark_site_ai_real_generation as benchmark


def test_benchmark_extracts_host_only_invocation_trace_from_failure_cause() -> None:
    cause = RuntimeError("timeout: HTTP helper timed out")
    cause.site_ai_invocation_trace = (  # type: ignore[attr-defined]
        {
            "phase": "trial",
            "call_index": 4,
            "method": "http.get",
            "target_sha256": "b" * 64,
            "result": "timeout",
        },
    )
    failure = RuntimeError("validation repair stopped")
    failure.__cause__ = cause

    assert benchmark._failure_invocation_trace(failure) == [
        {
            "phase": "trial",
            "call_index": 4,
            "method": "http.get",
            "target_sha256": "b" * 64,
            "target_class": None,
            "route_id": None,
            "requested_timeout_seconds": None,
            "effective_timeout_seconds": None,
            "started_ms": None,
            "finished_ms": None,
            "elapsed_ms": None,
            "result": "timeout",
            "error_kind": None,
            "http_status": None,
            "content_type": None,
            "body_bytes": None,
        }
    ]


def test_revision_instruction_has_strict_generic_release_gates() -> None:
    instruction = benchmark.REVISION_INSTRUCTION
    for phrase in (
        "bounded human-review repair of the current reviewed candidate, not fresh discovery",
        "Fix validation_summary first",
        "Static/frozen validation prove execution, not business acceptance",
        "trace every release gate",
        "full requested identity as parser input",
        "sentinel active value plus absent identity",
        "queried bounded seen-signature set",
        "surplus must rotate",
        "every shape must progress beyond probes",
        "too-small shares checkpoint or wait",
        "must stop every later helper, artifact, and DB call",
        "2 * 4 * ceil(N / 3)",
        "actual commit/rollback",
        "attempts never reset",
        "documented stable fields",
        "read the data guide once",
        "Persist valid primary content independently",
        "every new source key needs current evidence",
        "Prior candidate code is not source evidence",
        "inline or embedded reader-facing media",
        "reader-facing media",
        "artifact non-empty",
        "Distinguish absent, explicit null/empty, and malformed values",
        "host or MIME alone is insufficient",
        "signature/readability and exact ordered members",
        "must preserve and validate ordinal/direction/member consistency",
        "registered scheduler-shaped router call must itself create and verify",
        "prior direct calls, pre-existing rows, and probe-only output do not count",
        "stop when resolved",
    ):
        assert phrase in instruction
    assert len(instruction) < 2_500
    for marker in (
        "20171",
        "pixiv.net",
        "ugoira",
        "novel",
        "manga",
        "replay-proven",
    ):
        assert marker not in instruction.casefold()


def test_revision_instruction_does_not_expose_replay_origin() -> None:
    instruction = benchmark.REVISION_INSTRUCTION.casefold()

    assert "current reviewed candidate" in instruction
    assert "replay-proven" not in instruction


def _write_rollout(
    path: Path,
    *,
    content: str,
    expected_sha256: str | None,
) -> None:
    encoded = content.encode("utf-8")
    file_payload: dict[str, object] = {
        "path": "router.py",
        "content": content,
    }
    if expected_sha256 is not None:
        file_payload["expected_sha256"] = expected_sha256
    result = {
        "status": "ok",
        "items": [
            {
                "path": "router.py",
                "bytes": len(encoded),
                "sha256": hashlib.sha256(encoded).hexdigest(),
            }
        ],
    }
    event = {
        "type": "event_msg",
        "payload": {
            "type": "mcp_tool_call_end",
            "invocation": {
                "server": "webarchiver",
                "tool": "write_draft_files",
                "arguments": {"files": [file_payload]},
            },
            "result": {
                "Ok": {
                    "content": [
                        {"type": "text", "text": json.dumps(result)}
                    ]
                }
            },
        },
    }
    path.write_text(json.dumps(event) + "\n", encoding="utf-8")


def test_rollout_reconstruction_applies_revision_over_base_tree(
    tmp_path: Path,
) -> None:
    initial = "def run(ctx, request):\n    return 1\n"
    revised = "def run(ctx, request):\n    return 2\n"
    base_rollout = tmp_path / "base.jsonl"
    revision_rollout = tmp_path / "revision.jsonl"
    _write_rollout(base_rollout, content=initial, expected_sha256=None)
    _write_rollout(
        revision_rollout,
        content=revised,
        expected_sha256=hashlib.sha256(initial.encode("utf-8")).hexdigest(),
    )

    base = benchmark._reconstruct_rollout_candidate(base_rollout)
    final = benchmark._reconstruct_rollout_candidate(
        revision_rollout,
        base_tree=base,
    )

    assert final.get("router.py").data == revised.encode("utf-8")
    with pytest.raises(RuntimeError, match="CAS chain"):
        benchmark._reconstruct_rollout_candidate(revision_rollout)


def test_rollout_reconstruction_applies_ordered_patch_over_base_tree(
    tmp_path: Path,
) -> None:
    initial = "alpha = 1\nbeta = 1\n"
    revised = "alpha = 2\nbeta = 3\n"
    base_rollout = tmp_path / "base.jsonl"
    patch_rollout = tmp_path / "patch.jsonl"
    _write_rollout(base_rollout, content=initial, expected_sha256=None)
    digest = hashlib.sha256(initial.encode("utf-8")).hexdigest()
    result = {
        "status": "ok",
        "mode": "ordered_exact_replacements",
        "items": [
            {
                "path": "router.py",
                "action": "patched",
                "bytes": len(revised.encode("utf-8")),
                "sha256": hashlib.sha256(revised.encode("utf-8")).hexdigest(),
            }
        ],
    }
    event = {
        "type": "event_msg",
        "payload": {
            "type": "mcp_tool_call_end",
            "invocation": {
                "server": "webarchiver",
                "tool": "patch_draft_files",
                "arguments": {
                    "files": [
                        {
                            "path": "router.py",
                            "expected_sha256": digest,
                            "replacements": [
                                {"old": "alpha = 1", "new": "alpha = 2"},
                                {"old": "beta = 1", "new": "beta = 3"},
                            ],
                        }
                    ]
                },
            },
            "result": {
                "Ok": {"content": [{"type": "text", "text": json.dumps(result)}]}
            },
        },
    }
    patch_rollout.write_text(json.dumps(event) + "\n", encoding="utf-8")

    base = benchmark._reconstruct_rollout_candidate(base_rollout)
    final = benchmark._reconstruct_rollout_candidate(
        patch_rollout,
        base_tree=base,
    )

    assert final.get("router.py").data == revised.encode("utf-8")
    with pytest.raises(RuntimeError, match="patch CAS chain"):
        benchmark._reconstruct_rollout_candidate(
            patch_rollout,
            base_tree=final,
        )


def test_rollout_reconstruction_rejects_create_over_base_tree(
    tmp_path: Path,
) -> None:
    base_rollout = tmp_path / "base.jsonl"
    duplicate_rollout = tmp_path / "duplicate.jsonl"
    _write_rollout(base_rollout, content="initial", expected_sha256=None)
    _write_rollout(duplicate_rollout, content="replacement", expected_sha256=None)
    base = benchmark._reconstruct_rollout_candidate(base_rollout)

    with pytest.raises(RuntimeError, match="create target already exists"):
        benchmark._reconstruct_rollout_candidate(
            duplicate_rollout,
            base_tree=base,
        )


def test_rollout_reconstruction_applies_batch_delete_cas(
    tmp_path: Path,
) -> None:
    initial = "temporary"
    base_rollout = tmp_path / "base.jsonl"
    delete_rollout = tmp_path / "delete.jsonl"
    _write_rollout(base_rollout, content=initial, expected_sha256=None)
    digest = hashlib.sha256(initial.encode("utf-8")).hexdigest()
    result = {
        "status": "ok",
        "atomicity": "batch_preflight",
        "deleted_count": 1,
        "items": [{"path": "router.py", "sha256": digest}],
    }
    event = {
        "type": "event_msg",
        "payload": {
            "type": "mcp_tool_call_end",
            "invocation": {
                "server": "webarchiver",
                "tool": "delete_draft_files",
                "arguments": {
                    "files": [
                        {"path": "router.py", "expected_sha256": digest}
                    ]
                },
            },
            "result": {
                "Ok": {"content": [{"type": "text", "text": json.dumps(result)}]}
            },
        },
    }
    delete_rollout.write_text(json.dumps(event) + "\n", encoding="utf-8")

    base = benchmark._reconstruct_rollout_candidate(base_rollout)
    with pytest.raises(RuntimeError, match="no successful draft candidate"):
        benchmark._reconstruct_rollout_candidate(delete_rollout, base_tree=base)

    bad_event = json.loads(delete_rollout.read_text(encoding="utf-8"))
    bad_event["payload"]["invocation"]["arguments"]["files"][0][
        "expected_sha256"
    ] = "0" * 64
    delete_rollout.write_text(json.dumps(bad_event) + "\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="deletion CAS chain"):
        benchmark._reconstruct_rollout_candidate(delete_rollout, base_tree=base)


def test_replay_delta_rollouts_chain_over_candidate_and_preserve_digest_check(
    tmp_path: Path,
) -> None:
    from webarchiver.site_ai.package_tree import PackageTree, PackageTreeChanged

    candidate = tmp_path / "candidate"
    candidate.mkdir()
    initial = "def run(ctx, request):\n    return 1\n"
    revised = "def run(ctx, request):\n    return 2\n"
    final = "def run(ctx, request):\n    return 3\n"
    (candidate / "router.py").write_text(initial, encoding="utf-8")
    initial_digest = PackageTree.capture(candidate).digest

    delta_one = tmp_path / "delta-one.jsonl"
    delta_two = tmp_path / "delta-two.jsonl"
    _write_rollout(
        delta_one,
        content=revised,
        expected_sha256=hashlib.sha256(initial.encode("utf-8")).hexdigest(),
    )
    _write_rollout(
        delta_two,
        content=final,
        expected_sha256=hashlib.sha256(revised.encode("utf-8")).hexdigest(),
    )

    tree, sources = benchmark._load_replay_candidate(
        replay_rollout=None,
        replay_base_rollout=None,
        replay_candidate=candidate,
        replay_candidate_digest=initial_digest,
        replay_delta_rollouts=(delta_one, delta_two),
    )

    assert tree.get("router.py").data == final.encode("utf-8")
    assert [item["kind"] for item in sources["ordered_sources"]] == [
        "candidate",
        "delta_rollout",
        "delta_rollout",
    ]
    assert sources["delta_sources"] == [str(delta_one), str(delta_two)]
    with pytest.raises(PackageTreeChanged, match="digest changed"):
        benchmark._load_replay_candidate(
            replay_rollout=None,
            replay_base_rollout=None,
            replay_candidate=candidate,
            replay_candidate_digest="0" * 64,
            replay_delta_rollouts=(delta_one,),
        )


def test_replay_delta_rollouts_chain_over_rollout_base(
    tmp_path: Path,
) -> None:
    initial = "initial\n"
    revised = "revised\n"
    final = "final\n"
    base_rollout = tmp_path / "base.jsonl"
    revision_rollout = tmp_path / "revision.jsonl"
    delta_rollout = tmp_path / "delta.jsonl"
    _write_rollout(base_rollout, content=initial, expected_sha256=None)
    _write_rollout(
        revision_rollout,
        content=revised,
        expected_sha256=hashlib.sha256(initial.encode("utf-8")).hexdigest(),
    )
    _write_rollout(
        delta_rollout,
        content=final,
        expected_sha256=hashlib.sha256(revised.encode("utf-8")).hexdigest(),
    )

    tree, sources = benchmark._load_replay_candidate(
        replay_rollout=revision_rollout,
        replay_base_rollout=base_rollout,
        replay_candidate=None,
        replay_candidate_digest=None,
        replay_delta_rollouts=(delta_rollout,),
    )

    assert tree.get("router.py").data == final.encode("utf-8")
    assert sources["ordered_sources"] == [
        {"kind": "base_rollout", "source": str(base_rollout)},
        {"kind": "rollout", "source": str(revision_rollout)},
        {"kind": "delta_rollout", "source": str(delta_rollout)},
    ]
    bad_delta = tmp_path / "bad-delta.jsonl"
    _write_rollout(bad_delta, content="broken\n", expected_sha256="f" * 64)
    with pytest.raises(RuntimeError, match="CAS chain"):
        benchmark._load_replay_candidate(
            replay_rollout=revision_rollout,
            replay_base_rollout=base_rollout,
            replay_candidate=None,
            replay_candidate_digest=None,
            replay_delta_rollouts=(bad_delta,),
        )


def test_copy_replay_tree_preserves_digest_modes_and_inventory(
    tmp_path: Path,
) -> None:
    from webarchiver.site_ai.package_tree import (
        EXECUTABLE_FILE_MODE,
        REGULAR_FILE_MODE,
        PackageTree,
        PackageTreeEntry,
    )

    tree = PackageTree.from_entries(
        (
            PackageTreeEntry("lifecycle.py", REGULAR_FILE_MODE, b"LIMITS = {}\n"),
            PackageTreeEntry("tools/probe", EXECUTABLE_FILE_MODE, b"#!/bin/sh\n"),
        )
    )
    destination = tmp_path / "replay-candidate"

    result = benchmark._copy_replay_tree(tree, destination)

    assert result == {
        "digest": tree.digest,
        "file_count": 2,
        "bytes": 22,
        "files": ["lifecycle.py", "tools/probe"],
    }
    assert PackageTree.capture(destination).digest == tree.digest
    assert (destination / "lifecycle.py").stat().st_mode & 0o777 == 0o600
    assert (destination / "tools/probe").stat().st_mode & 0o777 == 0o700


def test_round_paths_keep_maximum_round_name_out_of_temp_ipc_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)
    round_name = "x" * 32
    paths = benchmark.RoundPaths.allocate(round_name)
    try:
        helper_socket = (
            paths.invocation_state
            / ("0" * 32)
            / "ipc"
            / "helper"
            / "helper.sock"
        )
        assert len(os.fsencode(helper_socket)) < benchmark._UNIX_SOCKET_SAFE_PATH_BYTES
        assert round_name not in os.fspath(paths.root)
        assert paths.report_dir == (
            tmp_path / ".artifacts" / "site-ai-real-generation" / round_name
        )
    finally:
        shutil.rmtree(paths.root, ignore_errors=True)
        shutil.rmtree(paths.report_dir, ignore_errors=True)


def test_runtime_preflight_retries_only_transient_public_target_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.route_packages import execution_context
    from webarchiver.site_ai import tool_live_fetch, tools

    @contextmanager
    def session_scope():
        yield object()

    runtime = SimpleNamespace(session_scope=session_scope)
    monkeypatch.setattr(
        execution_context,
        "current_execution_scope",
        lambda: object(),
    )
    monkeypatch.setattr(
        tools,
        "SiteAiToolContext",
        lambda **kwargs: SimpleNamespace(**kwargs),
    )
    monkeypatch.setattr(
        tool_live_fetch,
        "list_fetch_routes",
        lambda _context: {"status": "ok", "routes": []},
    )
    responses = [
        {
            "status": "error",
            "error": "network_target_blocked",
            "reason": "dns_resolution_failed",
        },
        {
            "status": "ok",
            "transport": "http",
            "route_id": "pool:auto",
            "http_status": 200,
            "content_type": "text/html",
            "fetched_at": "now",
            "body_bytes": 12,
        },
    ]
    calls: list[dict[str, object]] = []

    def fake_fetch(_context, arguments):
        calls.append(dict(arguments))
        return responses.pop(0)

    monkeypatch.setattr(tool_live_fetch, "fetch_live_url", fake_fetch)
    result = benchmark._runtime_preflight(runtime, 1)

    assert result["status"] == "ready"
    assert result["fetch"]["attempt_count"] == 2
    assert len(calls) == 2
    assert calls[0] == calls[1]
    assert "error" not in result["fetch"]
    assert "reason" not in result["fetch"]


def test_runtime_preflight_reports_only_allowlisted_failure_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.route_packages import execution_context
    from webarchiver.site_ai import tool_live_fetch, tools

    @contextmanager
    def session_scope():
        yield object()

    runtime = SimpleNamespace(session_scope=session_scope)
    monkeypatch.setattr(execution_context, "current_execution_scope", lambda: object())
    monkeypatch.setattr(tools, "SiteAiToolContext", lambda **kwargs: SimpleNamespace(**kwargs))
    monkeypatch.setattr(
        tool_live_fetch,
        "list_fetch_routes",
        lambda _context: {"status": "ok", "routes": []},
    )
    calls = 0

    def fake_fetch(_context, _arguments):
        nonlocal calls
        calls += 1
        return {
            "status": "error",
            "error": "untrusted-secret-bearing-error",
            "reason": "untrusted-secret-bearing-reason",
        }

    monkeypatch.setattr(tool_live_fetch, "fetch_live_url", fake_fetch)
    result = benchmark._runtime_preflight(runtime, 1)

    assert result["status"] == "failed"
    assert result["fetch"]["attempt_count"] == 1
    assert calls == 1
    assert "error" not in result["fetch"]
    assert "reason" not in result["fetch"]


def test_replay_delta_parser_preserves_order_and_rejects_missing_baseline() -> None:
    args = benchmark.build_parser().parse_args(
        [
            "--replay-rollout",
            "base.jsonl",
            "--replay-delta-rollout",
            "one.jsonl",
            "--replay-delta-rollout",
            "two.jsonl",
        ]
    )
    assert args.replay_delta_rollouts == [Path("one.jsonl"), Path("two.jsonl")]

    with pytest.raises(ValueError, match="requires --replay-candidate"):
        benchmark.run_round(
            round_name="test",
            mode="preflight",
            model="gpt-5.6-luna",
            effort="max",
            timeout_seconds=1,
            tool_budget=1,
            total_token_budget=1,
            uncached_token_budget=1,
            auto_accept=False,
            replay_delta_rollouts=(Path("delta.jsonl"),),
        )

    with pytest.raises(ValueError, match="replay_base_rollout requires replay_rollout"):
        benchmark.run_round(
            round_name="test",
            mode="preflight",
            model="gpt-5.6-luna",
            effort="max",
            timeout_seconds=1,
            tool_budget=1,
            total_token_budget=1,
            uncached_token_budget=1,
            auto_accept=False,
            replay_base_rollout=Path("base.jsonl"),
            replay_delta_rollouts=(Path("delta.jsonl"),),
        )

    with pytest.raises(SystemExit):
        benchmark.build_parser().parse_args(
            [
                "--replay-rollout",
                "one.jsonl",
                "--replay-candidate",
                "candidate",
            ]
        )


def test_replay_revision_uses_review_cas_and_real_generator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state: dict[str, object] = {
        "state": "awaiting_review",
        "candidate_digest": "a" * 64,
        "claim_epoch": 3,
    }
    calls: list[tuple[object, ...]] = []

    class Runner:
        generator = SimpleNamespace(generation_metrics_history=[{"model_invoked": True}])

        def modify(self, job_id: int, **kwargs: object) -> None:
            calls.append(("modify", job_id, kwargs))
            state.update(
                state="generating",
                candidate_digest=None,
            )

        def run_once(self, job_id: int) -> None:
            calls.append(("run_once", job_id))
            state.update(
                state="awaiting_review",
                candidate_digest="b" * 64,
                claim_epoch=4,
            )

    copied: list[tuple[int, str, Path]] = []

    def copy_candidate(_runtime, job_id, digest, destination):
        copied.append((job_id, digest, destination))
        return {"digest": digest}

    runtime = SimpleNamespace(runner=Runner())
    monkeypatch.setattr(benchmark, "_job", lambda _runtime, _job_id: dict(state))
    monkeypatch.setattr(benchmark, "_copy_candidate", copy_candidate)

    result = benchmark._run_replay_revision(
        runtime,
        paths=SimpleNamespace(report_dir=tmp_path),
        workflow={"status": "awaiting_review", "job_id": 11},
    )

    assert result["status"] == "awaiting_review"
    assert calls[0] == (
        "modify",
        11,
        {
            "instruction": benchmark.REVISION_INSTRUCTION,
            "expected_digest": "a" * 64,
            "expected_review_epoch": 3,
        },
    )
    assert calls[1] == ("run_once", 11)
    assert copied == [
        (11, "a" * 64, tmp_path / "candidate-before-review"),
        (11, "b" * 64, tmp_path / "candidate-after-review"),
    ]
    assert result["candidate-before-review"] == {"digest": "a" * 64}
    assert result["candidate-after-review"] == {"digest": "b" * 64}


def test_replay_revision_requires_frozen_review_proof(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        benchmark,
        "_job",
        lambda _runtime, _job_id: {"state": "generating"},
    )

    with pytest.raises(RuntimeError, match="must reach awaiting_review"):
        benchmark._run_replay_revision(
            SimpleNamespace(),
            paths=SimpleNamespace(report_dir=tmp_path),
            workflow={"status": "failed", "job_id": 11},
        )


def _round_metric(
    *,
    tool_calls: int,
    total_tokens: int,
    uncached_tokens: int,
    elapsed_seconds: float = 1.0,
) -> dict[str, object]:
    def observed(divisor: int) -> dict[str, int]:
        return {
            "completed_tool_calls": tool_calls // divisor,
            "cumulative_total_tokens": total_tokens // divisor,
            "uncached_input_plus_output_tokens": uncached_tokens // divisor,
        }

    return {
        "elapsed_seconds": elapsed_seconds,
        # These aggregates deliberately double-count a resumed session. The
        # final stream snapshot is the authoritative per-generation value.
        "tool_call_count": tool_calls * 2,
        "usage": {
            "total_tokens": total_tokens * 2,
            "uncached_input_tokens": uncached_tokens * 2,
            "output_tokens": 0,
        },
        "turns": [
            {
                "stream_budget": {
                    "profile": "webarchiver-codex-stream-budget-v1",
                    "configured": True,
                    "observer_attached": True,
                    "observed": observed(2),
                }
            },
            {
                "stream_budget": {
                    "profile": "webarchiver-codex-stream-budget-v1",
                    "configured": True,
                    "observer_attached": True,
                    "observed": observed(1),
                }
            },
        ],
    }


def test_round_budget_is_cumulative_and_passes_only_remaining_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]

    class Delegate:
        def __init__(self) -> None:
            self.generation_metrics_history: list[dict[str, object]] = []
            self.environments: list[dict[str, str | None]] = []
            self.metrics = [
                _round_metric(
                    tool_calls=3,
                    total_tokens=100,
                    uncached_tokens=20,
                    elapsed_seconds=2.0,
                ),
                _round_metric(
                    tool_calls=2,
                    total_tokens=50,
                    uncached_tokens=10,
                    elapsed_seconds=1.0,
                ),
            ]

        def generate(self, _request: object) -> str:
            self.environments.append(
                {
                    name: os.environ.get(env)
                    for name, env in benchmark._RoundBudgetGenerator._ENV.items()
                }
            )
            self.generation_metrics_history.append(self.metrics.pop(0))
            return "ready"

    for index, env in enumerate(benchmark._RoundBudgetGenerator._ENV.values()):
        monkeypatch.setenv(env, f"original-{index}")
    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=50,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: now[0],
    )

    assert budget.generate(object()) == "ready"
    now[0] = 105.0
    assert budget.generate(object()) == "ready"

    assert delegate.environments == [
        {
            "wall_seconds": "50.0",
            "tool_calls": "10",
            "total_tokens": "1000",
            "uncached_tokens": "100",
        },
        {
            "wall_seconds": "45.0",
            "tool_calls": "7",
            "total_tokens": "900",
            "uncached_tokens": "80",
        },
    ]
    for index, env in enumerate(benchmark._RoundBudgetGenerator._ENV.values()):
        assert os.environ[env] == f"original-{index}"
    snapshot = budget.snapshot()
    assert snapshot["consumed"] == {
        "wall_seconds": 5.0,
        "model_elapsed_seconds": 3.0,
        "tool_calls": 5,
        "total_tokens": 150,
        "uncached_tokens": 30,
    }
    assert snapshot["remaining"] == {
        "wall_seconds": 45.0,
        "tool_calls": 5.0,
        "total_tokens": 850.0,
        "uncached_tokens": 70.0,
    }
    assert snapshot["model_calls"] == 2
    assert snapshot["exhausted"] is False


def test_round_budget_stops_before_delegate_after_limit_is_consumed() -> None:
    class Delegate:
        def __init__(self) -> None:
            self.calls = 0
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.calls += 1
            self.generation_metrics_history.append(
                _round_metric(
                    tool_calls=2,
                    total_tokens=10,
                    uncached_tokens=5,
                )
            )
            return "ready"

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=2,
        total_tokens=100,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    budget.generate(object())
    with pytest.raises(benchmark._RoundModelBudgetExceeded) as raised:
        budget.generate(object())

    assert delegate.calls == 1
    assert raised.value.round_budget["exhausted"] is True
    assert raised.value.round_budget["stop_reason"] == "limit_reached"


def test_round_budget_counts_exception_metrics_and_restores_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class MeteredFailure(RuntimeError):
        def __init__(self) -> None:
            self.metrics = _round_metric(
                tool_calls=4,
                total_tokens=200,
                uncached_tokens=40,
            )
            super().__init__("provider failed")

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []
        calls = 0

        def generate(self, _request: object) -> None:
            self.calls += 1
            raise MeteredFailure

    tool_env = benchmark._RoundBudgetGenerator._ENV["tool_calls"]
    monkeypatch.setenv(tool_env, "original")
    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=4,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(MeteredFailure):
        budget.generate(object())
    assert os.environ[tool_env] == "original"
    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(object())

    assert delegate.calls == 1
    assert budget.snapshot()["consumed"]["total_tokens"] == 200


def test_round_budget_malformed_exception_metrics_preserve_original_failure() -> None:
    class MeteredFailure(RuntimeError):
        metrics = {"tool_call_count": "not-an-integer"}

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []
        calls = 0

        def generate(self, _request: object) -> None:
            self.calls += 1
            raise MeteredFailure("provider failed")

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(MeteredFailure, match="provider failed"):
        budget.generate(object())
    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(object())

    snapshot = budget.snapshot()
    assert delegate.calls == 1
    assert snapshot["usage_complete"] is False
    assert snapshot["stop_reason"] == "model_call_metrics_unavailable"


@pytest.mark.parametrize("shape", ["partial", "stale"])
def test_round_budget_rejects_partial_or_stale_stream_snapshots(shape: str) -> None:
    metric = _round_metric(
        tool_calls=3,
        total_tokens=100,
        uncached_tokens=20,
    )
    turns = metric["turns"]
    assert isinstance(turns, list)
    if shape == "partial":
        final_turn = turns[-1]
        assert isinstance(final_turn, dict)
        stream_budget = final_turn["stream_budget"]
        assert isinstance(stream_budget, dict)
        stream_budget["observed"] = {"completed_tool_calls": 3}
    else:
        turns.append({"status": "failed"})

    class Delegate:
        def __init__(self) -> None:
            self.calls = 0
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.calls += 1
            self.generation_metrics_history.append(metric)
            return "ready"

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    assert budget.generate(object()) == "ready"
    snapshot = budget.snapshot()
    assert snapshot["usage_complete"] is False
    assert snapshot["exhausted"] is True
    assert snapshot["stop_reason"] == "model_call_metrics_unavailable"
    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(object())
    assert delegate.calls == 1


def test_round_budget_hostile_exception_diagnostics_preserve_original_failure() -> None:
    class HostileFailure(RuntimeError):
        def __getattribute__(self, name: str) -> object:
            if name in {"metrics", "exceptions"}:
                raise KeyboardInterrupt("forged provider diagnostics")
            return super().__getattribute__(name)

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []
        calls = 0

        def generate(self, _request: object) -> None:
            self.calls += 1
            raise HostileFailure("provider failed")

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(HostileFailure, match="provider failed"):
        budget.generate(object())
    snapshot = budget.snapshot()
    assert snapshot["usage_complete"] is False
    assert snapshot["stop_reason"] == "model_call_metrics_unavailable"


def test_round_budget_hostile_history_fails_closed_without_calling_model() -> None:
    class Delegate:
        calls = 0

        @property
        def generation_metrics_history(self) -> list[dict[str, object]]:
            raise KeyboardInterrupt("forged metrics history")

        def generate(self, _request: object) -> None:
            self.calls += 1

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(object())
    assert delegate.calls == 0
    assert budget.snapshot()["stop_reason"] == "model_call_metrics_unavailable"


@pytest.mark.parametrize("shape", ["top_level", "attempts"])
def test_round_budget_accepts_real_codex_turn_snapshot_shapes(shape: str) -> None:
    observed = {
        "completed_tool_calls": 3,
        "cumulative_total_tokens": 100,
        "uncached_input_plus_output_tokens": 20,
    }
    stream_budget = {
        "profile": "webarchiver-codex-stream-budget-v1",
        "configured": True,
        "observer_attached": True,
        "observed": observed,
    }
    metric: dict[str, object] = {"elapsed_seconds": 1.0}
    if shape == "top_level":
        metric["stream_budget"] = stream_budget
    else:
        metric["attempts"] = [{"stream_budget": stream_budget}]

    class Delegate:
        def __init__(self) -> None:
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.generation_metrics_history.append(metric)
            return "ready"

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    assert budget.generate(object()) == "ready"
    assert budget.snapshot()["usage_complete"] is True
    assert budget.snapshot()["consumed"]["tool_calls"] == 3
    assert budget.snapshot()["consumed"]["total_tokens"] == 100
    assert budget.snapshot()["consumed"]["uncached_tokens"] == 20


def test_round_budget_ignores_preexisting_history_before_round_offset() -> None:
    class Delegate:
        def __init__(self) -> None:
            self.generation_metrics_history: list[dict[str, object]] = [
                {"legacy": "not a stream snapshot"}
            ]

        def generate(self, _request: object) -> str:
            self.generation_metrics_history.append(
                _round_metric(
                    tool_calls=2,
                    total_tokens=10,
                    uncached_tokens=5,
                )
            )
            return "ready"

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=100,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    assert budget.generate(object()) == "ready"
    assert budget.snapshot()["usage_complete"] is True
    assert budget.snapshot()["consumed"]["tool_calls"] == 2


def test_round_budget_fails_closed_when_model_call_metrics_are_unavailable() -> None:
    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []
        calls = 0

        def generate(self, _request: object) -> None:
            self.calls += 1
            raise RuntimeError("unmetered failure")

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(RuntimeError, match="unmetered"):
        budget.generate(object())
    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(object())

    snapshot = budget.snapshot()
    assert delegate.calls == 1
    assert snapshot["usage_complete"] is False
    assert snapshot["stop_reason"] == "model_call_metrics_unavailable"
