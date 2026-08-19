from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from sqlalchemy.engine import make_url

from aichiver.db.models import ApexDomain, FullDomain, GetUrl, ProxyEndpoint
from aichiver.site_ai.authoring.generation import provider as generation_provider
from aichiver.site_ai.authoring.generation import (
    workflow_conversation as generation_conversation,
)
from aichiver.site_ai.authoring.generation.errors import (
    AgentWorkflowAdapterError,
)
from aichiver.site_ai.authoring.inputs import AuthoringTopicContext
from aichiver.site_ai.authoring.mcp.runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from aichiver.site_ai.authoring.review import snapshots as review_snapshots
from aichiver.site_ai.authoring.tools import broker as authoring_broker
from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.package.tree import PackageTree
from aichiver.site_ai.workflow.runner import GenerationDisposition, GenerationRequest
from aichiver.site_ai.workflow.state import OP_REUSE, STATE_VALIDATING
from aichiver.url_identity import path_digest


def test_adapter_conversation_binds_job_workspace_and_distinct_invocations(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "conversation-candidate"
    workspace.mkdir()
    for entry in harness.package_tree("candidate").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    observed: list[dict[str, object]] = []

    def generate(**kwargs: object) -> dict[str, object]:
        observed.append(dict(kwargs))
        report = harness.bind_visibility_attestation(
            kwargs["validate_candidate"](workspace),  # type: ignore[operator]
            workspace,
        )
        return {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
            "validation": report,
            "agent": {"turn_count": 1},
        }

    generator = harness.adapter(generation=generate)
    initial_job = harness.job(
        apex_id=10,
        target_package_id=7,
        operation=OP_REUSE,
    )
    with (
        generator.generation_conversation(initial_job),
        package_asset_lock(harness.layout, 7) as asset_lease,
    ):
        first_handoff = asset_lease.authoring_handoff()
        assert (
            generator.generate(
                GenerationRequest(
                    job=initial_job,
                    workspace=workspace,
                    validation_feedback=None,
                    authoring_handoff=first_handoff,
                )
            )
            is GenerationDisposition.READY
        )
        digest = PackageTree.capture(workspace).digest
        revision_job = replace(
            initial_job,
            state=STATE_VALIDATING,
            candidate_digest=digest,
        )
        second_handoff = asset_lease.authoring_handoff()
        assert (
            generator.generate(
                GenerationRequest(
                    job=revision_job,
                    workspace=workspace,
                    validation_feedback=harness.validation_feedback,
                    authoring_handoff=second_handoff,
                )
            )
            is GenerationDisposition.READY
        )

    assert len(observed) == 2
    assert observed[0]["run_id"] == observed[1]["run_id"]
    assert observed[0]["conversation"] is observed[1]["conversation"]
    assert observed[0]["authoring_handoff"] is first_handoff
    assert observed[1]["authoring_handoff"] is second_handoff
    assert len(generator.generation_metrics_history) == 2
    first_metric, second_metric = generator.generation_metrics_history
    assert first_metric["conversation_id"] == second_metric["conversation_id"]
    assert (
        first_metric["generation_invocation_id"]
        != second_metric["generation_invocation_id"]
    )
    assert [
        first_metric["generation_invocations"],
        second_metric["generation_invocations"],
    ] == [1, 1]
    assert [first_metric["codex_turns"], second_metric["codex_turns"]] == [1, 1]


@pytest.mark.parametrize("apex_id", (-1, 0))
def test_candidate_baseline_lookup_does_not_treat_apex_id_as_absent(
    harness: SimpleNamespace,
    apex_id: int,
) -> None:
    generator = harness.adapter()
    baseline = review_snapshots.capture_candidate_knowledge_baseline(
        apex_domain_id=apex_id,
        candidate_scope_id="job-test",
    )
    generator._candidate_knowledge_review_baselines[(apex_id, "job-test")] = baseline

    assert (
        generator.candidate_knowledge_review_baseline(
            apex_domain_id=apex_id,
            candidate_scope_id="job-test",
        )
        is baseline
    )


def test_generation_conversation_resets_context_after_cleanup_failure(
    harness: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    generator = harness.adapter()
    job = harness.job(apex_id=10, target_package_id=7, operation=OP_REUSE)
    real_close = generation_conversation.WorkflowGenerationConversation.close
    close_attempts: list[object] = []

    def fail_first_close(
        scope: generation_conversation.WorkflowGenerationConversation,
    ) -> None:
        close_attempts.append(scope)
        if len(close_attempts) == 1:
            raise AgentWorkflowAdapterError(
                "generation conversation cleanup failed"
            )
        real_close(scope)

    monkeypatch.setattr(
        generation_conversation.WorkflowGenerationConversation,
        "close",
        fail_first_close,
    )

    with pytest.raises(
        AgentWorkflowAdapterError,
        match="generation conversation cleanup failed",
    ) as caught:
        with generator.generation_conversation(job):
            pass

    with generator.generation_conversation(job):
        pass

    assert str(caught.value) == "generation conversation cleanup failed"
    assert len(close_attempts) == 2
    assert close_attempts[0] is not close_attempts[1]


def test_generation_conversation_preserves_primary_and_cleanup_errors_and_resets_context(
    harness: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    generator = harness.adapter()
    job = harness.job(apex_id=10, target_package_id=7, operation=OP_REUSE)
    primary = ValueError("primary sentinel")
    real_close = generation_conversation.WorkflowGenerationConversation.close

    def fail_close(
        _scope: generation_conversation.WorkflowGenerationConversation,
    ) -> None:
        raise AgentWorkflowAdapterError("generation conversation cleanup failed")

    monkeypatch.setattr(
        generation_conversation.WorkflowGenerationConversation,
        "close",
        fail_close,
    )

    with pytest.raises(ExceptionGroup) as caught:
        with generator.generation_conversation(job):
            raise primary

    assert caught.value.message == "generation conversation body and cleanup failed"
    assert caught.value.exceptions[0] is primary
    assert isinstance(
        caught.value.exceptions[1],
        AgentWorkflowAdapterError,
    )
    monkeypatch.setattr(
        generation_conversation.WorkflowGenerationConversation,
        "close",
        real_close,
    )
    with generator.generation_conversation(job):
        pass


def test_generation_keeps_database_and_proxy_values_in_host_audit_only(
    harness: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "AICHIVER_SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS",
        "37",
    )
    monkeypatch.setenv(
        "AICHIVER_SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS",
        "123456",
    )
    timeout_resolutions: list[str] = []

    def resolve_wall_time_limit() -> float:
        timeout_resolutions.append("resolved")
        return 2399.5

    monkeypatch.setattr(
        generation_provider,
        "autonomous_session_timeout_seconds",
        resolve_wall_time_limit,
    )
    broker_wall_limits: list[object] = []
    broker_entry_urls: list[object] = []
    real_broker = authoring_broker.AuthoringToolBroker

    def recording_broker(**kwargs: object) -> object:
        broker_wall_limits.append(kwargs.get("wall_time_limit_seconds"))
        broker_entry_urls.append(kwargs.get("entry_urls"))
        return real_broker(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(authoring_broker, "AuthoringToolBroker", recording_broker)
    database_url = "postgresql+psycopg://audit_user:db-secret@database.invalid/archive"
    proxy_url = "http://proxy_user:proxy-secret@proxy.invalid:8080"
    harness.engine.url = make_url(database_url)
    with harness.maker() as db:
        apex = db.get(ApexDomain, 10)
        assert apex is not None
        apex.notes_json = {"site_ai_subject_term": "must not be used"}
        db.add_all(
            (
                FullDomain(
                    id=20,
                    apex_domain_id=10,
                    subdomain=None,
                ),
                ProxyEndpoint(
                    id=22,
                    proxy_url=proxy_url,
                ),
            )
        )
        db.flush()
        db.add(
            GetUrl(
                id=21,
                full_domain_id=20,
                is_https=True,
                path="/entry",
                path_digest=path_digest("/entry"),
            )
        )
        db.commit()

    workspace = harness.tmp_path / "candidate"
    workspace.mkdir()
    for entry in harness.package_tree("candidate").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    captured: dict[str, object] = {}

    def generate(**kwargs: object) -> dict[str, object]:
        captured.update(kwargs)
        report = harness.bind_visibility_attestation(
            kwargs["validate_candidate"](workspace),  # type: ignore[operator]
            workspace,
        )
        assert report["status"] == "ok"
        return {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
            "validation": report,
        }

    generator = harness.adapter(
        generation=generate,
        authoring_topic_context=AuthoringTopicContext(
            subject_term="structured subject",
        ),
    )
    validation_summary = {
        "status": "failed",
        "error_kinds": ["InvocationFailed"],
        "message": "candidate execution failed",
        "diagnostics": [
            {
                "kind": "InvocationFailed",
                "message": "candidate execution failed",
                "stage": "trial",
            }
        ],
    }
    with package_asset_lock(harness.layout, 7) as asset_lease:
        authoring_handoff = asset_lease.authoring_handoff()
        disposition = generator.generate(
            GenerationRequest(
                job=harness.job(
                    apex_id=10,
                    target_package_id=7,
                    operation=OP_REUSE,
                    instruction="Prefer the stable parser.",
                ),
                workspace=workspace,
                validation_feedback=json.dumps(
                    validation_summary,
                    separators=(",", ":"),
                ),
                authoring_handoff=authoring_handoff,
            )
        )

    assert disposition is GenerationDisposition.READY
    assert generator.last_audited_candidate is not None
    assert generator.last_audited_digest == PackageTree.capture(workspace).digest
    assert generator.last_candidate_visibility_attestation is not None
    assert (
        generator.last_candidate_visibility_attestation["candidate_digest"]
        == generator.last_audited_digest
    )
    assert str(captured["run_id"]).startswith("job-91-epoch-4-authoring-")
    assert captured["context"] == {
        "subject_term": "structured subject",
        "validation_summary": validation_summary,
    }
    assert "review_instruction" not in captured["context"]
    capability = captured["authoring_mcp_env"]
    assert isinstance(capability, dict)
    assert set(capability) == {BROKER_SOCKET_ENV, BROKER_TOKEN_ENV}
    assert len(capability[BROKER_TOKEN_ENV]) == 64
    assert "DATABASE" not in json.dumps(capability).upper()
    assert captured["authoring_tool_call_limit"] == 37
    assert captured["authoring_uncached_token_limit"] == 123456
    assert timeout_resolutions == ["resolved"]
    assert broker_wall_limits == [2399.5]
    assert broker_entry_urls == [()]
    assert captured["authoring_wall_time_limit_seconds"] == 2399.5
    assert captured["authoring_handoff"] is authoring_handoff
    assert captured["forbidden_boundary_values"] == {
        "AICHIVER_DATABASE_URL": database_url,
        "AICHIVER_PROXY_URL_0": proxy_url,
    }
    model_input = json.dumps(
        {
            "apex": vars(captured["apex"]),
            "context": captured["context"],
            "build_prompt": captured["build_prompt"],
        },
        sort_keys=True,
    )
    for secret in (database_url, "db-secret", proxy_url, "proxy-secret"):
        assert secret not in model_input


@pytest.mark.parametrize("value", ("", "not-json", "{}"))
def test_generation_rejects_invalid_validation_feedback_before_broker_or_model(
    harness: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    workspace = harness.tmp_path / "invalid-feedback-candidate"
    workspace.mkdir()
    broker_starts: list[dict[str, object]] = []
    model_starts: list[dict[str, object]] = []

    def start_broker(**kwargs: object) -> object:
        broker_starts.append(dict(kwargs))
        raise AssertionError("invalid validation feedback must not start the broker")

    def start_model(**kwargs: object) -> dict[str, object]:
        model_starts.append(dict(kwargs))
        raise AssertionError("invalid validation feedback must not start the model")

    monkeypatch.setattr(authoring_broker, "AuthoringToolBroker", start_broker)
    generator = harness.adapter(generation=start_model)

    with package_asset_lock(harness.layout, 7) as asset_lease:
        with pytest.raises(
            AgentWorkflowAdapterError,
            match="validation feedback is invalid",
        ):
            generator.generate(
                GenerationRequest(
                    job=harness.job(
                        apex_id=10,
                        target_package_id=7,
                        operation=OP_REUSE,
                    ),
                    workspace=workspace,
                    validation_feedback=value,
                    authoring_handoff=asset_lease.authoring_handoff(),
                )
            )

    assert broker_starts == []
    assert model_starts == []
