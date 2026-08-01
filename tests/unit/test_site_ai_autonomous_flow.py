from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.site_ai import agent_generation
from webarchiver.site_ai.agent_draft_validation import DraftValidationError
from webarchiver.site_ai.agent_generation import _autonomous_folder_request
from webarchiver.site_ai.agent_lease import (
    ControlEnvelope,
    FinishArtifacts,
    FolderRequest,
    LeaseState,
)
from webarchiver.site_ai.agent_run import AgentRun
from webarchiver.site_ai.agent_supervisor import (
    AgentTurnResult,
    AutonomousSessionDeadlineExceeded,
    ResolvedTarget,
    SiteAiAgentSupervisor,
    SupervisorStateError,
    _bounded_validation_payload,
    _validation_retry_prompt,
    drive_autonomous_session,
)


_ARTIFACTS = FinishArtifacts(
    scripts=["0.py"],
    codecs=["0.codec.html"],
    router="router.py",
    active_crawl={
        "worthwhile": False,
        "reason": "no evidence-backed periodic discovery value",
    },
    live_checks=[
        {
            "url": "https://example.com/items/1",
            "page_type": "item",
            "crawler": "0.py",
            "source_capture_ids": [7],
            "record_types": ["item"],
            "required_fields": ["source_url", "title"],
        }
    ],
    knowledge={"no_candidate_reason": "no reusable lesson"},
)


class _BuildAgent:
    def __init__(self, *, maximum_calls: int) -> None:
        self.maximum_calls = maximum_calls
        self.calls: list[dict[str, object]] = []

    def __call__(
        self,
        *,
        phase,
        sandbox,
        cwd,
        resume_session,
        prompt,
        output_schema,
        add_dirs=None,
        mcp_env=None,
        timeout=None,
        deadline_monotonic=None,
        allow_incomplete_resume=False,
    ) -> AgentTurnResult:
        self.calls.append(
            {
                "phase": phase,
                "sandbox": sandbox,
                "cwd": str(cwd),
                "resume": resume_session,
                "prompt": prompt,
                "output_schema": output_schema,
                "add_dirs": add_dirs,
                "mcp_env": dict(mcp_env or {}),
                "timeout": timeout,
                "deadline_monotonic": deadline_monotonic,
                "allow_incomplete_resume": allow_incomplete_resume,
            }
        )
        assert len(self.calls) <= self.maximum_calls
        Path(cwd, "0.py").write_text("# crawler\n", encoding="utf-8")
        Path(cwd, "0.codec.html").write_text("codec\n", encoding="utf-8")
        Path(cwd, "router.py").write_text(
            "def route_url(url):\n    return '0.py'\n",
            encoding="utf-8",
        )
        return AgentTurnResult(
            envelope=ControlEnvelope(
                action="finish",
                reason="validated package",
                artifacts=_ARTIFACTS,
            ),
            session_id="build-session",
            metrics={
                "model_invoked": True,
                "tool_call_count": 1,
                "tool_name_counts": {"validate_draft": 1},
                "usage": {"input_tokens": 10, "output_tokens": 2},
            },
        )


def _supervisor(
    tmp_path: Path,
    agent,
    *,
    requests: list[FolderRequest] | None = None,
) -> SiteAiAgentSupervisor:
    repo = tmp_path / "repo"
    repo.mkdir()
    requested = requests if requests is not None else []

    def validate_target(request: FolderRequest) -> ResolvedTarget:
        requested.append(request)
        return ResolvedTarget(
            folder_key="new",
            source_dir=None,
            target_script_id=None,
        )

    return SiteAiAgentSupervisor(
        run=AgentRun(tmp_path / "runs", "autonomous-run"),
        repo_root=repo,
        apex_domain_id=7,
        apex_hostname="example.com",
        agent_turn=agent,
        validate_target=validate_target,
    )


def _target() -> FolderRequest:
    return FolderRequest(choice="new", new_folder_name="example-com")


