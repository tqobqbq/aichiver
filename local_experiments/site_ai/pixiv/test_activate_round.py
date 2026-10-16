from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

import httpx
import pytest

from aichiver.cli.http_client import OperatorHttpClient, OperatorHttpError
from local_experiments.site_ai.pixiv import activate_round as activation
from local_experiments.site_ai.pixiv.activate_round import (
    _candidate_table_names,
    _jsonable,
    _quote_identifier,
    _quote_qualified_table,
    _require_activation_gate,
)


def _report() -> dict[str, object]:
    snapshot = {
        "profile": "aichiver-site-ai-formal-input-snapshot-v1",
        "git_head": "f" * 40,
        "file_count": 12,
        "total_bytes": 4096,
    }
    return {
        "status": "completed",
        "formal_inputs_before": snapshot,
        "formal_inputs_after": dict(snapshot),
        "formal_inputs_changed_during_round": False,
        "final_job": {
            "state": "awaiting_review",
            "job_id": 7,
            "claim_epoch": 3,
            "candidate_commit_oid": "a" * 40,
        },
        "candidate": {"commit_oid": "a" * 40},
        "schema_before_generation": {"tables": {"platform": []}},
    }


def _args(**overrides: object) -> Namespace:
    values = {
        "round_id": "test-round",
        "accept_candidate": True,
        "accept_unqualified": False,
        "allow_noncomparable": False,
        "skip_live_fetch": True,
        "max_publication_seconds": 5.0,
        "poll_seconds": 1.0,
        "max_frontier_seconds": 30.0,
        "max_frontier_iterations": 2,
    }
    values.update(overrides)
    return Namespace(**values)


def test_activation_gate_requires_explicit_accept_and_qualified_stable_round() -> None:
    report = _report()
    evaluation = {"status": "qualified"}

    assert _require_activation_gate(_args(), report, evaluation) == (
        7,
        "a" * 40,
        3,
    )

    with pytest.raises(RuntimeError, match="explicit"):
        _require_activation_gate(
            _args(accept_candidate=False),
            report,
            evaluation,
        )
    with pytest.raises(RuntimeError, match="not qualified"):
        _require_activation_gate(
            _args(),
            report,
            {"status": "needs_iteration"},
        )
    changed = dict(report)
    changed["formal_inputs_changed_during_round"] = True
    with pytest.raises(RuntimeError, match="stable formal inputs"):
        _require_activation_gate(_args(), changed, evaluation)


