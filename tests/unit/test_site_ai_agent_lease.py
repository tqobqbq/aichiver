from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from webarchiver.runtime_safety import (
    SQLALCHEMY_CEXT_RUNTIME_DISABLED,
    SQLALCHEMY_CEXT_RUNTIME_ENV,
)
from webarchiver.site_ai.agent_lease import (
    ControlEnvelope,
    FinishArtifacts,
    FolderRequest,
    KnowledgeDeclaration,
    Lease,
    LeaseState,
    LeaseTransitionError,
    control_envelope_schema,
    parse_control_envelope_json,
)
from webarchiver.site_ai.agent_run import AgentRun, AgentRunError
from webarchiver.site_ai.agent_supervisor import (
    AgentTurnResult,
    ResolvedTarget,
    SiteAiAgentSupervisor,
    SupervisorStateError,
)


_LIVE_CHECK = {
    "url": "https://example.test/items/1",
    "page_type": "item",
    "crawler": "0.py",
    "source_capture_ids": [1],
    "record_types": ["item"],
    "required_fields": ["source_url", "title"],
    "min_records": 1,
}
_NO_ACTIVE_CRAWL = {
    "worthwhile": False,
    "reason": "periodic active crawling has no evidence-backed value",
}
_ACTIVE_CRAWL = {
    "worthwhile": True,
    "evidence": "stable identifiers and a freshness boundary support periodic discovery",
}
_ARTIFACTS = FinishArtifacts(
    scripts=["0.py"],
    codecs=["0.codec.html"],
    router="router.py",
    active_crawl=_NO_ACTIVE_CRAWL,
    live_checks=[_LIVE_CHECK],
    knowledge={"no_candidate_reason": "no reusable cross-site lesson"},
)


def _lease() -> Lease:
    return Lease(
        lease_id="lease",
        run_id="run",
        apex_domain_id=1,
        apex_hostname="example.test",
        folder_key="new",
        draft_root="/draft",
    )


def _finish() -> ControlEnvelope:
    return ControlEnvelope(
        action="finish",
        reason="validated package",
        artifacts=_ARTIFACTS,
    )


def _supervisor(
    tmp_path: Path,
    agent_turn,
    *,
    run_id: str = "run",
    source_dir: Path | None = None,
    reference_root: Path | None = None,
    model_workspace: Path | None = None,
    max_draft_bytes: int | None = 1024,
    candidate_knowledge_baseline: dict[str, str] | None = None,
) -> SiteAiAgentSupervisor:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    return SiteAiAgentSupervisor(
        run=AgentRun(tmp_path / "runs", run_id),
        repo_root=repo,
        reference_root=reference_root,
        apex_domain_id=7,
        apex_hostname="example.test",
        agent_turn=agent_turn,
        model_workspace=model_workspace,
        validate_target=lambda _request: ResolvedTarget(
            folder_key="target",
            source_dir=source_dir,
            target_script_id=3 if source_dir is not None else None,
        ),
        max_draft_bytes=max_draft_bytes,
        candidate_knowledge_baseline=candidate_knowledge_baseline,
    )


def test_lease_follows_only_allowed_transitions() -> None:
    lease = _lease()
    lease.transition(LeaseState.ACTIVE)
    assert lease.writable is True
    lease.transition(LeaseState.FINISHED)
    lease.transition(LeaseState.APPROVED)
    assert lease.is_terminal is True

    with pytest.raises(LeaseTransitionError):
        lease.transition(LeaseState.DISCARDED)


def test_lease_rejects_skipping_the_active_build() -> None:
    with pytest.raises(LeaseTransitionError):
        _lease().transition(LeaseState.APPROVED)


