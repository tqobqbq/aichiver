from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.site_ai import agent_generation
from webarchiver.site_ai.agent_codex import (
    SITE_AI_CODEX_MODEL_ENV,
    SITE_AI_CODEX_REASONING_EFFORT_ENV,
)
from webarchiver.site_ai.agent_draft_validation import DraftValidationError
from webarchiver.site_ai.agent_generation import AgentGenerationError, run_agent_generation
from webarchiver.site_ai.agent_lease import (
    ControlEnvelope,
    FinishArtifacts,
)
from webarchiver.site_ai.agent_run import AgentRun
from webarchiver.site_ai.induction_state import (
    INDUCTION_STATE_ENV,
    INDUCTION_STATE_PROFILE,
    write_induction_state,
)
from webarchiver.site_ai.agent_supervisor import (
    AgentTurnResult,
    ResolvedTarget,
    SupervisorStateError,
)


def _live_check(crawler: str) -> dict[str, object]:
    return {
        "url": "https://example.test/items/1",
        "page_type": "item",
        "crawler": crawler,
        "source_capture_ids": [1],
        "record_types": ["item"],
        "required_fields": ["source_url", "title"],
        "min_records": 1,
    }


class _AuthoringAgent:
    def __init__(
        self,
        *,
        script: str = "0.py",
        codec: str = "0.codec.html",
        router: str = "router.py",
        supersedes: dict[str, int] | None = None,
        plans: dict[str, object] | None = None,
        written_files: tuple[str, ...] | None = None,
    ) -> None:
        self.script = script
        self.codec = codec
        self.router = router
        self.supersedes = dict(supersedes or {})
        self.plans = dict(plans or {})
        self.written_files = (
            written_files
            if written_files is not None
            else (
                script,
                codec,
                router,
                *(("plans.py",) if self.plans else ()),
            )
        )
        self.calls: list[dict[str, object]] = []

    def __call__(self, **kwargs) -> AgentTurnResult:
        self.calls.append(kwargs)
        mcp_env = kwargs.get("mcp_env")
        draft = Path(
            mcp_env["WEBARCHIVER_SITE_AI_MCP_PACKAGE_PATH"]
            if isinstance(mcp_env, dict)
            else kwargs["cwd"]
        )
        for relative in self.written_files:
            target = draft / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if relative.endswith("router.py"):
                content = f"def route_url(url):\n    return {self.script!r}\n"
            elif relative.endswith(".py"):
                content = "# generated crawler or plan\n"
            else:
                content = "codec\n"
            target.write_text(content, encoding="utf-8")
        return AgentTurnResult(
            envelope=ControlEnvelope(
                action="finish",
                reason="authored and validated",
                artifacts=FinishArtifacts(
                    scripts=[self.script],
                    codecs=[self.codec],
                    router=self.router,
                    supersedes=self.supersedes,
                    plans=self.plans,
                    active_crawl=(
                        {
                            "worthwhile": True,
                            "evidence": "stable incremental discovery supports periodic crawling",
                        }
                        if self.plans
                        else {
                            "worthwhile": False,
                            "reason": "no evidence-backed periodic discovery value",
                        }
                    ),
                    live_checks=[_live_check(self.script)],
                    knowledge={"no_candidate_reason": "site-specific result"},
                ),
            ),
            session_id="build-session",
            metrics={
                "model_invoked": True,
                "event_count": 2,
                "event_type_counts": {"turn.completed": 1},
                "tool_call_count": 2,
                "tool_name_counts": {"validate_draft": 1, "execute_live_check": 1},
                "usage": {"input_tokens": 100, "output_tokens": 20},
            },
        )


class _RefusingAgent:
    def __init__(self, reason: str = "no stable deterministic schema") -> None:
        self.reason = reason
        self.calls: list[dict[str, object]] = []

    def __call__(self, **kwargs) -> AgentTurnResult:
        self.calls.append(kwargs)
        mcp_env = kwargs.get("mcp_env")
        draft = Path(mcp_env["WEBARCHIVER_SITE_AI_MCP_PACKAGE_PATH"])
        (draft / "partial.py").write_text("# incomplete\n", encoding="utf-8")
        return AgentTurnResult(
            envelope=ControlEnvelope(action="refuse", reason=self.reason),
            session_id="refusal-session",
            metrics={"model_invoked": True, "tool_call_count": 1},
        )