def test_activation_gate_rejects_a_different_candidate_commit() -> None:
    report = _report()
    report["candidate"] = {"commit_oid": "b" * 40}

    with pytest.raises(RuntimeError, match="does not match the reviewed job"):
        _require_activation_gate(_args(), report, {"status": "qualified"})


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def activation_inputs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Namespace:
    args = _args(external_root=tmp_path / "external")
    rounds_root = tmp_path / "rounds"
    output_root = rounds_root / args.round_id
    report = _report()
    report["external_state"] = str(args.external_root / args.round_id)
    activation._write_json(output_root / "round-report.json", report)
    activation._write_json(output_root / "evaluation.json", {"status": "qualified"})
    monkeypatch.setattr(activation.generation, "ROUNDS_ROOT", rounds_root)
    monkeypatch.setattr(activation, "_platform_counts", lambda: {"captures": 2})
    monkeypatch.setattr(activation, "_active_binding", lambda _apex: {
        "package_id": 4, "package_active": True, "current_commit_oid": "a" * 40,
    })
    monkeypatch.setattr(activation, "_table_inventory", lambda: {})
    monkeypatch.setattr(activation, "_sample_tables", lambda _names, _inventory: {})
    clock = _Clock()
    monkeypatch.setattr(activation.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(activation.time, "sleep", clock.sleep)
    return args


def _mock_http(monkeypatch: pytest.MonkeyPatch, respond) -> list[httpx.Request]:
    requests: list[httpx.Request] = []

    def transport(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return respond(request)

    monkeypatch.setattr(
        OperatorHttpClient,
        "from_environment",
        lambda: OperatorHttpClient(
            "http://experiment.example",
            authorization="Bearer experiment-token",
            transport=httpx.MockTransport(transport),
        ),
    )
    return requests


def _job(state: str) -> dict[str, object]:
    return {
        "job_id": 7,
        "state": state,
        "candidate_commit_oid": "a" * 40,
        "claim_epoch": 3,
    }


def test_activation_accepts_the_exact_candidate_once_and_polls_http(
    monkeypatch: pytest.MonkeyPatch, activation_inputs: Namespace,
) -> None:
    states = iter(["awaiting_review", "publishing", "succeeded"])

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={"job_id": 7, "state": "publishing"})
        return httpx.Response(200, json=_job(next(states)))

    requests = _mock_http(monkeypatch, respond)

    result = activation._activate(activation_inputs)

    assert result["status"] == "activated_without_probe"
    assert result["quality_verdict"] == "not_assessed_by_activation"
    assert result["final_job"] == _job("succeeded")
    assert result["publication_timed_out"] is False
    assert result["knowledge_promoted"] is False
    assert result["app_origin"] == "http://experiment.example"
    assert [entry["job"]["state"] for entry in result["publication_timeline"]] == [
        "publishing", "succeeded",
    ]
    assert [(request.method, request.url.path) for request in requests] == [
        ("GET", "/api/site-ai/jobs/7"),
        ("POST", "/api/site-ai/jobs/7/review"),
        ("GET", "/api/site-ai/jobs/7"),
        ("GET", "/api/site-ai/jobs/7"),
    ]
    review = requests[1]
    assert json.loads(review.content) == {
        "action": "accept",
        "expected_candidate_commit_oid": "a" * 40,
        "expected_review_epoch": 3,
    }
    assert review.headers["Origin"] == "http://experiment.example"
    assert review.headers["Authorization"] == "Bearer experiment-token"
    output_root = activation.generation.ROUNDS_ROOT / activation_inputs.round_id
    assert json.loads((output_root / "activation-report.json").read_text()) == result
    assert not (output_root / "activation-report.partial.json").exists()


@pytest.mark.parametrize("state", ["failed", "cancelled", "rejected"])
def test_activation_stops_on_each_unsuccessful_terminal_state(
    monkeypatch: pytest.MonkeyPatch, activation_inputs: Namespace, state: str,
) -> None:
    activation_inputs.skip_live_fetch = False
    states = iter(["awaiting_review", state])

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={"job_id": 7, "state": "publishing"})
        return httpx.Response(200, json=_job(next(states)))

    def no_live_fetches(*_args, **_kwargs):
        pytest.fail("an unsuccessful activation must not run live fetches")

    monkeypatch.setattr(activation, "_run_live_fetches", no_live_fetches)
    requests = _mock_http(monkeypatch, respond)

    result = activation._activate(activation_inputs)

    assert result["status"] == "activation_failed"
    assert result["final_job"]["state"] == state
    assert result["publication_timed_out"] is False
    assert len(requests) == 3


def test_activation_wait_deadline_does_not_retry_accept_or_cancel_the_job(
    monkeypatch: pytest.MonkeyPatch, activation_inputs: Namespace,
) -> None:
    activation_inputs.max_publication_seconds = 0.5
    activation_inputs.poll_seconds = 0.2
    accepted = False

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal accepted
        if request.method == "POST":
            accepted = True
            return httpx.Response(202, json={"job_id": 7, "state": "publishing"})
        state = "publishing" if accepted else "awaiting_review"
        return httpx.Response(200, json=_job(state))

    requests = _mock_http(monkeypatch, respond)

    result = activation._activate(activation_inputs)

    assert result["status"] == "activation_pending"
    assert result["final_job"] == _job("publishing")
    assert result["publication_timed_out"] is True
    assert len(result["publication_timeline"]) == 3
    assert [request.url.path for request in requests if request.method == "POST"] == [
        "/api/site-ai/jobs/7/review",
    ]