def test_control_envelope_accepts_only_strict_terminal_actions() -> None:
    envelope = _finish()
    assert envelope.phase == "build"
    assert envelope.action == "finish"

    with pytest.raises(ValidationError):
        ControlEnvelope(action="finish", reason="missing artifacts")
    with pytest.raises(ValidationError):
        ControlEnvelope(
            phase="write",
            action="finish",
            reason="legacy phase",
            artifacts=_ARTIFACTS,
        )
    with pytest.raises(ValidationError):
        ControlEnvelope.model_validate(
            {
                "action": "request_folder",
                "reason": "legacy action",
                "folder": {"choice": "new", "new_folder_name": "x"},
            }
        )
    refusal = ControlEnvelope(action="refuse", reason="  no stable schema  ")
    assert refusal.reason == "no stable schema"
    assert refusal.artifacts is None
    with pytest.raises(ValidationError, match="non-empty reason"):
        ControlEnvelope(action="refuse", reason="  ")
    with pytest.raises(ValidationError, match="must not contain artifacts"):
        ControlEnvelope(
            action="refuse",
            reason="no stable schema",
            artifacts=_ARTIFACTS,
        )


def test_finish_artifacts_validate_lineage_plans_and_live_coverage() -> None:
    artifacts = FinishArtifacts(
        scripts=["1.py"],
        codecs=["1.codec.html"],
        router="router.py",
        supersedes={"1.py": 0},
        plans={
            "plans.py:full": None,
            "plans.py:incremental": {
                "interval_seconds": 3600,
                "max_run_seconds": 30,
                "no_progress_seconds": 10,
            },
        },
        active_crawl=_ACTIVE_CRAWL,
        live_checks=[{**_LIVE_CHECK, "crawler": "1.py"}],
        knowledge={"no_candidate_reason": "site-specific behavior"},
    )
    assert artifacts.supersedes == {"1.py": 0}
    assert artifacts.plans["plans.py:incremental"] == {
        "interval_seconds": 3600,
        "max_run_seconds": 30.0,
        "no_progress_seconds": 10.0,
    }

    with pytest.raises(ValidationError, match="non-negative"):
        FinishArtifacts(
            scripts=["1.py"],
            codecs=["1.codec.html"],
            router="router.py",
            supersedes={"1.py": -1},
            active_crawl=_NO_ACTIVE_CRAWL,
            live_checks=[{**_LIVE_CHECK, "crawler": "1.py"}],
            knowledge={"no_candidate_reason": "site-specific behavior"},
        )
    with pytest.raises(ValidationError, match="positive or null"):
        FinishArtifacts(
            scripts=["1.py"],
            codecs=["1.codec.html"],
            router="router.py",
            plans={"plans.py:full": 0},
            active_crawl=_ACTIVE_CRAWL,
            live_checks=[{**_LIVE_CHECK, "crawler": "1.py"}],
            knowledge={"no_candidate_reason": "site-specific behavior"},
        )
    with pytest.raises(ValidationError, match="unknown crawler"):
        FinishArtifacts(
            scripts=["0.py"],
            codecs=["0.codec.html"],
            router="router.py",
            active_crawl=_NO_ACTIVE_CRAWL,
            live_checks=[{**_LIVE_CHECK, "crawler": "1.py"}],
            knowledge={"no_candidate_reason": "site-specific behavior"},
        )
    with pytest.raises(ValidationError, match="do not cover crawler"):
        FinishArtifacts(
            scripts=["0.py", "1.py"],
            codecs=["0.codec.html", "1.codec.html"],
            router="router.py",
            active_crawl=_NO_ACTIVE_CRAWL,
            live_checks=[_LIVE_CHECK],
            knowledge={"no_candidate_reason": "site-specific behavior"},
        )


def test_finish_artifacts_require_active_crawl_and_align_it_with_plans() -> None:
    common = {
        "scripts": ["0.py"],
        "codecs": ["0.codec.html"],
        "router": "router.py",
        "live_checks": [_LIVE_CHECK],
        "knowledge": {"no_candidate_reason": "site-specific behavior"},
    }

    with pytest.raises(ValidationError, match="active_crawl"):
        FinishArtifacts.model_validate(common)
    with pytest.raises(ValidationError, match="at least one plan"):
        FinishArtifacts.model_validate(
            {**common, "active_crawl": _ACTIVE_CRAWL, "plans": {}}
        )
    with pytest.raises(ValidationError, match="positive interval_seconds"):
        FinishArtifacts.model_validate(
            {
                **common,
                "active_crawl": _ACTIVE_CRAWL,
                "plans": {"plans.py:full": None},
            }
        )
    with pytest.raises(ValidationError, match="plans to be empty"):
        FinishArtifacts.model_validate(
            {
                **common,
                "active_crawl": _NO_ACTIVE_CRAWL,
                "plans": {"plans.py:incremental": 3600},
            }
        )

    combined = FinishArtifacts.model_validate(
        {
            **common,
            "active_crawl": _ACTIVE_CRAWL,
            "plans": {
                "plans.py:full": None,
                "plans.py:incremental": 3600,
            },
        }
    )
    assert combined.active_crawl.worthwhile is True
    assert combined.plans["plans.py:incremental"] == 3600