def _fake_codex_runtime(tmp_path: Path) -> dict[str, Path]:
    session_root = tmp_path / "anonymous-runtime" / "session-0123456789abcdef0123456789abcdef"
    workspace = session_root / "workspace"
    codex_home = session_root / "codex-home"
    workspace.mkdir(parents=True)
    codex_home.mkdir()
    return {
        "session_root": session_root,
        "workspace": workspace,
        "codex_home": codex_home,
    }


def _run(
    monkeypatch,
    tmp_path: Path,
    agent,
    *,
    target: ResolvedTarget | None = None,
    validate=None,
    run_id: str = "generation",
    provider: str = "codex",
    live_mode: bool = False,
    **overrides,
):
    if "agent_reference_root" not in overrides:
        from webarchiver.site_ai import agent_reference

        monkeypatch.setattr(
            agent_reference,
            "build_agent_reference_tree",
            lambda _source, target, **_kwargs: Path(target).mkdir(
                parents=True,
                exist_ok=True,
            ),
        )
        monkeypatch.setattr(
            agent_reference,
            "validate_agent_reference_tree",
            lambda *_args, **_kwargs: None,
        )
    resolved = target or ResolvedTarget(
        folder_key="new",
        source_dir=None,
        target_script_id=None,
    )
    monkeypatch.setattr(
        agent_generation,
        "build_db_target_validator",
        lambda *_args, **_kwargs: lambda _request: resolved,
    )
    monkeypatch.setattr(
        agent_generation,
        "_autonomous_prompt_and_context",
        lambda _db, **kwargs: (
            str(kwargs["base_prompt"]),
            dict(kwargs.get("context") or {}),
        ),
    )
    monkeypatch.setattr(
        agent_generation,
        "validate_agent_draft",
        validate or (lambda **_kwargs: {"status": "ok"}),
    )
    monkeypatch.setattr(
        agent_generation,
        "live_explore_enabled",
        lambda: live_mode,
    )
    monkeypatch.setattr(
        agent_generation,
        "model_boundary_forbidden_values",
        lambda *_args, **_kwargs: {},
    )
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", provider)
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    kwargs = {
        "db": SimpleNamespace(),
        "apex": SimpleNamespace(id=7, apex_hostname="example.test", route_script_id=0),
        "run_root": tmp_path / "runs",
        "run_id": run_id,
        "repo_root": repo,
        "script_root": repo / "scripts",
        "agent_turn": agent,
        "register_script": lambda _db, _path: SimpleNamespace(id=123),
    }
    kwargs.update(overrides)
    return run_agent_generation(**kwargs)


def test_default_codex_turn_pins_model_and_effort_at_run_start(monkeypatch) -> None:
    selected: list[tuple[str | None, str | None]] = []

    def fake_codex_turn(*, model=None, reasoning_effort=None, **_kwargs):
        selected.append((model, reasoning_effort))
        return model, reasoning_effort

    monkeypatch.setattr(agent_generation, "codex_agent_turn", fake_codex_turn)
    monkeypatch.setenv(SITE_AI_CODEX_MODEL_ENV, "gpt-5.6-terra")
    monkeypatch.setenv(SITE_AI_CODEX_REASONING_EFFORT_ENV, "ultra")
    run_turn = agent_generation._resolve_agent_turn_for_run("codex")
    monkeypatch.setenv(SITE_AI_CODEX_MODEL_ENV, "gpt-5.6-sol")
    monkeypatch.setenv(SITE_AI_CODEX_REASONING_EFFORT_ENV, "xhigh")

    assert run_turn() == ("gpt-5.6-terra", "ultra")
    assert run_turn() == ("gpt-5.6-terra", "ultra")
    assert selected == [
        ("gpt-5.6-terra", "ultra"),
        ("gpt-5.6-terra", "ultra"),
    ]


def test_validation_revision_budget_defaults_to_four(monkeypatch) -> None:
    monkeypatch.delenv(
        "WEBARCHIVER_SITE_AI_AGENT_MAX_VALIDATION_REVISIONS",
        raising=False,
    )
    assert agent_generation._agent_max_validation_revisions() == 4


def test_live_exploration_context_is_merged_and_code_owned_data_wins() -> None:
    assert agent_generation._merge_live_explore_context(
        {
            "rewrite_context": {"package_id": 4},
            "entry_urls": ["https://stale.example/"],
            "subject_term": "caller value",
        },
        {
            "entry_urls": ["https://current.example/"],
            "passive_capture_count": 3,
            "subject_term": "code value",
        },
    ) == {
        "rewrite_context": {"package_id": 4},
        "entry_urls": ["https://current.example/"],
        "passive_capture_count": 3,
        "subject_term": "code value",
    }
    assert agent_generation._merge_live_explore_context(
        {"rewrite_context": {"package_id": 4}, "subject_term": "caller value"},
        None,
    ) == {"rewrite_context": {"package_id": 4}}