def test_autonomous_session_uses_one_build_turn_and_persists_finish_outputs(
    tmp_path: Path,
) -> None:
    agent = _BuildAgent(maximum_calls=1)
    requests: list[FolderRequest] = []
    supervisor = _supervisor(tmp_path, agent, requests=requests)

    outcome = drive_autonomous_session(
        supervisor,
        prompt="AUTONOMOUS BUILD",
        target=_target(),
        context={"entry_urls": ["https://example.com/items"]},
        validate_finish=lambda _lease, _envelope: {"status": "ok"},
    )

    assert outcome.decision == "finished"
    assert outcome.lease.state is LeaseState.FINISHED
    assert outcome.validation_report == {"status": "ok"}
    assert requests == [_target()]
    assert len(agent.calls) == 1
    call = agent.calls[0]
    assert call["phase"] == "build"
    assert call["sandbox"] == "read-only"
    assert call["resume"] is None
    assert call["allow_incomplete_resume"] is True
    assert call["mcp_env"]["WEBARCHIVER_SITE_AI_MCP_PACKAGE_PATH"] == call["cwd"]
    assert "AUTONOMOUS WORKSPACE" in str(call["prompt"])
    assert "isolated, non-draft root" in str(call["prompt"])
    assert "read-only clean-room production-source snapshot" in str(call["prompt"])
    assert "tools.mcp__webarchiver__<name>" in str(call["prompt"])
    assert "validate_draft, execute_live_check" in str(call["prompt"])
    assert "without scanning ALL_TOOLS or the runtime registry" in str(call["prompt"])
    assert set(call["output_schema"]["properties"]) == {
        "action",
        "reason",
        "payload_json",
    }
    assert call["output_schema"]["properties"]["action"]["enum"] == [
        "finish",
        "refuse",
    ]
    assert [turn["phase"] for turn in supervisor.turn_metrics] == ["build"]
    assert json.loads(supervisor.run.read_output("validation.json") or "{}")["status"] == "ok"
    assert json.loads(supervisor.run.read_output("decision.json") or "{}")["action"] == "finish"
    assert json.loads(supervisor.run.read_output("final.json") or "{}")["decision"] == "finished"


def test_explicit_refusal_skips_finish_validation_discards_draft_and_keeps_audit(
    tmp_path: Path,
) -> None:
    calls: list[dict[str, object]] = []

    def refusing_agent(**kwargs) -> AgentTurnResult:
        calls.append(kwargs)
        draft = Path(kwargs["mcp_env"]["WEBARCHIVER_SITE_AI_MCP_PACKAGE_PATH"])
        (draft / "partial.py").write_text("# incomplete\n", encoding="utf-8")
        return AgentTurnResult(
            envelope=ControlEnvelope(
                action="refuse",
                reason="stored and live evidence expose no stable deterministic schema",
            ),
            session_id="refusal-session",
            metrics={"model_invoked": True, "tool_call_count": 2},
        )

    supervisor = _supervisor(tmp_path, refusing_agent)

    outcome = drive_autonomous_session(
        supervisor,
        prompt="AUTONOMOUS BUILD",
        target=_target(),
        validate_finish=lambda *_args: pytest.fail(
            "refusal must not enter finish validation"
        ),
    )

    assert len(calls) == 1
    assert outcome.decision == "refused"
    assert outcome.lease.state is LeaseState.REFUSED
    assert not Path(outcome.lease.draft_root).exists()
    decision = json.loads(supervisor.run.read_output("decision.json") or "{}")
    assert decision == {
        "phase": "build",
        "action": "refuse",
        "reason": "stored and live evidence expose no stable deterministic schema",
    }
    assert supervisor.run.read_output("validation.json") is None
    final = json.loads(supervisor.run.read_output("final.json") or "{}")
    assert final["decision"] == "refused"
    assert final["lease"]["state"] == "refused"
    assert supervisor.run.latest_lease_event()["event"] == "refuse"