def _flow_live_checks() -> list[dict[str, object]]:
    return [
        {
            "url": "https://example.test/items",
            "page_type": "item-listing",
            "page_role": "listing",
            "crawler": "0.py",
            "source_capture_ids": [1],
            "record_types": ["item-listing"],
            "required_fields": ["source_url", "detail_urls", "next_url"],
            "discovery_links": [
                {
                    "field": "detail_urls",
                    "target_crawler": "1.py",
                    "target_page_type": "item-detail",
                    "min_urls": 1,
                }
            ],
            "pagination": {
                "next_url_field": "next_url",
                "target_crawler": "0.py",
            },
        },
        {
            "url": "https://example.test/items/1",
            "page_type": "item-detail",
            "page_role": "detail",
            "crawler": "1.py",
            "source_capture_ids": [2],
            "record_types": ["item"],
            "required_fields": ["source_url", "body"],
            "primary_content_fields": ["body"],
        },
    ]


def test_finish_artifacts_accepts_declared_listing_to_detail_flow() -> None:
    artifacts = FinishArtifacts(
        scripts=["0.py", "1.py"],
        codecs=["0.codec.html", "1.codec.html"],
        router="router.py",
        active_crawl=_NO_ACTIVE_CRAWL,
        live_checks=_flow_live_checks(),
        knowledge={"no_candidate_reason": "site-specific behavior"},
    )

    listing, detail = artifacts.live_checks
    assert listing.discovery_links is not None
    assert listing.discovery_links[0].target_crawler == detail.crawler
    assert listing.discovery_links[0].target_page_type == detail.page_type


def test_finish_artifacts_rejects_unknown_discovery_and_next_crawlers() -> None:
    checks = _flow_live_checks()
    checks[0]["discovery_links"] = [
        {
            "field": "detail_urls",
            "target_crawler": "1.py",
            "target_page_type": "unknown-detail",
        }
    ]
    with pytest.raises(ValidationError, match="must match a declared detail"):
        FinishArtifacts(
            scripts=["0.py", "1.py"],
            codecs=["0.codec.html", "1.codec.html"],
            router="router.py",
            active_crawl=_NO_ACTIVE_CRAWL,
            live_checks=checks,
            knowledge={"no_candidate_reason": "site-specific behavior"},
        )

    checks = _flow_live_checks()
    checks[0]["pagination"] = {
        "next_url_field": "next_url",
        "target_crawler": "missing.py",
    }
    with pytest.raises(ValidationError, match="next_url pagination references unknown"):
        FinishArtifacts(
            scripts=["0.py", "1.py"],
            codecs=["0.codec.html", "1.codec.html"],
            router="router.py",
            active_crawl=_NO_ACTIVE_CRAWL,
            live_checks=checks,
            knowledge={"no_candidate_reason": "site-specific behavior"},
        )


def test_finish_artifacts_requires_every_detail_check_to_be_discovered() -> None:
    checks = _flow_live_checks()
    checks.append(
        {
            "url": "https://example.test/articles/1",
            "page_type": "article-detail",
            "page_role": "detail",
            "crawler": "2.py",
            "source_capture_ids": [3],
            "record_types": ["article"],
            "required_fields": ["source_url", "body"],
            "primary_content_fields": ["body"],
        }
    )
    with pytest.raises(ValidationError, match="not reachable"):
        FinishArtifacts(
            scripts=["0.py", "1.py", "2.py"],
            codecs=["0.codec.html", "1.codec.html", "2.codec.html"],
            router="router.py",
            active_crawl=_NO_ACTIVE_CRAWL,
            live_checks=checks,
            knowledge={"no_candidate_reason": "site-specific behavior"},
        )