def test_live_exploration_context_preserves_frozen_entry_strings(
    tmp_path: Path,
) -> None:
    from webarchiver.db.models import ApexDomain
    from webarchiver.db.session import Base, build_session_factory
    from webarchiver.storage.shared import get_or_create_url

    engine, factory = build_session_factory(
        f"sqlite+pysqlite:///{tmp_path / 'frozen-entry.sqlite3'}"
    )
    Base.metadata.create_all(engine)
    db = factory()
    frozen = [
        "https://example.test/tags/%E6%AD%A3%E7%A2%BA/novels",
        "https://example.test/tags/正確/manga",
    ]
    try:
        for url in [*frozen, "https://example.test/discovered/999"]:
            get_or_create_url(db, url)
        apex = db.query(ApexDomain).filter_by(apex_hostname="example.test").one()
        apex.notes_json = {
            "site_ai_entry_urls": frozen,
            "site_ai_subject_term": "正確",
        }
        db.commit()

        assert agent_generation._live_explore_context(db, apex=apex) == {
            "entry_urls": frozen,
            "passive_capture_count": 0,
            "subject_term": "正確",
        }
        prompt, target_context = agent_generation._autonomous_prompt_and_context(
            db,
            apex=apex,
            base_prompt="BASE",
            context={"subject_term": "caller value"},
        )
        visible_context = json.loads(prompt.rsplit(": ", 1)[1])
        assert visible_context == {
            "apex": "example.test",
            "apex_id": int(apex.id),
            "entry_urls": frozen,
            "passive_capture_count": 0,
            "subject_term": "正確",
        }
        assert target_context == {
            "entry_urls": frozen,
            "passive_capture_count": 0,
        }
    finally:
        db.close()
        engine.dispose()


def test_run_agent_generation_registers_finished_build(
    monkeypatch,
    tmp_path: Path,
) -> None:
    agent = _AuthoringAgent()

    result = _run(monkeypatch, tmp_path, agent)

    assert result["status"] == "agent_authored"
    assert result["script_id"] == 123
    assert result["target_script_id"] == 123
    assert result["script_path"].endswith("/0.py")
    assert result["authored"]["scripts"][0].endswith("/0.py")
    assert result["authored"]["codecs"][0].endswith("/0.codec.html")
    assert result["authored"]["router"].endswith("/router.py")
    assert result["authored"]["supersedes"] == {}
    assert result["authored"]["active_crawl"] == {
        "worthwhile": False,
        "reason": "no evidence-backed periodic discovery value",
    }
    assert result["lease"]["folder_key"] == "new"
    assert result["validation"]["status"] == "ok"
    assert result["validation"]["model_visible_leakage_audit"]["passed"] is True
    assert result["agent"]["autonomous_build"] is True
    assert result["agent"]["build_turn_count"] == 1
    assert result["agent"]["turn_count"] == 1
    assert [call["phase"] for call in agent.calls] == ["build"]


def test_supervisor_hides_induction_path_and_host_finish_reads_same_state(
    monkeypatch,
    tmp_path: Path,
) -> None:
    agent = _AuthoringAgent()
    persisted_state = {
        "profile": INDUCTION_STATE_PROFILE,
        "evidence": {
            "0.codec.html": [
                {
                    "structure_group_id": "structure-test",
                    "capture_ids": [11, 12],
                    "instance_urls": [
                        "https://example.test/items/11",
                        "https://example.test/items/12",
                    ],
                }
            ]
        },
        "certifications": {
            "0.codec.html": {
                "codec_sha256": "a" * 64,
                "evidence_sha256": "b" * 64,
            }
        },
    }
    read_paths: list[Path] = []
    validated_states: list[object] = []
    real_read_state = agent_generation.read_induction_state

    def read_state(path: str | Path) -> dict[str, object]:
        read_paths.append(Path(path))
        return real_read_state(path)

    def writing_agent(**kwargs) -> AgentTurnResult:
        result = agent(**kwargs)
        write_induction_state(
            kwargs["mcp_env"][INDUCTION_STATE_ENV],
            persisted_state,
        )
        return result

    def validate(**kwargs) -> dict[str, object]:
        validated_states.append(kwargs.get("induction_state"))
        return {"status": "ok"}

    monkeypatch.setattr(agent_generation, "read_induction_state", read_state)
    result = _run(
        monkeypatch,
        tmp_path,
        writing_agent,
        validate=validate,
        run_id="induction-host-finish",
    )

    [call] = agent.calls
    mcp_env = call["mcp_env"]
    state_path = Path(mcp_env[INDUCTION_STATE_ENV])
    draft_path = Path(mcp_env["WEBARCHIVER_SITE_AI_MCP_PACKAGE_PATH"])
    assert state_path.is_file()
    assert state_path.parent.name == "audit"
    assert not state_path.is_relative_to(draft_path)
    assert str(state_path) not in str(call["prompt"])
    assert str(state_path) not in "\n".join(
        path.read_text(encoding="utf-8")
        for path in draft_path.rglob("*")
        if path.is_file()
    )
    assert read_paths == [state_path]
    assert validated_states == [persisted_state]
    assert result["validation"]["status"] == "ok"