def test_validation_failure_resumes_the_same_build_session_with_bounded_evidence(
    tmp_path: Path,
) -> None:
    agent = _BuildAgent(maximum_calls=2)
    supervisor = _supervisor(tmp_path, agent)
    validations = 0

    def validate_finish(_lease, _envelope):
        nonlocal validations
        validations += 1
        if validations == 1:
            raise DraftValidationError(
                ["0.codec.html: unresolved semantic field"],
                {
                    "status": "failed",
                    "repair_targets": [
                        {"codec_path": "0.codec.html", "field": "title"}
                    ],
                    "repair_targets_total": 1,
                    "repair_targets_omitted": 0,
                },
            )
        return {"status": "ok"}

    outcome = drive_autonomous_session(
        supervisor,
        prompt="AUTONOMOUS BUILD",
        target=_target(),
        validate_finish=validate_finish,
        max_validation_revisions=2,
    )

    assert outcome.validation_revisions == 1
    assert validations == 2
    assert [call["phase"] for call in agent.calls] == ["build", "build"]
    assert agent.calls[0]["resume"] is None
    assert agent.calls[1]["resume"] == "build-session"
    retry_prompt = str(agent.calls[1]["prompt"])
    assert "AUTONOMOUS CONTINUATION" in retry_prompt
    assert "AUTONOMOUS WORKSPACE" not in retry_prompt
    assert "Continue this same autonomous build" in retry_prompt
    assert "validate_draft" in retry_prompt
    assert '"repair_targets"' in retry_prompt
    assert supervisor.validation_revision_count == 1
    assert supervisor.run.supervisor_event_count("validation_revision") == 1
    failure = json.loads(
        supervisor.run.read_output("validation-failure-01.json") or "{}"
    )
    assert failure["repair_targets"] == [
        {"codec_path": "0.codec.html", "field": "title"}
    ]


def test_repair_targets_are_only_bounded_validation_evidence() -> None:
    targets = [{"index": index} for index in range(140)]
    exc = DraftValidationError(
        [f"issue-{index}" for index in range(40)],
        {
            "repair_targets": targets,
            "repair_target_page": {"offset": 0, "limit": 128},
            "repair_targets_total": 140,
            "repair_targets_omitted": 12,
        },
    )

    payload = _bounded_validation_payload(exc)

    assert len(payload["issues"]) == 32
    assert payload["repair_targets"] == targets[:128]
    assert payload["repair_targets_total"] == 140
    assert payload["repair_targets_omitted"] == 12
    assert payload["repair_target_page"] == {"offset": 0, "limit": 128}


