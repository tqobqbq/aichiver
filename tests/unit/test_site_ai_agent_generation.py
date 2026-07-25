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
    KnowledgeDeclaration,
)
from webarchiver.site_ai.agent_run import AgentRun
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
        draft = Path(kwargs["cwd"])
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


def _run(
    monkeypatch,
    tmp_path: Path,
    agent,
    *,
    target: ResolvedTarget | None = None,
    validate=None,
    run_id: str = "generation",
    provider: str = "codex",
    **overrides,
):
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
    monkeypatch.setattr(agent_generation, "live_explore_enabled", lambda: False)
    monkeypatch.setattr(
        agent_generation,
        "model_boundary_forbidden_values",
        lambda *_args, **_kwargs: (),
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
            "passive_discovery_disabled": True,
            "subject_term": "code value",
        },
    ) == {
        "rewrite_context": {"package_id": 4},
        "entry_urls": ["https://current.example/"],
        "passive_capture_count": 3,
        "passive_discovery_disabled": True,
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
            "passive_discovery_disabled": True,
            "subject_term": "正確",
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
    assert result["lease"]["folder_key"] == "new"
    assert result["validation"]["status"] == "ok"
    assert result["validation"]["model_visible_leakage_audit"]["passed"] is True
    assert result["agent"]["autonomous_build"] is True
    assert result["agent"]["build_turn_count"] == 1
    assert result["agent"]["turn_count"] == 1
    assert [call["phase"] for call in agent.calls] == ["build"]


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

    assert "profile marker does not match" in str(raised.value.__cause__)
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


def test_knowledge_finish_issues_require_real_current_session_topics(
    monkeypatch,
) -> None:
    from webarchiver.site_ai import review_assets

    assert agent_generation._knowledge_finish_issues(
        SimpleNamespace(knowledge=None), apex_domain_id=7
    ) == [
        "finish artifacts require knowledge.updated_topics or knowledge.no_candidate_reason"
    ]
    assert agent_generation._knowledge_finish_issues(
        SimpleNamespace(
            knowledge=KnowledgeDeclaration(no_candidate_reason="nothing reusable")
        ),
        apex_domain_id=7,
    ) == []

    current = {"candidate/general.md": "same"}
    monkeypatch.setattr(
        review_assets,
        "list_global_knowledge",
        lambda **_kwargs: [{"path": "candidate/general.md"}],
    )
    monkeypatch.setattr(
        review_assets,
        "candidate_knowledge_snapshot",
        lambda **_kwargs: dict(current),
    )
    artifacts = SimpleNamespace(
        knowledge=KnowledgeDeclaration(updated_topics=["candidate/general.md"])
    )
    unchanged = agent_generation._knowledge_finish_issues(
        artifacts,
        apex_domain_id=7,
        candidate_baseline={"candidate/general.md": "same"},
    )
    assert unchanged and "unchanged candidate" in unchanged[0]

    current["candidate/general.md"] = "changed"
    assert agent_generation._knowledge_finish_issues(
        artifacts,
        apex_domain_id=7,
        candidate_baseline={"candidate/general.md": "same"},
    ) == []
    missing = agent_generation._knowledge_finish_issues(
        SimpleNamespace(
            knowledge=KnowledgeDeclaration(updated_topics=["candidate/missing.md"])
        ),
        apex_domain_id=7,
    )
    assert missing and "no matching candidate" in missing[0]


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


def test_production_codex_home_is_cleaned_after_setup_failure(
    monkeypatch,
    tmp_path: Path,
) -> None:
    prepared: list[Path] = []
    cleaned: list[Path] = []
    repo = tmp_path / "repo"
    repo.mkdir()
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
        "prepare_site_ai_codex_home",
        lambda path: prepared.append(Path(path)),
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

    assert prepared == [tmp_path / "runs" / "cleanup" / "codex-home"]
    assert cleaned == prepared