def test_run_agent_generation_returns_audited_refusal_without_registration(
    monkeypatch,
    tmp_path: Path,
) -> None:
    agent = _RefusingAgent("site evidence has no stable entity boundary")

    result = _run(
        monkeypatch,
        tmp_path,
        agent,
        register_script=lambda *_args, **_kwargs: pytest.fail(
            "refusal must not register a script"
        ),
    )

    assert result["status"] == "refused"
    assert result["refusal"] == {
        "reason": "site evidence has no stable entity boundary",
        "recommended_action": "keep_default_capture",
    }
    assert result["lease"]["state"] == "refused"
    assert result["lease"]["draft_discarded"] is True
    assert not Path(result["lease"]["draft_root"]).exists()
    assert result["agent"]["build_turn_count"] == 1
    output_root = tmp_path / "runs" / "generation" / "output"
    assert json.loads((output_root / "decision.json").read_text())["action"] == "refuse"
    assert json.loads((output_root / "final.json").read_text())["decision"] == "refused"


def test_rewrite_agent_refusal_requires_human_review(
    monkeypatch,
    tmp_path: Path,
) -> None:
    source = tmp_path / "source-package"
    source.mkdir()
    agent = _RefusingAgent()

    result = _run(
        monkeypatch,
        tmp_path,
        agent,
        target=ResolvedTarget(
            folder_key="package-41",
            source_dir=source,
            target_script_id=41,
        ),
    )

    assert result["status"] == "refused"
    assert result["refusal"]["recommended_action"] == "human_review_required"
    assert result["lease"]["target_script_id"] == 41


def test_finish_with_plans_does_not_implicitly_run_live_or_plan_tools(
    monkeypatch,
    tmp_path: Path,
) -> None:
    from webarchiver.site_ai import draft_live_gate, draft_plan_gate, review_assets

    agent = _AuthoringAgent(plans={"plans.py:incremental": 3600})
    monkeypatch.setattr(
        agent_generation,
        "_live_explore_context",
        lambda *_args, **_kwargs: {
            "entry_urls": ["https://example.test/items/1"],
            "passive_capture_count": 1,
        },
    )
    monkeypatch.setattr(
        review_assets,
        "candidate_knowledge_snapshot",
        lambda **_kwargs: {},
    )
    monkeypatch.setattr(
        draft_live_gate,
        "run_draft_live_gate",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("finish must not invoke the optional live-check tool")
        ),
    )
    monkeypatch.setattr(
        draft_plan_gate,
        "run_draft_plan_gate",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("finish must not execute a generated plan")
        ),
    )

    result = _run(
        monkeypatch,
        tmp_path,
        agent,
        live_mode=True,
        run_id="plan-retry",
    )

    assert "draft_live_gate" not in result["validation"]
    assert "draft_plan_gate" not in result["validation"]
    assert [call["resume_session"] for call in agent.calls] == [None]


def test_finish_without_plans_does_not_implicitly_run_live_or_plan_tools(
    monkeypatch,
    tmp_path: Path,
) -> None:
    from webarchiver.site_ai import draft_live_gate, draft_plan_gate, review_assets

    monkeypatch.setattr(
        agent_generation,
        "_live_explore_context",
        lambda *_args, **_kwargs: {
            "entry_urls": ["https://example.test/items/1"],
            "passive_capture_count": 1,
        },
    )
    monkeypatch.setattr(
        review_assets,
        "candidate_knowledge_snapshot",
        lambda **_kwargs: {},
    )
    monkeypatch.setattr(
        draft_live_gate,
        "run_draft_live_gate",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("finish must not invoke the optional live-check tool")
        ),
    )
    monkeypatch.setattr(
        draft_plan_gate,
        "run_draft_plan_gate",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("plan gate must not run without declarations")
        ),
    )

    result = _run(
        monkeypatch,
        tmp_path,
        _AuthoringAgent(),
        live_mode=True,
        run_id="no-plan-gate",
    )

    assert "draft_live_gate" not in result["validation"]
    assert "draft_plan_gate" not in result["validation"]