def test_plan_gate_retry_evidence_is_bounded_and_does_not_leak_locations() -> None:
    exc = DraftValidationError(
        [
            "172.27.176.1:10808",
            "old-run-secret-without-path-markers",
        ],
        {
            "draft_plan_gate": {
                "profile": "host-private-profile",
                "status": "failed",
                "passed": False,
                "proxy": "http://127.0.0.1:10808",
                "draft_root": "/private/draft",
                "issues": [
                    "sandbox_failed",
                    "172.27.176.1:10808",
                    "old-run-secret-without-path-markers",
                ],
                "plans": [
                    {
                        "entry": "plans.py:incremental",
                        "status": "no_effective_progress",
                        "passed": False,
                        "fetches": 3,
                        "capture_count": 0,
                        "record_count": 0,
                        "custom_write_rows": 0,
                        "custom_mutation_rows": 1,
                        "url_count": 85,
                        "slice_count": 2,
                        "periodic_restart_required": True,
                        "periodic_restart_checked": True,
                        "periodic_restart_passed": False,
                        "periodic_restart_fetches": 1,
                        "media_reference_count": 2,
                        "media_valid_count": 1,
                        "media_invalid_count": 1,
                        "budget_exhausted": False,
                        "execution_error_kind": "mapping_key_missing",
                        "failure_phase": "periodic_restart",
                        "issues": ["no_effective_progress"],
                        "url": "https://secret.example/items",
                        "error": "RuntimeError: /private/draft/plans.py",
                    },
                    {
                        "entry": "../escape.py:run",
                        "status": "unexpected-private-status",
                        "issues": [
                            "https://secret.example/leak",
                            "172.27.176.1:10808",
                            "old-run-secret-without-path-markers",
                        ],
                    },
                ],
            }
        },
    )

    payload = _bounded_validation_payload(exc)

    assert payload["issues"] == [
        "active_plan_check:sandbox_failed",
        "active_plan_check:plan_check_failed",
        "active_plan_check:plan_check_failed",
        "active_plan_check:plans.py:incremental:no_effective_progress",
        "active_plan_check:[invalid-entry]:plan_check_failed",
        "active_plan_check:[invalid-entry]:plan_check_failed",
        "active_plan_check:[invalid-entry]:plan_check_failed",
    ]
    assert payload["draft_plan_gate"] == {
        "profile": "webarchiver-draft-plan-gate-v1",
        "status": "failed",
        "passed": False,
        "issues": [
            "sandbox_failed",
            "plan_check_failed",
            "plan_check_failed",
        ],
        "plans": [
            {
                "entry": "plans.py:incremental",
                "status": "no_effective_progress",
                "passed": False,
                "fetches": 3,
                "capture_count": 0,
                "record_count": 0,
                "custom_write_rows": 0,
                "custom_mutation_rows": 1,
                "url_count": 85,
                "slice_count": 2,
                "periodic_restart_fetches": 1,
                "media_reference_count": 2,
                "media_valid_count": 1,
                "media_invalid_count": 1,
                "periodic_restart_required": True,
                "periodic_restart_checked": True,
                "periodic_restart_passed": False,
                "budget_exhausted": False,
                "execution_error_kind": "mapping_key_missing",
                "failure_phase": "periodic_restart",
                "issues": ["no_effective_progress"],
            },
            {
                "entry": "[invalid-entry]",
                "status": "failed",
                "passed": False,
                "budget_exhausted": False,
                "issues": [
                    "plan_check_failed",
                    "plan_check_failed",
                    "plan_check_failed",
                ],
            },
        ],
    }
    encoded = json.dumps(payload, ensure_ascii=False)
    assert "127.0.0.1" not in encoded
    assert "172.27.176.1" not in encoded
    assert "10808" not in encoded
    assert "old-run-secret" not in encoded
    assert "secret.example" not in encoded
    assert "/private/draft" not in encoded
    retry_prompt = _validation_retry_prompt(exc)
    assert "host will rerun the active-plan check" in retry_prompt
    assert "runtime-enriched primary content" in retry_prompt
    assert "172.27.176.1" not in retry_prompt
    assert "10808" not in retry_prompt
    assert "old-run-secret" not in retry_prompt


def test_validation_limit_revokes_lease_without_partial_finish(tmp_path: Path) -> None:
    agent = _BuildAgent(maximum_calls=1)
    supervisor = _supervisor(tmp_path, agent)

    def reject(_lease, _envelope):
        raise DraftValidationError(["invalid package"], {"status": "failed"})

    with pytest.raises(SupervisorStateError, match="after 1 attempt"):
        drive_autonomous_session(
            supervisor,
            prompt="build",
            target=_target(),
            validate_finish=reject,
            max_validation_revisions=0,
        )

    assert supervisor.lease is not None
    assert supervisor.lease.state is LeaseState.REVOKED
    assert Path(supervisor.lease.draft_root).is_dir()
    assert supervisor.run.active_folder_locks() == frozenset()
    assert supervisor.run.read_output("final.json") is None


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _DeadlineBuildAgent(_BuildAgent):
    def __init__(self, *, maximum_calls: int, clock: _FakeClock) -> None:
        super().__init__(maximum_calls=maximum_calls)
        self.clock = clock

    def __call__(self, **kwargs) -> AgentTurnResult:
        self.clock.advance(2.0 if not self.calls else 1.0)
        return super().__call__(**kwargs)