def test_knowledge_declaration_requires_exactly_one_form() -> None:
    assert KnowledgeDeclaration(updated_topics=["candidate/general.md"]).updated_topics == [
        "candidate/general.md"
    ]
    assert KnowledgeDeclaration(no_candidate_reason="nothing reusable").no_candidate_reason
    for payload in ({}, {"updated_topics": ["x"], "no_candidate_reason": "also"}):
        with pytest.raises(ValidationError, match="exclusively"):
            KnowledgeDeclaration.model_validate(payload)
    with pytest.raises(ValidationError, match="unique"):
        KnowledgeDeclaration(updated_topics=["x", "x"])


@pytest.mark.parametrize(
    "payload",
    [
        {"choice": "existing"},
        {"choice": "new"},
        {"choice": "package", "package_id": 0},
        {"choice": "apex", "apex_domain_id": 0},
    ],
)
def test_folder_request_rejects_incomplete_target(payload) -> None:
    with pytest.raises(ValidationError):
        FolderRequest.model_validate(payload)


def test_folder_request_accepts_each_host_owned_target_kind() -> None:
    assert FolderRequest(choice="existing", script_id=0).script_id == 0
    assert FolderRequest(choice="new", new_folder_name="example").new_folder_name == "example"
    assert FolderRequest(choice="package", package_id=7).package_id == 7
    assert FolderRequest(choice="apex", apex_domain_id=9).apex_domain_id == 9


def test_control_envelope_schema_is_compact_terminal_wire() -> None:
    schema = control_envelope_schema()
    assert set(schema["properties"]) == {"action", "reason", "payload_json"}
    assert schema["properties"]["action"]["enum"] == ["finish", "refuse"]
    assert schema["required"] == ["action", "reason", "payload_json"]
    assert schema["additionalProperties"] is False
    encoded = json.dumps(schema, separators=(",", ":"))
    assert len(encoded) < 700
    assert "$defs" not in encoded
    assert "anyOf" not in encoded


def test_control_envelope_scalar_wire_round_trips_strict_artifacts() -> None:
    wire = {
        "action": "finish",
        "reason": "validated",
        "payload_json": json.dumps(_ARTIFACTS.model_dump(mode="json")),
    }
    assert parse_control_envelope_json(json.dumps(wire)) == ControlEnvelope(
        action="finish",
        reason="validated",
        artifacts=_ARTIFACTS,
    )

    for payload, message in (
        ({**wire, "phase": "build"}, "must not expose a phase"),
        ({**wire, "payload_json": '{"action":"finish"}'}, "overrides wire"),
        (
            {**wire, "payload_json": json.dumps({"artifacts": _ARTIFACTS.model_dump(mode="json")})},
            "overrides wire",
        ),
    ):
        with pytest.raises((ValueError, ValidationError), match=message):
            parse_control_envelope_json(json.dumps(payload))


def test_control_envelope_refusal_wire_requires_reason_and_empty_payload() -> None:
    wire = {
        "action": "refuse",
        "reason": "representative pages have incompatible schemas",
        "payload_json": "{}",
    }

    assert parse_control_envelope_json(json.dumps(wire)) == ControlEnvelope(
        action="refuse",
        reason="representative pages have incompatible schemas",
    )
    with pytest.raises((ValueError, ValidationError), match="non-empty reason"):
        parse_control_envelope_json(json.dumps({**wire, "reason": "  "}))
    with pytest.raises(ValueError, match="exactly an empty object"):
        parse_control_envelope_json(
            json.dumps({**wire, "payload_json": '{"scripts":[]}'})
        )


def test_agent_run_round_trips_io_sessions_and_events(tmp_path: Path) -> None:
    run = AgentRun(tmp_path / "runs", "io").ensure_dirs()
    run.write_input("prompt.md", "build")
    run.write_output("final.json", json.dumps({"ok": True}))
    run.save_session("codex", "session-9")
    run.append_supervisor_event({"event": "turn"})

    assert json.loads(run.read_output("final.json") or "{}")["ok"] is True
    assert run.load_session("codex") == "session-9"
    assert run.supervisor_turn_count() == 1
    run.discard_session("codex")
    assert run.load_session("codex") is None