def test_existing_target_build_is_append_only_and_preserves_target_identity(
    monkeypatch,
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "0.py").write_text("# existing\n", encoding="utf-8")
    (source / "0.codec.html").write_text("old codec\n", encoding="utf-8")
    (source / "router.py").write_text("# old router\n", encoding="utf-8")
    target = ResolvedTarget(
        folder_key="existing-77",
        source_dir=source,
        target_script_id=77,
    )
    agent = _AuthoringAgent(
        script="1.py",
        codec="1.codec.html",
        supersedes={"1.py": 77},
    )

    result = _run(monkeypatch, tmp_path, agent, target=target)

    assert result["target_script_id"] == 77
    assert result["authored"]["supersedes"] == {"1.py": 77}
    prompt = str(agent.calls[0]["prompt"])
    assert "next pair is 1.py and 1.codec.html" in prompt
    assert "Preserve existing numbered files and add a new pair" in prompt
    draft = Path(result["lease"]["draft_root"])
    assert (draft / "0.py").read_text(encoding="utf-8") == "# existing\n"


def test_finish_validation_freezes_semantic_targets_for_same_session_revision(
    monkeypatch,
    tmp_path: Path,
) -> None:
    observed: list[dict[str, tuple[str, ...]] | None] = []

    def validate(**kwargs):
        observed.append(kwargs["semantic_review_targets"])
        if len(observed) == 1:
            raise DraftValidationError(
                ["semantic review required"],
                {
                    "semantic_review_targets": {
                        "0.codec.html": ["title", "published_at"]
                    },
                    "repair_targets": [
                        {"codec_path": "0.codec.html", "field": "title"}
                    ],
                },
            )
        return {"status": "ok"}

    agent = _AuthoringAgent()
    result = _run(monkeypatch, tmp_path, agent, validate=validate)

    assert observed == [
        None,
        {"0.codec.html": ("title", "published_at")},
    ]
    assert result["agent"]["validation_revisions"] == 1
    assert [call["resume_session"] for call in agent.calls] == [None, "build-session"]
    assert "AUTONOMOUS CONTINUATION" in str(agent.calls[1]["prompt"])
    assert '"repair_targets"' in str(agent.calls[1]["prompt"])


def test_generation_returns_declared_plans_and_lineage(
    monkeypatch,
    tmp_path: Path,
) -> None:
    plans = {"plans.py:incremental": 86400}
    result = _run(
        monkeypatch,
        tmp_path,
        _AuthoringAgent(supersedes={"0.py": 77}, plans=plans),
    )

    assert result["authored"]["supersedes"] == {"0.py": 77}
    assert result["authored"]["active_crawl"] == {
        "worthwhile": True,
        "evidence": "stable incremental discovery supports periodic crawling",
    }
    assert result["authored"]["plans"] == plans
    assert result["authored"]["plans_module"].endswith("/plans.py")


def test_generation_omits_plan_keys_when_none_declared(
    monkeypatch,
    tmp_path: Path,
) -> None:
    result = _run(monkeypatch, tmp_path, _AuthoringAgent())
    assert "plans" not in result["authored"]
    assert "plans_module" not in result["authored"]


@pytest.mark.parametrize(
    ("agent", "message"),
    [
        (
            _AuthoringAgent(written_files=("0.py", "router.py")),
            "without writing 0.codec.html",
        ),
        (
            _AuthoringAgent(
                plans={"plans.py:incremental": 3600},
                written_files=("0.py", "0.codec.html", "router.py"),
            ),
            "without writing plans.py",
        ),
    ],
)
def test_generation_requires_every_declared_file(
    monkeypatch,
    tmp_path: Path,
    agent,
    message: str,
) -> None:
    with pytest.raises(AgentGenerationError, match=message):
        _run(monkeypatch, tmp_path, agent)


def test_generation_rejects_artifact_path_outside_draft(
    monkeypatch,
    tmp_path: Path,
) -> None:
    with pytest.raises(AgentGenerationError, match="escapes root"):
        _run(monkeypatch, tmp_path, _AuthoringAgent(router="../outside.py"))