def test_autonomous_session_shares_remaining_wall_budget_across_revision(
    tmp_path: Path,
) -> None:
    clock = _FakeClock()
    agent = _DeadlineBuildAgent(maximum_calls=2, clock=clock)
    supervisor = _supervisor(tmp_path, agent)
    validations = 0

    def validate_finish(_lease, _envelope):
        nonlocal validations
        validations += 1
        if validations == 1:
            clock.advance(3.0)
            raise DraftValidationError(["repair me"], {"issues": ["repair me"]})
        return {"status": "ok"}

    outcome = drive_autonomous_session(
        supervisor,
        prompt="AUTONOMOUS BUILD",
        target=_target(),
        validate_finish=validate_finish,
        session_timeout_seconds=10.0,
        _clock=clock,
    )

    assert outcome.decision == "finished"
    assert [call["timeout"] for call in agent.calls] == [10.0, 5.0]
    assert [call["deadline_monotonic"] for call in agent.calls] == [10.0, 10.0]
    assert agent.calls[1]["resume"] == "build-session"
    assert supervisor.autonomous_session_budget == {
        "profile": "webarchiver-autonomous-session-budget-v2",
        "configured": True,
        "timeout_seconds": 10.0,
        "elapsed_seconds": 6.0,
        "remaining_seconds": 4.0,
        "deadline_exceeded": False,
        "stop_reason": "finished",
        "stage": "finish",
        "validation_revisions": 1,
        "turn_timeout_uses_remaining_budget": True,
        "finish_validation_has_independent_budget": True,
    }


def test_finish_within_deadline_gets_complete_host_validation_budget(
    tmp_path: Path,
) -> None:
    clock = _FakeClock()
    agent = _DeadlineBuildAgent(maximum_calls=1, clock=clock)
    supervisor = _supervisor(tmp_path, agent)

    def validate_finish(_lease, _envelope):
        clock.advance(4.0)
        return {"status": "ok"}

    drive_autonomous_session(
        supervisor,
        prompt="AUTONOMOUS BUILD",
        target=_target(),
        validate_finish=validate_finish,
        session_timeout_seconds=5.0,
        _clock=clock,
    )

    budget = supervisor.autonomous_session_budget
    assert budget["deadline_exceeded"] is False
    assert budget["elapsed_seconds"] == 6.0
    assert budget["remaining_seconds"] == 0.0
    assert budget["finish_validation_has_independent_budget"] is True
    assert supervisor.run.supervisor_event_count("autonomous_session_deadline_exceeded") == 0
    aggregated = agent_generation._agent_metrics(
        "codex", supervisor, supervisor.validation_revision_count
    )
    assert aggregated["autonomous_session_budget"] == budget


def test_deadline_exceeded_is_typed_audited_and_does_not_finish(tmp_path: Path) -> None:
    clock = _FakeClock()

    class SlowAgent(_BuildAgent):
        def __call__(self, **kwargs) -> AgentTurnResult:
            result = super().__call__(**kwargs)
            clock.advance(6.0)
            return result

    agent = SlowAgent(maximum_calls=1)
    supervisor = _supervisor(tmp_path, agent)

    with pytest.raises(AutonomousSessionDeadlineExceeded) as raised:
        drive_autonomous_session(
            supervisor,
            prompt="build",
            target=_target(),
            session_timeout_seconds=5.0,
            _clock=clock,
        )

    assert raised.value.metrics["deadline_exceeded"] is True
    assert raised.value.metrics["stage"] == "finish_validation"
    assert supervisor.run.supervisor_event_count("autonomous_session_deadline_exceeded") == 1
    assert supervisor.lease is not None
    assert supervisor.lease.state is LeaseState.ACTIVE