def test_create_draft_copies_source_and_discards_it(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.py").write_text("# source\n", encoding="utf-8")
    run = AgentRun(tmp_path / "runs", "copy").ensure_dirs()

    draft = run.create_draft("target", source_dir=source)

    assert (draft / "0.py").read_text(encoding="utf-8") == "# source\n"
    assert run.discard_draft("target") is True
    assert not draft.exists()


def test_folder_lock_is_cross_run_and_owner_checked(tmp_path: Path) -> None:
    first = AgentRun(tmp_path / "runs", "first").ensure_dirs()
    second = AgentRun(tmp_path / "runs", "second").ensure_dirs()
    first.acquire_folder_lock("target", lease_id="owner")

    assert first.active_folder_locks() == frozenset({"target"})
    with pytest.raises(AgentRunError, match="already locked"):
        second.acquire_folder_lock("target", lease_id="contender")
    assert first.release_folder_lock("target", lease_id="wrong") is False
    assert first.release_folder_lock("target", lease_id="owner") is True
    second.acquire_folder_lock("target", lease_id="contender")


def test_draft_size_limit_is_hard(tmp_path: Path) -> None:
    run = AgentRun(tmp_path / "runs", "size").ensure_dirs()
    draft = run.create_draft("target")
    (draft / "large.bin").write_bytes(b"x" * 11)

    with pytest.raises(AgentRunError, match="exceeds size limit"):
        run.assert_draft_within_limit("target", 10)
    run.assert_draft_within_limit("target", 11)


def test_draft_root_and_source_copy_block_symlink_escape(tmp_path: Path) -> None:
    run = AgentRun(tmp_path / "runs", "symlink").ensure_dirs()
    outside = tmp_path / "outside"
    outside.mkdir()
    (run.root / "drafts" / "escaped").symlink_to(outside, target_is_directory=True)
    with pytest.raises(AgentRunError, match="escapes root"):
        run.draft_root("escaped")

    source = tmp_path / "source"
    source.mkdir()
    (source / "link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(AgentRunError, match="symlink"):
        run.create_draft("copied", source_dir=source)


def test_agent_run_rejects_run_root_inside_repository(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    with pytest.raises(AgentRunError, match="must be outside"):
        AgentRun(repo / "runs", "run", repo_root=repo)


def test_supervisor_build_is_single_finish_only_turn(tmp_path: Path) -> None:
    calls: list[dict[str, object]] = []

    def agent_turn(**kwargs) -> AgentTurnResult:
        calls.append(kwargs)
        return AgentTurnResult(
            envelope=_finish(),
            session_id="session-1",
            metrics={"tool_call_count": 2},
        )

    supervisor = _supervisor(tmp_path, agent_turn)
    lease = supervisor.grant(
        FolderRequest(choice="new", new_folder_name="example")
    )
    envelope = supervisor.build(prompt="build the package", context={"entry_urls": ["https://example.test/"]})

    assert envelope.action == "finish"
    assert supervisor.run.load_session("codex") == "session-1"
    assert len(calls) == 1
    call = calls[0]
    assert call["phase"] == "build"
    assert call["sandbox"] == "read-only"
    assert call["resume_session"] is None
    assert call["add_dirs"] is None
    assert call["output_schema"] == control_envelope_schema()
    assert call["mcp_env"]["WEBARCHIVER_SITE_AI_MCP_PACKAGE_PATH"] == lease.draft_root
    assert call["mcp_env"][SQLALCHEMY_CEXT_RUNTIME_ENV] == SQLALCHEMY_CEXT_RUNTIME_DISABLED
    assert "AUTONOMOUS WORKSPACE" in call["prompt"]
    assert "CODE-SUPPLIED TARGET DATA" not in call["prompt"]
    assert "Apex=" not in call["prompt"]
    assert supervisor.turn_metrics[0]["phase"] == "build"

    assert supervisor.finish().state is LeaseState.FINISHED
    assert supervisor.approve().state is LeaseState.APPROVED
    assert "target" not in supervisor.run.active_folder_locks()


def test_supervisor_keeps_cli_workspace_separate_from_mcp_draft(
    tmp_path: Path,
) -> None:
    calls: list[dict[str, object]] = []
    workspace = tmp_path / "anonymous-cli" / "workspace"
    workspace.mkdir(parents=True)

    def agent_turn(**kwargs) -> AgentTurnResult:
        calls.append(kwargs)
        return AgentTurnResult(envelope=_finish(), session_id="session-1")

    supervisor = _supervisor(
        tmp_path,
        agent_turn,
        run_id="separate-workspace",
        model_workspace=workspace,
    )
    lease = supervisor.grant(
        FolderRequest(choice="new", new_folder_name="example")
    )
    supervisor.build(
        prompt="TARGET CONTEXT: one authoritative copy",
        context={"entry_urls": ["https://example.test/"]},
    )

    [call] = calls
    assert Path(call["cwd"]) == workspace.resolve()
    assert call["mcp_env"]["WEBARCHIVER_SITE_AI_MCP_PACKAGE_PATH"] == lease.draft_root
    assert Path(call["cwd"]) != Path(lease.draft_root)
    assert list(workspace.iterdir()) == []
    assert str(call["prompt"]).count("TARGET CONTEXT") == 1


@pytest.mark.parametrize(
    ("provider_metrics", "expected_action", "model_invoked"),
    [
        (
            {
                "model_invoked": True,
                "timed_out": True,
                "model_visible_leakage_audit": {"passed": False},
            },
            "model_visible_leakage",
            True,
        ),
        ({"model_invoked": True, "timed_out": True}, "timeout", True),
        ({"model_invoked": True, "is_error": True}, "transport_error", True),
        ({}, "transport_error", False),
    ],
)
def test_supervisor_records_failed_provider_turns(
    tmp_path: Path,
    provider_metrics: dict[str, object],
    expected_action: str,
    model_invoked: bool,
) -> None:
    class ProviderError(RuntimeError):
        def __init__(self) -> None:
            self.metrics = provider_metrics
            super().__init__("safe provider failure")

    supervisor = _supervisor(
        tmp_path,
        lambda **_kwargs: (_ for _ in ()).throw(ProviderError()),
    )
    supervisor.grant(FolderRequest(choice="new", new_folder_name="example"))

    with pytest.raises(ProviderError):
        supervisor.build(prompt="build")

    assert len(supervisor.turn_metrics) == 1
    turn = supervisor.turn_metrics[0]
    assert turn["action"] == expected_action
    assert turn["status"] == "failed"
    assert turn["model_invoked"] is model_invoked
    assert turn["error_kind"] == "ProviderError"


def test_supervisor_resume_uses_persisted_session_and_existing_lease(tmp_path: Path) -> None:
    first_calls: list[dict[str, object]] = []

    def first_turn(**kwargs) -> AgentTurnResult:
        first_calls.append(kwargs)
        return AgentTurnResult(envelope=_finish(), session_id="persisted")

    first = _supervisor(tmp_path, first_turn, run_id="resume")
    first.grant(FolderRequest(choice="new", new_folder_name="example"))
    first.build(prompt="initial")

    resumed_calls: list[dict[str, object]] = []

    def resumed_turn(**kwargs) -> AgentTurnResult:
        resumed_calls.append(kwargs)
        return AgentTurnResult(envelope=_finish(), session_id="persisted")

    restored = _supervisor(tmp_path, resumed_turn, run_id="resume")
    assert restored.lease is not None
    assert restored.lease.state is LeaseState.ACTIVE
    restored.build(prompt="fix validation", resume=True)

    assert resumed_calls[0]["resume_session"] == "persisted"
    assert "AUTONOMOUS CONTINUATION" in resumed_calls[0]["prompt"]
    assert "CODE-SUPPLIED TARGET DATA" not in resumed_calls[0]["prompt"]


def test_supervisor_resume_requires_a_persisted_session(tmp_path: Path) -> None:
    supervisor = _supervisor(
        tmp_path,
        lambda **_kwargs: AgentTurnResult(envelope=_finish()),
    )
    supervisor.grant(FolderRequest(choice="new", new_folder_name="example"))

    with pytest.raises(SupervisorStateError, match="persisted agent session"):
        supervisor.build(prompt="resume", resume=True)


def test_supervisor_grant_releases_lock_when_draft_creation_fails(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    supervisor = _supervisor(
        tmp_path,
        lambda **_kwargs: AgentTurnResult(envelope=_finish()),
        source_dir=missing,
    )

    with pytest.raises(AgentRunError, match="source is not a directory"):
        supervisor.grant(FolderRequest(choice="existing", script_id=3))
    assert supervisor.run.active_folder_locks() == frozenset()


def test_supervisor_discard_removes_draft_and_releases_lock(tmp_path: Path) -> None:
    supervisor = _supervisor(
        tmp_path,
        lambda **_kwargs: AgentTurnResult(envelope=_finish()),
    )
    lease = supervisor.grant(FolderRequest(choice="new", new_folder_name="example"))
    draft = Path(lease.draft_root)

    assert supervisor.discard().state is LeaseState.DISCARDED
    assert not draft.exists()
    assert supervisor.run.active_folder_locks() == frozenset()


def test_supervisor_rejects_run_root_inside_repository(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    run = AgentRun(repo, "nested")

    with pytest.raises(SupervisorStateError, match="outside repository"):
        SiteAiAgentSupervisor(
            run=run,
            repo_root=repo,
            apex_domain_id=7,
            apex_hostname="example.test",
            agent_turn=lambda **_kwargs: AgentTurnResult(envelope=_finish()),
            validate_target=lambda _request: ResolvedTarget("target", None),
        )


def test_supervisor_mcp_env_exposes_only_validated_roots_and_baseline(
    monkeypatch,
    tmp_path: Path,
) -> None:
    reference = tmp_path / "reference"
    reference.mkdir()
    broker_root = tmp_path / "broker"
    broker_root.mkdir()
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_MCP_PYTHONPATH", str(broker_root))
    monkeypatch.setenv("WEBARCHIVER_DATABASE_URL", "sqlite+pysqlite:///test.sqlite3")
    monkeypatch.setenv("WEBARCHIVER_PROXY_POOL_ENABLED", "true")
    monkeypatch.setenv("WEBARCHIVER_PROXY_COOLDOWN_SECONDS", "5.0")
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_SQLITE_EVALUATION", "1")
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_SQLITE_EVALUATION_CUSTOM_TABLES",
        "1",
    )
    supervisor = _supervisor(
        tmp_path,
        lambda **_kwargs: AgentTurnResult(envelope=_finish()),
        reference_root=reference,
        candidate_knowledge_baseline={"candidate/general.md": "abc"},
    )
    supervisor.grant(FolderRequest(choice="new", new_folder_name="example"))

    env = supervisor._mcp_env()

    assert env["WEBARCHIVER_SITE_AI_MCP_REFERENCE_ROOT"] == str(reference.resolve())
    assert json.loads(env["WEBARCHIVER_SITE_AI_MCP_CANDIDATE_KNOWLEDGE_BASELINE"]) == {
        "candidate/general.md": "abc"
    }
    assert os.path.isabs(env["PYTHONPATH"].split(os.pathsep)[0])
    assert env["WEBARCHIVER_PROXY_POOL_ENABLED"] == "true"
    assert env["WEBARCHIVER_PROXY_COOLDOWN_SECONDS"] == "5.0"
    assert env["WEBARCHIVER_SITE_AI_SQLITE_EVALUATION"] == "1"
    assert env["WEBARCHIVER_SITE_AI_SQLITE_EVALUATION_CUSTOM_TABLES"] == "1"
    assert env[SQLALCHEMY_CEXT_RUNTIME_ENV] == SQLALCHEMY_CEXT_RUNTIME_DISABLED


def test_supervisor_build_rejects_symlink_created_by_agent(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()

    def agent_turn(**kwargs) -> AgentTurnResult:
        Path(kwargs["cwd"], "escape").symlink_to(outside, target_is_directory=True)
        return AgentTurnResult(envelope=_finish(), session_id="session")

    supervisor = _supervisor(tmp_path, agent_turn)
    supervisor.grant(FolderRequest(choice="new", new_folder_name="example"))

    with pytest.raises(AgentRunError, match="symlink"):
        supervisor.build(prompt="build")


def test_supervisor_build_requires_an_active_lease(tmp_path: Path) -> None:
    supervisor = _supervisor(
        tmp_path,
        lambda **_kwargs: AgentTurnResult(envelope=_finish()),
    )
    with pytest.raises(SupervisorStateError, match="active lease"):
        supervisor.build(prompt="build")