def test_generation_rejects_stale_reference_before_agent_turn(
    monkeypatch,
    tmp_path: Path,
) -> None:
    stale = tmp_path / "stale-reference"
    stale.mkdir()
    (stale / "AGENT_REFERENCE.md").write_text(
        "# Production contract reference\n\n"
        "Profile: `webarchiver-site-ai-agent-reference-v8`.\n",
        encoding="utf-8",
    )
    agent = _AuthoringAgent()

    with pytest.raises(AgentGenerationError, match="public profile validation") as raised:
        _run(
            monkeypatch,
            tmp_path,
            agent,
            agent_reference_root=stale,
        )

    assert "manifest is unavailable" in str(raised.value.__cause__)
    assert agent.calls == []


def test_generation_labels_selected_provider(monkeypatch, tmp_path: Path) -> None:
    agent = _AuthoringAgent()
    result = _run(monkeypatch, tmp_path, agent, provider="claude")
    assert result["agent"]["provider"] == "claude"


def test_generation_records_pre_model_turn_failure_with_truthful_metrics(
    monkeypatch,
    tmp_path: Path,
) -> None:
    def fail(**_kwargs):
        raise SupervisorStateError("pre-model configuration failure")

    with pytest.raises(AgentGenerationError, match="pre-model configuration failure") as raised:
        _run(monkeypatch, tmp_path, fail)

    metrics = raised.value.metrics
    assert metrics is not None
    assert metrics["model_invoked"] is False
    assert metrics["turn_count"] == 1
    assert metrics["build_turn_count"] == 1
    assert metrics["turns"][0]["status"] == "failed"
    assert metrics["turns"][0]["action"] == "transport_error"
    assert metrics["usage"]["total_tokens"] == 0


def test_agent_metrics_aggregate_build_telemetry(tmp_path: Path) -> None:
    metrics = agent_generation._agent_metrics_from_turns(
        provider="codex",
        run=AgentRun(tmp_path / "runs", "metrics").ensure_dirs(),
        turns=(
            {
                "turn": 1,
                "phase": "build",
                "action": "finish",
                "event_count": 2,
                "event_type_counts": {"turn.started": 1},
                "tool_call_count": 2,
                "tool_name_counts": {"validate_draft": 1},
                "tool_error_name_counts": {"validate_draft": 1},
                "usage": {"input_tokens": 30, "output_tokens": 3},
            },
            {
                "turn": 2,
                "phase": "build",
                "action": "finish",
                "event_count": 3,
                "event_type_counts": {"turn.completed": 1},
                "tool_call_count": 1,
                "tool_name_counts": {"validate_draft": 1},
                "usage": {"input_tokens": 40, "output_tokens": 4},
            },
        ),
        validation_revisions=1,
        autonomous_session_budget={"stop_reason": "finished"},
    )

    assert metrics["model_invoked"] is True
    assert metrics["turn_count"] == 2
    assert metrics["build_turn_count"] == 2
    assert metrics["validation_revisions"] == 1
    assert metrics["event_count"] == 5
    assert metrics["event_type_counts"] == {"turn.completed": 1, "turn.started": 1}
    assert metrics["tool_call_count"] == 3
    assert metrics["tool_name_counts"] == {"validate_draft": 2}
    assert metrics["tool_error_name_counts"] == {"validate_draft": 1}
    assert metrics["usage"] == {
        "input_tokens": 70,
        "output_tokens": 7,
        "total_tokens": 77,
    }
    assert metrics["autonomous_session_budget"] == {"stop_reason": "finished"}


def test_agent_metrics_preserve_budget_exhaustion_as_inconclusive(
    tmp_path: Path,
) -> None:
    metrics = agent_generation._agent_metrics_from_turns(
        provider="codex",
        run=AgentRun(tmp_path / "runs", "budget").ensure_dirs(),
        turns=(
            {
                "turn": 1,
                "phase": "build",
                "action": "budget_exhausted",
                "status": "inconclusive",
                "budget_exhausted": True,
                "stream_budget": {"exhausted": True},
            },
        ),
        validation_revisions=0,
    )

    assert metrics["budget_exhausted"] is True
    assert metrics["inconclusive"] is True
    assert metrics["evaluation_classification"] == "inconclusive"