def test_activation_does_not_retry_review_when_the_response_is_lost(
    monkeypatch: pytest.MonkeyPatch, activation_inputs: Namespace,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            raise httpx.ReadTimeout("review response lost", request=request)
        return httpx.Response(200, json=_job("awaiting_review"))

    requests = _mock_http(monkeypatch, respond)

    with pytest.raises(OperatorHttpError) as raised:
        activation._activate(activation_inputs)

    assert raised.value.payload["next_action"] == "inspect_server_state_before_resubmitting"
    assert [request.method for request in requests] == ["GET", "POST"]
    output_root = activation.generation.ROUNDS_ROOT / activation_inputs.round_id
    partial = json.loads((output_root / "activation-report.partial.json").read_text())
    assert partial["job_before_accept"] == _job("awaiting_review")


@pytest.mark.parametrize("status,exit_code", [(409, 1), (422, 2)])
def test_activation_command_preserves_operator_failure_details_and_exit_code(
    monkeypatch: pytest.MonkeyPatch, activation_inputs: Namespace, capsys,
    status: int, exit_code: int,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(status, json={"detail": "candidate review failed"})
        return httpx.Response(200, json=_job("awaiting_review"))

    requests = _mock_http(monkeypatch, respond)
    monkeypatch.setattr(activation, "_arguments", lambda: activation_inputs)

    assert activation.main() == exit_code

    result = json.loads(capsys.readouterr().out)
    assert result["failure"] == {
        "kind": "OperatorHttpError",
        "operator_error": {
            "error_kind": "operator_http_error",
            "http_status": status,
            "detail": {"detail": "candidate review failed"},
        },
    }
    assert [request.method for request in requests] == ["GET", "POST"]


@pytest.mark.parametrize("response", [
    [],
    {"job_id": 8, "state": "publishing"},
    {"job_id": 7, "state": []},
    {"job_id": 7, "state": "activated"},
    {"job_id": 7, "state": "activation_failed"},
])
def test_activation_rejects_invalid_job_responses_before_review(
    monkeypatch: pytest.MonkeyPatch, activation_inputs: Namespace, response: object,
) -> None:
    requests = _mock_http(monkeypatch, lambda _request: httpx.Response(200, json=response))

    with pytest.raises(RuntimeError, match="invalid Site-AI job response"):
        activation._activate(activation_inputs)

    assert [request.method for request in requests] == ["GET"]


@pytest.mark.parametrize("field,value", [
    ("max_publication_seconds", 0.0),
    ("max_publication_seconds", float("nan")),
    ("poll_seconds", float("inf")),
    ("poll_seconds", -1.0),
    ("max_frontier_seconds", float("inf")),
])
def test_activation_requires_finite_positive_wait_bounds(field: str, value: float) -> None:
    with pytest.raises(ValueError):
        activation._activate(_args(**{field: value}))


def test_candidate_table_inventory_uses_schema_delta_and_static_names() -> None:
    report = _report()
    evaluation = {
        "static_facts": {
            "table_names": ["works", "missing"],
        }
    }
    inventory = {
        "public.platform": {},
        "site_ai_pkg_1.works": {},
        "site_ai_pkg_1.media": {},
    }

    assert _candidate_table_names(report, evaluation, inventory) == [
        "site_ai_pkg_1.media",
        "site_ai_pkg_1.works",
    ]


def test_probe_serialization_is_bounded_and_identifier_quoting_is_exact() -> None:
    serialized = _jsonable("x" * 3_000)

    assert serialized["kind"] == "truncated-text"
    assert serialized["chars"] == 3_000
    assert len(serialized["prefix"]) == 2_000
    assert _jsonable(b"payload")["bytes"] == 7
    assert _quote_identifier('a"b') == '"a""b"'
    assert _quote_qualified_table('site_ai_pkg_1.a"b') == (
        '"site_ai_pkg_1"."a""b"'
    )
    assert _quote_qualified_table("unqualified") == '"unqualified"'