def test_deadline_does_not_replace_a_model_visible_leakage_failure(
    tmp_path: Path,
) -> None:
    clock = _FakeClock()

    class LeakageError(RuntimeError):
        def __init__(self) -> None:
            self.metrics = {
                "model_invoked": True,
                "timed_out": True,
                "model_visible_leakage_audit": {"passed": False},
            }
            super().__init__("model-visible leakage gate failed")

    def agent(**_kwargs):
        clock.advance(6.0)
        raise LeakageError()

    supervisor = _supervisor(tmp_path, agent)
    with pytest.raises(LeakageError):
        drive_autonomous_session(
            supervisor,
            prompt="build",
            target=_target(),
            session_timeout_seconds=5.0,
            _clock=clock,
        )

    assert supervisor.turn_metrics[-1]["action"] == "model_visible_leakage"
    assert supervisor.turn_metrics[-1]["timed_out"] is True
    assert supervisor.autonomous_session_budget["deadline_exceeded"] is True
    assert supervisor.run.supervisor_event_count(
        "autonomous_session_deadline_exceeded"
    ) == 1


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), True])
def test_autonomous_session_rejects_invalid_timeout_before_grant(
    tmp_path: Path,
    timeout,
) -> None:
    supervisor = _supervisor(tmp_path, _BuildAgent(maximum_calls=0))
    with pytest.raises(ValueError, match="finite number greater than zero"):
        drive_autonomous_session(
            supervisor,
            prompt="build",
            target=_target(),
            session_timeout_seconds=timeout,
        )
    assert supervisor.lease is None


def test_autonomous_build_resume_requires_persisted_session(tmp_path: Path) -> None:
    agent = _BuildAgent(maximum_calls=0)
    supervisor = _supervisor(tmp_path, agent)
    supervisor.grant(_target())

    with pytest.raises(SupervisorStateError, match="persisted agent session"):
        supervisor.build(prompt="continue", resume=True)
    assert agent.calls == []


def test_autonomous_folder_request_uses_new_for_first_generation() -> None:
    assert _autonomous_folder_request(
        apex=SimpleNamespace(id=7, apex_hostname="Example.COM", route_script_id=0),
    ) == FolderRequest(choice="new", new_folder_name="example-com")


def test_autonomous_folder_request_uses_frozen_package_for_rewrite() -> None:
    assert _autonomous_folder_request(
        apex=SimpleNamespace(id=7, apex_hostname="example.com", route_script_id=0),
        context={"rewrite_context": {"previous_package_id": 42}},
    ) == FolderRequest(choice="package", package_id=42)


def test_production_generation_signature_has_no_legacy_staged_workflow() -> None:
    signature = inspect.signature(agent_generation.run_agent_generation)
    assert "_legacy_staged_workflow" not in signature.parameters
    assert all(parameter.kind is not inspect.Parameter.VAR_KEYWORD for parameter in signature.parameters.values())


def test_dev_live_smoke_uses_one_build_surface() -> None:
    source_path = Path(__file__).resolve().parents[2] / "scripts" / "dev_live_smoke.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
    scripted_turn = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "scripted_agent_turn"
    )
    envelope_phases = [
        str(keyword.value.value)
        for node in ast.walk(scripted_turn)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "ControlEnvelope"
        for keyword in node.keywords
        if keyword.arg == "phase" and isinstance(keyword.value, ast.Constant)
    ]
    generation = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "scripted_generation"
    )
    generation_call = next(
        node
        for node in ast.walk(generation)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "run_agent_generation"
    )
    generation_keywords = {
        keyword.arg for keyword in generation_call.keywords if keyword.arg is not None
    }

    assert envelope_phases == ["build"]
    assert "build_prompt" not in generation_keywords
    assert "select_prompt" not in generation_keywords
    assert "write_prompt" not in generation_keywords