def test_autonomous_session_timeout_is_opt_in(monkeypatch) -> None:
    monkeypatch.delenv(agent_generation.AUTONOMOUS_SESSION_TIMEOUT_ENV, raising=False)
    assert agent_generation._autonomous_session_timeout_seconds() is None
    monkeypatch.setenv(agent_generation.AUTONOMOUS_SESSION_TIMEOUT_ENV, "1800")
    assert agent_generation._autonomous_session_timeout_seconds() == 1800.0


@pytest.mark.parametrize("raw", ["0", "-1", "nan", "inf", "invalid"])
def test_autonomous_session_timeout_rejects_invalid_environment(
    monkeypatch,
    raw: str,
) -> None:
    monkeypatch.setenv(agent_generation.AUTONOMOUS_SESSION_TIMEOUT_ENV, raw)
    with pytest.raises(AgentGenerationError, match=agent_generation.AUTONOMOUS_SESSION_TIMEOUT_ENV):
        agent_generation._autonomous_session_timeout_seconds()


def test_agent_run_root_defaults_outside_repo(monkeypatch, tmp_path: Path) -> None:
    from webarchiver.site_ai.agent_run_config import agent_run_root

    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.delenv("WEBARCHIVER_SITE_AI_RUN_ROOT", raising=False)
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_ROOT", str(repo))
    assert Path(agent_run_root()) == tmp_path / ".webarchiver-site-ai" / "runs"


def test_agent_repo_root_resolves_real_git_toplevel(monkeypatch, tmp_path: Path) -> None:
    from webarchiver.site_ai.agent_run_config import agent_repo_root

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_ROOT", str(repo / "src"))
    assert Path(agent_repo_root()).resolve() == repo.resolve()


def test_agent_repo_root_falls_back_outside_git(monkeypatch, tmp_path: Path) -> None:
    from webarchiver.site_ai.agent_run_config import agent_repo_root

    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_ROOT", str(plain))
    assert agent_repo_root() == str(plain)


def test_production_codex_runtime_is_not_prepared_after_visibility_failure(
    monkeypatch,
    tmp_path: Path,
) -> None:
    scrubbed: list[Path] = []
    prepared: list[Path] = []
    cleaned: list[Path] = []
    repo = tmp_path / "repo"
    repo.mkdir()
    runtime = _fake_codex_runtime(tmp_path)
    monkeypatch.setattr(agent_generation, "live_explore_enabled", lambda: False)
    monkeypatch.setattr(agent_generation, "resolve_cli_provider_name", lambda: "codex")
    monkeypatch.setattr(
        agent_generation,
        "_resolve_agent_turn_for_run",
        lambda _provider: lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("must fail before model turn")
        ),
    )
    monkeypatch.setattr(
        agent_generation,
        "build_db_target_validator",
        lambda *_args, **_kwargs: lambda _request: ResolvedTarget("new", None),
    )
    monkeypatch.setattr(
        agent_generation,
        "prepare_site_ai_codex_runtime",
        lambda: (
            prepared.append(runtime["session_root"])
            or runtime
        ),
    )
    monkeypatch.setattr(
        agent_generation,
        "scrub_stale_site_ai_codex_homes",
        lambda path: scrubbed.append(Path(path)),
    )
    monkeypatch.setattr(
        agent_generation,
        "cleanup_site_ai_codex_home",
        lambda path: cleaned.append(Path(path)),
    )
    monkeypatch.setattr(
        agent_generation,
        "model_boundary_forbidden_values",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("visibility failed")),
    )

    with pytest.raises(RuntimeError, match="visibility failed"):
        run_agent_generation(
            SimpleNamespace(),
            apex=SimpleNamespace(id=7, apex_hostname="example.test", route_script_id=0),
            run_root=tmp_path / "runs",
            run_id="cleanup",
            repo_root=repo,
            script_root=repo / "scripts",
        )

    assert scrubbed == [tmp_path / "runs"]
    assert prepared == []
    assert cleaned == []


def test_production_codex_home_cleanup_failure_preserves_generation_error(
    monkeypatch,
    tmp_path: Path,
) -> None:
    root_error = RuntimeError("supervisor setup failed")
    cleanup_error = RuntimeError("secondary cleanup failure")
    cleaned: list[Path] = []
    runtime = _fake_codex_runtime(tmp_path)
    monkeypatch.setattr(
        agent_generation,
        "_resolve_agent_turn_for_run",
        lambda _provider: lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("must fail before model turn")
        ),
    )
    monkeypatch.setattr(
        agent_generation,
        "scrub_stale_site_ai_codex_homes",
        lambda _path: None,
    )
    monkeypatch.setattr(
        agent_generation,
        "prepare_site_ai_codex_runtime",
        lambda: runtime,
    )
    monkeypatch.setattr(
        agent_generation,
        "cleanup_site_ai_codex_home",
        lambda path: (
            cleaned.append(Path(path))
            or (_ for _ in ()).throw(cleanup_error)
        ),
    )
    monkeypatch.setattr(
        agent_generation,
        "SiteAiAgentSupervisor",
        lambda **_kwargs: (_ for _ in ()).throw(root_error),
    )

    with pytest.raises(RuntimeError) as raised:
        _run(
            monkeypatch,
            tmp_path,
            _AuthoringAgent(),
            agent_turn=None,
            run_id="preserve-root",
        )

    assert raised.value is root_error
    assert cleaned == [runtime["codex_home"]]


def test_production_codex_home_cleanup_failure_propagates_after_success(
    monkeypatch,
    tmp_path: Path,
) -> None:
    agent = _AuthoringAgent()
    cleanup_error = RuntimeError("cleanup failed")
    runtime = _fake_codex_runtime(tmp_path)
    monkeypatch.setattr(
        agent_generation,
        "_resolve_agent_turn_for_run",
        lambda _provider: agent,
    )
    monkeypatch.setattr(
        agent_generation,
        "scrub_stale_site_ai_codex_homes",
        lambda _path: None,
    )
    monkeypatch.setattr(
        agent_generation,
        "prepare_site_ai_codex_runtime",
        lambda: runtime,
    )
    monkeypatch.setattr(
        agent_generation,
        "cleanup_site_ai_codex_home",
        lambda _path: (_ for _ in ()).throw(cleanup_error),
    )

    with pytest.raises(RuntimeError) as raised:
        _run(
            monkeypatch,
            tmp_path,
            agent,
            agent_turn=None,
            run_id="cleanup-fails-after-success",
        )

    assert raised.value is cleanup_error


def test_production_codex_home_prepare_failure_is_not_recleaned(
    monkeypatch,
    tmp_path: Path,
) -> None:
    agent = _AuthoringAgent()
    prepare_error = RuntimeError("prepare failed")
    cleaned: list[Path] = []
    monkeypatch.setattr(
        agent_generation,
        "_resolve_agent_turn_for_run",
        lambda _provider: agent,
    )
    monkeypatch.setattr(
        agent_generation,
        "scrub_stale_site_ai_codex_homes",
        lambda _path: None,
    )
    monkeypatch.setattr(
        agent_generation,
        "prepare_site_ai_codex_runtime",
        lambda: (_ for _ in ()).throw(prepare_error),
    )
    monkeypatch.setattr(
        agent_generation,
        "cleanup_site_ai_codex_home",
        lambda path: cleaned.append(Path(path)),
    )

    with pytest.raises(RuntimeError) as raised:
        _run(
            monkeypatch,
            tmp_path,
            agent,
            agent_turn=None,
            run_id="prepare-fails",
        )

    assert raised.value is prepare_error
    assert cleaned == []


def test_production_wrapper_really_prepares_and_cleans_isolated_codex_home(
    monkeypatch,
    tmp_path: Path,
) -> None:
    from webarchiver.site_ai import agent_codex

    source_home = tmp_path / "source-codex-home"
    source_home.mkdir()
    (source_home / "config.toml").write_text("", encoding="utf-8")
    (source_home / "auth.json").write_text(
        '{"synthetic":"credential"}',
        encoding="utf-8",
    )
    monkeypatch.setenv("CODEX_HOME", str(source_home))
    anonymous_root = tmp_path / "codex-agent-runtime"
    monkeypatch.setattr(
        agent_codex,
        "site_ai_codex_anonymous_runtime_root",
        lambda: anonymous_root,
    )
    agent = _AuthoringAgent()
    monkeypatch.setattr(
        agent_generation,
        "_resolve_agent_turn_for_run",
        lambda _provider: agent,
    )

    result = _run(
        monkeypatch,
        tmp_path,
        agent,
        agent_turn=None,
        run_id="real-codex-home-wrapper",
    )

    assert result["status"] == "agent_authored"
    [isolated] = list(anonymous_root.glob("session-*/codex-home"))
    assert (isolated / agent_codex.SITE_AI_CODEX_HOME_MARKER).is_file()
    assert not (isolated / "config.toml").exists()
    assert not (isolated / "auth.json").exists()
    [call] = agent.calls
    assert Path(call["cwd"]).name == "workspace"
    assert Path(call["cwd"]).parent == isolated.parent
    assert call["anonymous_cli_runtime"] is True
