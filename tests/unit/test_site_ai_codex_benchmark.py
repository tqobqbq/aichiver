from __future__ import annotations

import inspect
import json
from argparse import Namespace
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote, unquote, urlsplit

import pytest

from scripts import benchmark_site_ai_codex as benchmark
from webarchiver.db.enums import CaptureStatus
from webarchiver.time import unix_seconds


_UNSET = object()


def _args(**overrides):
    values = {
        "run": False,
        "preflight": False,
        "fixture": "synthetic",
        "swde_root": None,
        "swde_site": benchmark.DEFAULT_SWDE_SITE,
        "visible_page_id": [],
        "holdout_page_id": [],
        "apex_hostname": None,
        "iteration": "iteration-test",
        "hypothesis": "",
        "prompt_change": [],
        "baseline_report": None,
        "proxy": None,
        "timeout_seconds": None,
        "model": None,
        "effort": None,
    }
    values.update(overrides)
    return Namespace(**values)


def test_synthetic_fixture_has_disjoint_visible_and_holdout_pages() -> None:
    visible, holdout, dataset = benchmark.load_evaluation_pages(_args())
    apex, visible, holdout = benchmark.normalize_page_urls(
        visible,
        holdout,
        explicit_apex=None,
        fallback_apex="example.test",
    )
    manifest = benchmark.dataset_manifest(dataset, visible=visible, holdout=holdout)

    assert apex == "example.test"
    assert len(visible) == 5
    assert len(holdout) == 2
    assert manifest["page_ids_disjoint"] is True
    assert len(manifest["visible_fingerprint_sha256"]) == 64
    assert all(page.gold_fields for page in (*visible, *holdout))


def test_workspace_must_be_outside_repository(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    with pytest.raises(ValueError, match="outside the repository"):
        benchmark.assert_workspace_isolated(repo / "runtime", repo)

    benchmark.assert_workspace_isolated(tmp_path / "runtime", repo)


def test_default_workspace_uses_an_opaque_unique_leaf(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    evaluation_id = "pixiv-luna-r101-live-real"

    first = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id=evaluation_id,
        workspace_root=None,
        output=None,
    )
    second = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id=evaluation_id,
        workspace_root=None,
        output=None,
    )

    runtime_parent = repo.parent / ".webarchiver-site-ai-runtime"
    assert first.evaluation_id == evaluation_id
    assert first.workspace_root.parent == runtime_parent
    assert second.workspace_root.parent == runtime_parent
    assert first.workspace_root != second.workspace_root
    assert len(first.workspace_root.name) == 32
    assert all(character in "0123456789abcdef" for character in first.workspace_root.name)
    assert not any(
        label in first.workspace_root.relative_to(repo.parent).as_posix().casefold()
        for label in (evaluation_id, "pixiv", "luna", "r101", "live-real")
    )
    assert not first.workspace_root.exists()
    assert not second.workspace_root.exists()
    expected_report = repo / benchmark.DEFAULT_REPORT_ROOT / f"{evaluation_id}.json"
    assert first.report_path == expected_report
    assert second.report_path == expected_report


def test_parser_allows_only_the_site_ai_codex_model_allowlist() -> None:
    assert benchmark.build_parser().parse_args(["--model", "gpt-5.6-terra"]).model == "gpt-5.6-terra"
    assert benchmark.build_parser().parse_args(["--model", "gpt-5.6-sol"]).model == "gpt-5.6-sol"

    with pytest.raises(SystemExit):
        benchmark.build_parser().parse_args(["--model", "gpt-5.6-unknown"])


@pytest.mark.parametrize(
    "effort",
    benchmark.SITE_AI_CODEX_ALLOWED_REASONING_EFFORTS,
)
def test_parser_allows_the_full_codex_effort_matrix(effort: str) -> None:
    assert benchmark.build_parser().parse_args(["--effort", effort]).effort == effort


def test_parser_rejects_unknown_codex_effort() -> None:
    with pytest.raises(SystemExit):
        benchmark.build_parser().parse_args(["--effort", "extreme"])


def test_live_parser_defaults_cover_bounded_validation_and_plan_work() -> None:
    args = benchmark.build_parser().parse_args(["--fixture", "live"])

    assert args.passive_max_rounds == 2
    assert args.passive_max_wait_seconds == 30.0
    assert args.proxy_cooldown_seconds == 5.0
    assert args.autonomous_session_timeout_seconds == 1800.0
    overlay = benchmark.live_environment_settings(args)
    assert overlay is not None
    assert "WEBARCHIVER_SITE_AI_LIVE_MAX_FETCHES" not in overlay
    assert "WEBARCHIVER_SITE_AI_LIVE_MIN_INTERVAL_SECONDS" not in overlay
    assert overlay["WEBARCHIVER_PLAN_MAX_FETCHES"] == "20"
    assert overlay["WEBARCHIVER_PLAN_MAX_SECONDS"] == "120.0"
    assert overlay[benchmark.SQLITE_EVALUATION_ENV_FLAG] == "1"
    assert overlay[benchmark.SQLITE_RATE_LIMIT_EVALUATION_ENV] == "1"
    assert overlay[benchmark.AUTONOMOUS_SESSION_TIMEOUT_ENV] == "1800.0"
    assert overlay["WEBARCHIVER_SITE_AI_DRAFT_LIVE_MAX_CHECKS"] == "12"
    assert (
        overlay["WEBARCHIVER_SITE_AI_DRAFT_LIVE_MAX_FETCHES_PER_CHECK"]
        == "12"
    )
    assert (
        overlay["WEBARCHIVER_SITE_AI_DRAFT_LIVE_CHECK_TIMEOUT_SECONDS"]
        == "120.0"
    )
    assert (
        overlay["WEBARCHIVER_SITE_AI_DRAFT_LIVE_TOTAL_TIMEOUT_SECONDS"]
        == "360.0"
    )
    assert "WEBARCHIVER_PROXY_COOLDOWN_SECONDS" not in overlay

    args.proxy = "http://proxy.invalid"
    proxied_overlay = benchmark.live_environment_settings(args)
    assert proxied_overlay is not None
    assert proxied_overlay["WEBARCHIVER_PROXY_COOLDOWN_SECONDS"] == "5.0"


def test_non_live_fixture_does_not_inject_evaluation_only_live_budgets() -> None:
    args = benchmark.build_parser().parse_args(["--fixture", "synthetic"])
    assert benchmark.live_environment_settings(args) is None


@pytest.mark.parametrize("timeout", [0.0, -1.0, float("nan"), float("inf")])
def test_live_overlay_rejects_invalid_autonomous_session_deadline(
    timeout: float,
) -> None:
    args = benchmark.build_parser().parse_args(["--fixture", "live"])
    args.autonomous_session_timeout_seconds = timeout
    with pytest.raises(
        ValueError,
        match="autonomous-session-timeout-seconds",
    ):
        benchmark.live_environment_settings(args)


def test_lookup_record_field_prefers_flat_codec_key_before_nested_path() -> None:
    record = {
        "author.name": "flat value",
        "author": {"name": "nested value"},
    }

    assert benchmark._lookup_record_field(record, "author.name") == "flat value"
    assert (
        benchmark._lookup_record_field(
            {"author": {"name": "nested value"}}, "author.name"
        )
        == "nested value"
    )
    assert benchmark._lookup_record_field(record, "missing.path") is None


def test_live_subject_term_comes_only_from_code_owned_apex_mapping() -> None:
    assert benchmark.live_subject_term(
        ["https://www.pixiv.net/tags/example/novels"]
    ) == "マリア様がみてる"
    assert benchmark.subject_term_for_apex("PIXIV.NET") == "マリア様がみてる"
    assert benchmark.live_subject_term(["https://example.test/items"]) == ""
    assert "subject_term" not in inspect.signature(
        benchmark.create_live_seeded_session
    ).parameters
    option_strings = {
        option
        for action in benchmark.build_parser()._actions
        for option in action.option_strings
    }
    assert "--subject-term" not in option_strings
    assert "--" + "mis" + "sion" not in option_strings


def test_autonomous_visible_capture_ids_come_from_final_live_checks(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "run"
    (run_dir / "output").mkdir(parents=True)
    (run_dir / "output" / "decision.json").write_text(
        json.dumps(
            {
                "phase": "build",
                "action": "finish",
                "artifacts": {
                    "live_checks": [
                        {"source_capture_ids": [9, 7, 9]},
                        {"source_capture_ids": [11]},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )

    assert benchmark.declared_source_capture_ids_from_run(run_dir) == [7, 9, 11]
    assert benchmark.declared_source_capture_ids_from_run(
        run_dir,
        generation_result={
            "authored": {
                "live_checks": [{"source_capture_ids": [5, 3, 5]}]
            }
        },
    ) == [3, 5]
    assert benchmark.declared_source_capture_ids_from_run(
        run_dir,
        generation_result={"authored": {"live_checks": []}},
    ) == []


def test_legacy_write_bootstrap_is_never_a_source_capture_declaration(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "run"
    (run_dir / "audit").mkdir(parents=True)
    (run_dir / "audit" / "write-bootstrap-legacy.json").write_text(
        json.dumps({"capture_ids": [8, 6, 8]}),
        encoding="utf-8",
    )

    assert benchmark.declared_source_capture_ids_from_run(run_dir) == []


def test_live_fixture_report_uses_mapped_subject_context_field() -> None:
    visible, holdout, dataset = benchmark.load_evaluation_pages(
        _args(
            fixture="live",
            entry_url=["https://www.pixiv.net/tags/example/novels"],
        )
    )
    manifest = benchmark.dataset_manifest(
        dataset,
        visible=visible,
        holdout=holdout,
    )

    assert manifest["subject_term"] == "マリア様がみてる"
    forbidden_key = "mis" + "sion"
    assert forbidden_key not in json.dumps(manifest, ensure_ascii=False).casefold()


def test_apex_subject_mapping_does_not_change_base_prompt_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = benchmark.prompt_disclosure_fingerprint()
    monkeypatch.setitem(
        benchmark.SUBJECT_TERMS_BY_APEX,
        "example.test",
        "another topic",
    )

    assert benchmark.prompt_disclosure_fingerprint() == before


def test_configured_environment_sets_and_restores_explicit_model_and_effort(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repo = Path(__file__).resolve().parents[2]
    paths = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id="model-env-test",
        workspace_root=str(tmp_path / "runtime"),
        output=str(tmp_path / "report.json"),
    )
    monkeypatch.setenv(benchmark.SITE_AI_CODEX_MODEL_ENV, "gpt-5.6-sol")
    monkeypatch.setenv(benchmark.SITE_AI_CODEX_REASONING_EFFORT_ENV, "medium")

    with benchmark.configured_environment(
        paths,
        proxy=None,
        timeout_seconds=None,
        model="gpt-5.6-terra",
        reasoning_effort="ultra",
    ):
        assert benchmark.os.environ[benchmark.SITE_AI_CODEX_MODEL_ENV] == "gpt-5.6-terra"
        assert (
            benchmark.os.environ[benchmark.SITE_AI_CODEX_REASONING_EFFORT_ENV]
            == "ultra"
        )

    assert benchmark.os.environ[benchmark.SITE_AI_CODEX_MODEL_ENV] == "gpt-5.6-sol"
    assert (
        benchmark.os.environ[benchmark.SITE_AI_CODEX_REASONING_EFFORT_ENV]
        == "medium"
    )


def test_configured_environment_clears_and_restores_inherited_build_timeout(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repo = Path(__file__).resolve().parents[2]
    paths = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id="timeout-env-test",
        workspace_root=str(tmp_path / "runtime"),
        output=str(tmp_path / "report.json"),
    )
    timeout_env = "WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS"
    monkeypatch.setenv(timeout_env, "75")

    with benchmark.configured_environment(
        paths,
        proxy=None,
        timeout_seconds=None,
    ):
        assert timeout_env not in benchmark.os.environ

    assert benchmark.os.environ[timeout_env] == "75"


@pytest.mark.parametrize("timeout_seconds", [0.0, float("nan"), float("inf")])
def test_configured_environment_rejects_invalid_timeout_before_mutation(
    tmp_path: Path,
    monkeypatch,
    timeout_seconds,
) -> None:
    repo = Path(__file__).resolve().parents[2]
    paths = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id="invalid-timeout-test",
        workspace_root=str(tmp_path / "runtime"),
        output=str(tmp_path / "report.json"),
    )
    monkeypatch.setenv("WEBARCHIVER_DATABASE_URL", "before")

    with pytest.raises(ValueError, match="finite number greater than zero"):
        with benchmark.configured_environment(
            paths,
            proxy=None,
            timeout_seconds=timeout_seconds,
        ):
            pass

    assert benchmark.os.environ["WEBARCHIVER_DATABASE_URL"] == "before"


def test_proxy_audit_records_endpoint_without_credentials() -> None:
    assert benchmark.proxy_audit(None) == {"configured": False}
    assert benchmark.proxy_audit("http://user:secret@127.0.0.1:10808") == {
        "configured": True,
        "scheme": "http",
        "hostname": "127.0.0.1",
        "port": 10808,
        "credentials_present": True,
    }


def test_knowledge_seed_excludes_candidate_namespace_and_symlinks(tmp_path: Path) -> None:
    repo = Path(__file__).resolve().parents[2]
    paths = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id="knowledge-seed-boundary",
        workspace_root=str(tmp_path / "runtime"),
        output=str(tmp_path / "report.json"),
    )
    approved = tmp_path / "approved"
    (approved / "candidate").mkdir(parents=True)
    (approved / "index.md").write_text("approved index", encoding="utf-8")
    (approved / "topics" / "generic.md").parent.mkdir(parents=True)
    (approved / "topics" / "generic.md").write_text("approved topic", encoding="utf-8")
    (approved / "candidate" / "old.md").write_text("private old note", encoding="utf-8")
    symlink = approved / "symlink.md"
    symlink.symlink_to(approved / "index.md")

    result = benchmark.seed_global_notes(paths, notes_path=approved)
    target = paths.scripts_root / "site_packages" / "knowledge"

    assert result["copied_files"] == 2
    assert result["excluded_candidate_files"] == 1
    assert result["excluded_symlinks"] == 1
    assert (target / "index.md").read_text(encoding="utf-8") == "approved index"
    assert (target / "topics" / "generic.md").read_text(encoding="utf-8") == "approved topic"
    assert not (target / "candidate" / "old.md").exists()
    assert not (target / "symlink.md").exists()


def test_knowledge_harvest_is_current_apex_only_and_empty_is_not_changed(tmp_path: Path) -> None:
    repo = Path(__file__).resolve().parents[2]
    paths = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id="knowledge-harvest-boundary",
        workspace_root=str(tmp_path / "runtime"),
        output=str(tmp_path / "report.json"),
    )
    knowledge = paths.scripts_root / "site_packages" / "knowledge"
    (knowledge / "index.md").parent.mkdir(parents=True)
    (knowledge / "index.md").write_text("approved index", encoding="utf-8")
    (knowledge / "candidate" / "apex-11" / "generic.md").parent.mkdir(parents=True)
    (knowledge / "candidate" / "apex-11" / "generic.md").write_text(
        "current apex note", encoding="utf-8"
    )
    (knowledge / "candidate" / "apex-22" / "other.md").parent.mkdir(parents=True)
    (knowledge / "candidate" / "apex-22" / "other.md").write_text(
        "other apex secret", encoding="utf-8"
    )
    notes_path = tmp_path / "approved"

    first = benchmark.harvest_global_notes(
        paths,
        notes_path=notes_path,
        apex_domain_id=11,
    )
    archive = notes_path.parent / "candidate" / paths.workspace_root.name
    assert first["harvested"] is True
    assert first["changed"] is True
    assert (archive / "generic.md").read_text(encoding="utf-8") == "current apex note"
    assert not (archive / "index.md").exists()
    assert not (archive / "other.md").exists()

    second = benchmark.harvest_global_notes(
        paths,
        notes_path=notes_path,
        apex_domain_id=11,
    )
    assert second["harvested"] is True
    assert second["changed"] is False

    (knowledge / "candidate" / "apex-11" / "generic.md").unlink()
    empty = benchmark.harvest_global_notes(
        paths,
        notes_path=notes_path,
        apex_domain_id=11,
    )
    assert empty["harvested"] is False
    assert empty["changed"] is False
    assert empty["reason"] == "no_candidate_knowledge"


def test_live_evaluation_uses_single_session_telemetry_for_model_visibility(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.capture.escalation import proxy_pool
    from webarchiver.site_ai import agent_reference, service

    repo = Path(__file__).resolve().parents[2]
    paths = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id="probe-harvest-report",
        workspace_root=str(tmp_path / "runtime"),
        output=str(tmp_path / "report.json"),
    )
    closed = {"db": 0, "engine": 0, "harvest": 0}
    db = SimpleNamespace(close=lambda: closed.__setitem__("db", closed["db"] + 1))
    engine = SimpleNamespace(dispose=lambda: closed.__setitem__("engine", closed["engine"] + 1))
    monkeypatch.setattr(
        benchmark,
        "prepare_workspace",
        lambda _workspace, **_kwargs: None,
    )
    monkeypatch.setattr(proxy_pool, "clear_proxy_endpoint_cache", lambda: None)
    monkeypatch.setattr(agent_reference, "build_agent_reference_tree", lambda *_args: {"files": 1})
    monkeypatch.setattr(benchmark, "notes_file_path", lambda *_args: tmp_path / "approved")
    monkeypatch.setattr(benchmark, "seed_global_notes", lambda *_args, **_kwargs: {"frozen": True})
    monkeypatch.setattr(
        benchmark,
        "create_live_seeded_session",
        lambda *_args, **_kwargs: (
            engine,
            db,
            {"apex_domain_id": 7, "apex_hostname": "example.test"},
        ),
    )
    monkeypatch.setattr(
        benchmark,
        "run_initial_passive_crawl",
        lambda *_args, **_kwargs: {"passed": True},
    )
    monkeypatch.setattr(
        benchmark,
        "run_model_mcp_visibility_probe",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("normal live evaluation must not launch a probe model session")
        ),
    )

    class RaisingService:
        def __init__(self, *, agent_generation_fn):
            assert agent_generation_fn is not None

        def request_generation_for_apex(self, _db, *, apex_hostname):
            assert apex_hostname == "example.test"
            raise RuntimeError("generation reached without a probe session")

    monkeypatch.setattr(service, "SiteAiCrawlerGenerationService", RaisingService)

    def harvest(*_args, **_kwargs):
        closed["harvest"] += 1
        return {"harvested": False, "changed": False, "reason": "no_candidate_knowledge"}

    monkeypatch.setattr(benchmark, "harvest_global_notes", harvest)
    result = benchmark.run_live_evaluation(
        paths,
        apex_hostname="example.test",
        entries=[benchmark.EvaluationPage("entry-1", "https://example.test/items", "")],
        recorder=benchmark.GenerationRecorder(),
        args=Namespace(proxy=None, passive_max_rounds=3, notes_file=None),
    )

    assert result["benchmark_error"]["error_kind"] == "RuntimeError"
    assert result["model_mcp_visibility"] == {
        "profile": "webarchiver-model-mcp-visibility-v4",
        "status": "not_observed",
        "passed": False,
        "skipped": False,
        "reason": "no_named_mcp_call_observed",
        "model_invoked": False,
        "named_tool_call_count": 0,
        "named_tool_error_count": 0,
        "named_tools": [],
        "filesystem_boundary_violation_count": 0,
        "extra_model_session_count": 0,
        "session_policy": "single_autonomous_session",
    }
    assert result["notes"]["harvest"] == {
        "harvested": False,
        "changed": False,
        "reason": "no_candidate_knowledge",
    }
    assert closed == {"db": 1, "engine": 1, "harvest": 1}


def test_live_generation_exception_reports_candidate_harvest_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.capture.escalation import proxy_pool
    from webarchiver.site_ai import agent_reference, service

    repo = Path(__file__).resolve().parents[2]
    paths = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id="generation-error-harvest-report",
        workspace_root=str(tmp_path / "runtime"),
        output=str(tmp_path / "report.json"),
    )
    closed = {"db": 0, "engine": 0, "harvest": 0}
    db = SimpleNamespace(close=lambda: closed.__setitem__("db", closed["db"] + 1))
    engine = SimpleNamespace(dispose=lambda: closed.__setitem__("engine", closed["engine"] + 1))
    monkeypatch.setattr(
        benchmark,
        "prepare_workspace",
        lambda _workspace, **_kwargs: None,
    )
    monkeypatch.setattr(proxy_pool, "clear_proxy_endpoint_cache", lambda: None)
    monkeypatch.setattr(agent_reference, "build_agent_reference_tree", lambda *_args: {"files": 1})
    monkeypatch.setattr(benchmark, "notes_file_path", lambda *_args: tmp_path / "approved")
    monkeypatch.setattr(benchmark, "seed_global_notes", lambda *_args, **_kwargs: {"frozen": True})
    monkeypatch.setattr(
        benchmark,
        "create_live_seeded_session",
        lambda *_args, **_kwargs: (
            engine,
            db,
            {"apex_domain_id": 7, "apex_hostname": "example.test"},
        ),
    )
    monkeypatch.setattr(
        benchmark,
        "run_initial_passive_crawl",
        lambda *_args, **_kwargs: {"passed": True},
    )
    monkeypatch.setattr(
        benchmark,
        "run_model_mcp_visibility_probe",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("normal live evaluation must not launch a probe model session")
        ),
    )

    class RaisingService:
        def __init__(self, *, agent_generation_fn):
            assert agent_generation_fn is not None

        def request_generation_for_apex(self, _db, *, apex_hostname):
            assert apex_hostname == "example.test"
            raise RuntimeError("generation failed after candidate notes")

    monkeypatch.setattr(service, "SiteAiCrawlerGenerationService", RaisingService)

    def harvest(*_args, **_kwargs):
        closed["harvest"] += 1
        return {
            "harvested": True,
            "changed": True,
            "target": str(tmp_path / "candidate"),
            "approved_unchanged": True,
        }

    monkeypatch.setattr(benchmark, "harvest_global_notes", harvest)
    result = benchmark.run_live_evaluation(
        paths,
        apex_hostname="example.test",
        entries=[benchmark.EvaluationPage("entry-1", "https://example.test/items", "")],
        recorder=benchmark.GenerationRecorder(),
        args=Namespace(proxy=None, passive_max_rounds=3, notes_file=None),
    )

    assert result["status"] == "failed"
    assert result["benchmark_error"]["error_kind"] == "RuntimeError"
    assert result["notes"] == {
        "seed": {"frozen": True},
        "harvest": {
            "harvested": True,
            "changed": True,
            "target": str(tmp_path / "candidate"),
            "approved_unchanged": True,
        },
    }
    assert result["model_mcp_visibility"]["status"] == "not_observed"
    assert result["model_mcp_visibility"]["passed"] is False
    assert result["model_mcp_visibility"]["extra_model_session_count"] == 0
    assert result["model_mcp_visibility"]["session_policy"] == "single_autonomous_session"
    assert closed == {"db": 1, "engine": 1, "harvest": 1}


def test_model_mcp_visibility_is_proven_by_the_production_turn_telemetry() -> None:
    recorder = benchmark.GenerationRecorder()
    recorder.model_invoked = True
    recorder.result = {
        "agent": {
            "tool_name_counts": {
                "mcp__webarchiver__inspect_apex_evidence": 1,
                "mcp__webarchiver__list_fetch_routes": 1,
            },
            "tool_error_name_counts": {
                "mcp__webarchiver__list_fetch_routes": 1,
            },
            "filesystem_boundary_violation_count": 0,
        }
    }

    visibility = benchmark.model_mcp_visibility_from_generation(recorder)

    assert visibility["status"] == "observed"
    assert visibility["passed"] is True
    assert visibility["named_tool_call_count"] == 2
    assert visibility["named_tool_error_count"] == 1
    assert visibility["named_tools"] == [
        "inspect_apex_evidence",
        "list_fetch_routes",
    ]
    assert visibility["extra_model_session_count"] == 0


def test_model_mcp_visibility_probe_requires_one_successful_live_route_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import agent_codex

    repo = Path(__file__).resolve().parents[2]
    paths = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id="mcp-model-probe",
        workspace_root=str(tmp_path / "runtime"),
        output=str(tmp_path / "report.json"),
    )
    paths.agent_reference_root.mkdir(parents=True)
    monkeypatch.setattr(
        agent_codex,
        "codex_agent_turn",
        lambda **_kwargs: SimpleNamespace(
            envelope=SimpleNamespace(reason="route tool visible"),
            metrics={
                "tool_call_count": 1,
                "tool_name_counts": {
                    "mcp__webarchiver__list_fetch_routes": 1,
                },
                "tool_error_name_counts": {},
                "usage": {"output_tokens": 3},
            },
        ),
    )

    result = benchmark.run_model_mcp_visibility_probe(
        paths,
        apex_domain_id=1,
        apex_hostname="example.test",
    )

    assert result["status"] == "ok"
    assert result["passed"] is True
    assert result["successful_tool_calls"] == 1
    assert result["model_invoked"] is True


def test_model_mcp_visibility_probe_does_not_fresh_retry_after_response_without_tool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import agent_codex

    repo = Path(__file__).resolve().parents[2]
    paths = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id="mcp-model-probe-retry",
        workspace_root=str(tmp_path / "runtime"),
        output=str(tmp_path / "report.json"),
    )
    paths.agent_reference_root.mkdir(parents=True)
    calls: list[dict[str, object]] = []

    def fake_turn(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            envelope=SimpleNamespace(reason="true"),
            metrics={
                "event_type_counts": {"turn.started": 1, "turn.completed": 1},
                "completed_item_count": 1,
                "tool_call_count": 0,
                "tool_name_counts": {},
                "tool_error_name_counts": {},
                "usage": {"output_tokens": 4},
            },
        )

    monkeypatch.setattr(agent_codex, "codex_agent_turn", fake_turn)

    result = benchmark.run_model_mcp_visibility_probe(
        paths,
        apex_domain_id=1,
        apex_hostname="example.test",
    )

    assert result["status"] == "failed"
    assert result["passed"] is False
    assert result["probe_attempt_count"] == 1
    assert result["failure_kind"] == "response_without_tool_call"
    assert result["successful_tool_calls"] == 0
    assert result["tool_call_count"] == 0
    assert result["gate_evidence"] == "none"
    assert len(calls) == 1
    assert calls[0]["resume_session"] is None
    assert "After the required brief commentary update" in calls[0]["prompt"]
    assert "first tool action must be one real invocation" in calls[0]["prompt"]
    assert "do not emit the final envelope" in calls[0]["prompt"]
    assert result["probe_attempts"][0]["tool_call_count"] == 0
    assert "retry_attempted" not in result


def test_model_mcp_visibility_probe_does_not_accept_text_claims(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import agent_codex

    repo = Path(__file__).resolve().parents[2]
    paths = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id="mcp-model-probe-text-only",
        workspace_root=str(tmp_path / "runtime"),
        output=str(tmp_path / "report.json"),
    )
    paths.agent_reference_root.mkdir(parents=True)
    calls = 0

    def text_only_turn(**_kwargs):
        nonlocal calls
        calls += 1
        return SimpleNamespace(
            envelope=SimpleNamespace(reason="success, I called the route tool"),
            metrics={
                "event_type_counts": {"turn.started": 1, "turn.completed": 1},
                "completed_item_count": 1,
                "tool_call_count": 0,
                "tool_name_counts": {},
                "tool_error_name_counts": {},
                "usage": {"output_tokens": 5},
            },
        )

    monkeypatch.setattr(agent_codex, "codex_agent_turn", text_only_turn)

    result = benchmark.run_model_mcp_visibility_probe(
        paths,
        apex_domain_id=1,
        apex_hostname="example.test",
    )

    assert calls == 1
    assert result["status"] == "failed"
    assert result["passed"] is False
    assert result["failure_kind"] == "response_without_tool_call"
    assert result["successful_tool_calls"] == 0
    assert result["tool_call_count"] == 0
    assert result["gate_evidence"] == "none"
    assert result["text_claims_satisfy_gate"] is False
    assert "retry_attempted" not in result


def test_model_mcp_visibility_probe_rejects_missing_or_failed_tool_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import agent_codex

    repo = Path(__file__).resolve().parents[2]
    paths = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id="mcp-model-probe-failed",
        workspace_root=str(tmp_path / "runtime"),
        output=str(tmp_path / "report.json"),
    )
    paths.agent_reference_root.mkdir(parents=True)
    monkeypatch.setattr(
        agent_codex,
        "codex_agent_turn",
        lambda **_kwargs: SimpleNamespace(
            envelope=SimpleNamespace(reason="tool unavailable"),
            metrics={
                "tool_call_count": 1,
                "tool_name_counts": {"list_fetch_routes": 1},
                "tool_error_name_counts": {"list_fetch_routes": 1},
                "usage": {"output_tokens": 3},
            },
        ),
    )

    result = benchmark.run_model_mcp_visibility_probe(
        paths,
        apex_domain_id=1,
        apex_hostname="example.test",
    )

    assert result["status"] == "failed"
    assert result["passed"] is False
    assert result["successful_tool_calls"] == 0
    assert result["failure_kind"] == "expected_tool_call_failed"
    assert result["probe_attempt_count"] == 1
    assert "retry_attempted" not in result


def test_model_mcp_visibility_probe_distinguishes_dispatched_zero_progress_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import agent_codex

    repo = Path(__file__).resolve().parents[2]
    paths = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id="mcp-model-probe-timeout",
        workspace_root=str(tmp_path / "runtime"),
        output=str(tmp_path / "report.json"),
    )
    paths.agent_reference_root.mkdir(parents=True)
    metrics = {
        "timed_out": True,
        "event_count": 2,
        "event_type_counts": {"thread.started": 1, "turn.started": 1},
        "completed_item_count": 0,
        "tool_call_count": 0,
        "usage": {"total_tokens": 0},
        "attempts": [
            {
                "kind": "resume",
                "timed_out": True,
                "event_type_counts": {"thread.started": 1, "turn.started": 1},
                "tool_call_count": 0,
                "usage": {"total_tokens": 0},
            }
        ],
    }

    def timeout(**_kwargs):
        raise agent_codex.CodexAgentTurnError(
            "codex agent turn timed out after 600s",
            metrics=metrics,
            timed_out=True,
        )

    monkeypatch.setattr(agent_codex, "codex_agent_turn", timeout)

    result = benchmark.run_model_mcp_visibility_probe(
        paths,
        apex_domain_id=1,
        apex_hostname="example.test",
    )

    assert result["status"] == "failed"
    assert result["model_invoked"] is True
    assert result["request_started"] is True
    assert result["response_observed"] is False
    assert result["zero_progress_timeout"] is True
    assert result["failure_kind"] == "provider_zero_progress_timeout"
    assert result["probe_attempt_count"] == 1
    assert "retry_attempted" not in result


def test_initial_passive_crawl_retries_in_a_new_sweep_round(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.application import archive_service, frontier
    from webarchiver.db.session import Base, build_session_factory
    from webarchiver.storage.shared import get_or_create_url

    engine, factory = build_session_factory(
        f"sqlite+pysqlite:///{tmp_path / 'passive.sqlite3'}"
    )
    Base.metadata.create_all(engine)
    db = factory()

    urls = [
        "https://example.test/标签/マリア",
        "https://example.test/two",
        "https://example.test/three",
    ]
    rows = [get_or_create_url(db, url) for url in urls]
    db.commit()
    outcomes = [
        {"url_id": rows[0].id, "url": urls[0], "status": "failed"},
        {
            "url_id": rows[1].id,
            "url": urls[1],
            "status": "captured",
            "capture_id": 102,
        },
        {
            "url_id": rows[2].id,
            "url": urls[2],
            "status": "captured",
            "capture_id": 103,
        },
        None,
        {
            "url_id": rows[0].id,
            "url": urls[0],
            "status": "rate_limited",
            "retry_after_seconds": 2.5,
            "sent_count": 0,
        },
        {
            "url_id": rows[0].id,
            "url": urls[0],
            "status": "capture_deferred",
            "retry_after_seconds": 1.5,
        },
        {
            "url_id": rows[0].id,
            "url": urls[0],
            "status": "captured",
            "capture_id": 101,
        },
    ]
    waits: list[float] = []
    exclusions: list[set[int]] = []

    class FakeRunner:
        def __init__(self, **_kwargs):
            self.cleared = False

        def clear_runtime_frontier_queue(self):
            self.cleared = True

        def flush(self, _db):
            return 0

    class FakeService:
        def __init__(self, *, frontier_runner, site_ai_generation_policy):
            self.frontier_runner = frontier_runner
            self.site_ai_generation_policy = site_ai_generation_policy

        def run_next_frontier(self, _db, *, discover, exclude_url_ids=None):
            assert discover is False
            exclusions.append(set(exclude_url_ids or ()))
            return outcomes.pop(0)

    monkeypatch.setattr(frontier, "FrontierRunner", FakeRunner)
    monkeypatch.setattr(archive_service, "ArchiveService", FakeService)
    monkeypatch.setattr(benchmark.time, "sleep", waits.append)

    try:
        result = benchmark.run_initial_passive_crawl(
            db,
            entry_urls=urls,
            max_rounds=2,
        )

        assert result["passed"] is True
        assert result["success_count"] == 3
        assert result["passive_entry_capture_ids"] == [101, 102, 103]
        assert result["attempt_counts"] == {
            str(rows[0].id): 2,
            str(rows[1].id): 1,
            str(rows[2].id): 1,
        }
        assert result["deferral_counts"] == {
            str(rows[0].id): 2,
            str(rows[1].id): 0,
            str(rows[2].id): 0,
        }
        assert waits == [2.5, 1.5]
        assert result["rate_limit_wait_seconds"] == 2.5
        assert result["capture_deferred_wait_seconds"] == 1.5
        assert result["total_wait_seconds"] == 4.0
        assert result["wait_budget_exhausted"] is False
        assert exclusions == [
            set(),
            set(),
            {rows[1].id},
            {rows[1].id, rows[2].id},
            {rows[1].id, rows[2].id},
            {rows[1].id, rows[2].id},
            {rows[1].id, rows[2].id},
        ]
    finally:
        db.close()
        engine.dispose()
        benchmark._clear_codebook_caches()


def test_initial_passive_crawl_allows_bounded_empty_rollover_polls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.application import archive_service, frontier
    from webarchiver.db.session import Base, build_session_factory
    from webarchiver.storage.shared import get_or_create_url

    engine, factory = build_session_factory(
        f"sqlite+pysqlite:///{tmp_path / 'passive-rollovers.sqlite3'}"
    )
    Base.metadata.create_all(engine)
    db = factory()
    url = "https://example.test/one"
    row = get_or_create_url(db, url)
    db.commit()
    outcomes = [
        {"url_id": row.id, "url": url, "status": "failed"},
        *([None] * 8),
        {
            "url_id": row.id,
            "url": url,
            "status": "captured",
            "capture_id": 101,
        },
    ]

    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def clear_runtime_frontier_queue(self):
            pass

        def flush(self, _db):
            return 0

    class FakeService:
        def __init__(self, *, frontier_runner, site_ai_generation_policy):
            self.frontier_runner = frontier_runner
            self.site_ai_generation_policy = site_ai_generation_policy

        def run_next_frontier(self, _db, *, discover, exclude_url_ids=None):
            assert discover is False
            return outcomes.pop(0)

    monkeypatch.setattr(frontier, "FrontierRunner", FakeRunner)
    monkeypatch.setattr(archive_service, "ArchiveService", FakeService)

    try:
        result = benchmark.run_initial_passive_crawl(
            db,
            entry_urls=[url],
            max_rounds=2,
        )

        assert result["passed"] is True
        assert result["attempt_counts"] == {str(row.id): 2}
        assert result["poll_count"] == 10
        assert result["poll_budget"] == 32
        assert outcomes == []
    finally:
        db.close()
        engine.dispose()
        benchmark._clear_codebook_caches()


def test_initial_passive_crawl_stops_when_deferral_exceeds_wait_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.application import archive_service, frontier
    from webarchiver.db.session import Base, build_session_factory
    from webarchiver.storage.shared import get_or_create_url

    engine, factory = build_session_factory(
        f"sqlite+pysqlite:///{tmp_path / 'passive-wait-budget.sqlite3'}"
    )
    Base.metadata.create_all(engine)
    db = factory()
    url = "https://example.test/one"
    row = get_or_create_url(db, url)
    db.commit()
    outcomes = [
        {
            "url_id": row.id,
            "url": url,
            "status": "capture_deferred",
            "retry_after_seconds": 31.0,
        },
        {
            "url_id": row.id,
            "url": url,
            "status": "captured",
            "capture_id": 101,
        },
    ]
    waits: list[float] = []

    class FakeRunner:
        def __init__(self, **_kwargs):
            pass

        def clear_runtime_frontier_queue(self):
            pass

        def flush(self, _db):
            return 0

    class FakeService:
        def __init__(self, *, frontier_runner, site_ai_generation_policy):
            self.frontier_runner = frontier_runner
            self.site_ai_generation_policy = site_ai_generation_policy

        def run_next_frontier(self, _db, *, discover, exclude_url_ids=None):
            assert discover is False
            return outcomes.pop(0)

    monkeypatch.setattr(frontier, "FrontierRunner", FakeRunner)
    monkeypatch.setattr(archive_service, "ArchiveService", FakeService)
    monkeypatch.setattr(benchmark.time, "sleep", waits.append)

    try:
        result = benchmark.run_initial_passive_crawl(
            db,
            entry_urls=[url],
            max_rounds=2,
            max_wait_seconds=30.0,
        )

        assert result["passed"] is False
        assert result["attempt_counts"] == {str(row.id): 0}
        assert result["deferral_counts"] == {str(row.id): 1}
        assert result["wait_budget_exhausted"] is True
        assert result["total_wait_seconds"] == 0.0
        assert waits == []
        assert len(outcomes) == 1
    finally:
        db.close()
        engine.dispose()
        benchmark._clear_codebook_caches()


def test_preflight_records_model_fallback_and_prompt_disclosure_versions(tmp_path: Path, monkeypatch) -> None:
    from webarchiver.ai import cli_runtime
    from webarchiver.site_ai import preflight as site_ai_preflight

    repo = Path(__file__).resolve().parents[2]
    paths = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id="model-preflight-test",
        workspace_root=str(tmp_path / "runtime"),
        output=str(tmp_path / "report.json"),
    )
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setenv(benchmark.SITE_AI_CODEX_MODEL_ENV, "gpt-5.6-terra")
    monkeypatch.setenv(benchmark.SITE_AI_CODEX_REASONING_EFFORT_ENV, "high")
    monkeypatch.delenv("WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS", raising=False)
    monkeypatch.setattr(site_ai_preflight, "build_site_ai_agent_preflight", lambda: {"status": "ready"})
    monkeypatch.setattr(cli_runtime, "codex_config_overrides", lambda: [])
    monkeypatch.setattr(benchmark.shutil, "which", lambda _name: "/usr/bin/codex")
    monkeypatch.setattr(benchmark, "_command_version", lambda _argv: "codex-test")
    monkeypatch.setattr(benchmark, "_codex_config_fingerprint", lambda: {"sha256": "config"})
    monkeypatch.setattr(benchmark, "_git_fingerprint", lambda _root: {"commit": "test"})
    monkeypatch.setattr(
        benchmark,
        "probe_mcp_stdio",
        lambda **_kwargs: {"profile": "test", "status": "ok", "phases": []},
    )

    result = benchmark.build_evaluation_preflight(
        paths,
        fixture_manifest={"visible_page_count": 1, "page_ids_disjoint": True},
    )

    assert result["status"] == "ready"
    assert result["checks"]["build_timeout_valid"] is True
    assert result["build"]["timeout_seconds"] is None
    assert result["checks"]["stream_budget_ready"] is True
    assert result["build"]["stream_budget"] == {
        "profile": "webarchiver-codex-stream-budget-v1",
        "status": "configured",
        "configured": True,
        "limits": {
            "completed_tool_calls": 160,
            "cumulative_total_tokens": 12_000_000,
            "uncached_input_plus_output_tokens": 1_000_000,
        },
        "selection_sources": {
            "completed_tool_calls": "default",
            "cumulative_total_tokens": "default",
            "uncached_input_plus_output_tokens": "default",
        },
        "invalid_fields": [],
    }
    assert result["model"]["model"] == "gpt-5.6-terra"
    assert result["model"]["reasoning_effort"] == "high"
    assert result["model"]["reasoning_effort_selection_source"] == "environment"
    assert result["model"]["reasoning_fixed_by_production_code"] is False
    assert result["model"]["reasoning_effort_fixed_for_run"] is True
    assert result["model"]["automatic_reasoning_effort_switch"] is False
    assert result["checks"]["selected_reasoning_effort_allowed"] is True
    assert result["checks"]["explicit_reasoning_effort_fallback_only"] is True
    assert result["model"]["reasoning_effort_policy"] == {
        "mode": "explicit_new_run_only",
        "fixed_for_run": True,
        "automatic_retry": False,
        "allowed_alternatives": ["xhigh", "max", "ultra"],
    }
    assert result["checks"]["unified_exec_enabled"] is True
    assert result["model"]["unified_exec_enabled"] is True
    assert result["model"]["mcp_tool_transport"] == "unified_exec"
    assert result["model"]["fallback_policy"] == {
        "mode": "explicit_new_run_only",
        "automatic_retry": False,
        "allowed_alternatives": ["gpt-5.6-sol"],
    }
    assert result["prompt"] == benchmark.prompt_disclosure_fingerprint()
    assert result["prompt"]["profile"] == benchmark.PROMPT_PROFILE
    assert result["prompt"]["workflow"] == "autonomous_build"
    assert len(result["prompt"]["build_sha256"]) == 64
    assert result["prompt"]["build_bytes"] == len(
        benchmark.AUTONOMOUS_BUILD_PROMPT.encode("utf-8")
    )
    assert len(result["prompt"]["build_control_schema_sha256"]) == 64
    assert result["prompt"]["generation_guide_version"] == benchmark.GENERATION_GUIDE_VERSION
    assert result["prompt"]["generation_guide_content_bytes"] > 0
    assert len(result["prompt"]["generation_guide_content_sha256"]) == 64

    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS", "nan")
    invalid_timeout = benchmark.build_evaluation_preflight(
        paths,
        fixture_manifest={"visible_page_count": 1, "page_ids_disjoint": True},
    )
    assert invalid_timeout["status"] == "not_ready"
    assert invalid_timeout["checks"]["build_timeout_valid"] is False
    monkeypatch.delenv("WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS")

    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS",
        "0",
    )
    invalid_budget = benchmark.build_evaluation_preflight(
        paths,
        fixture_manifest={"visible_page_count": 1, "page_ids_disjoint": True},
    )
    assert invalid_budget["status"] == "not_ready"
    assert invalid_budget["checks"]["stream_budget_ready"] is False
    assert invalid_budget["build"]["stream_budget"]["invalid_fields"] == [
        "completed_tool_calls"
    ]
    monkeypatch.delenv("WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS")

    monkeypatch.setenv(benchmark.SITE_AI_CODEX_MODEL_ENV, "gpt-5.6-unknown")
    invalid = benchmark.build_evaluation_preflight(
        paths,
        fixture_manifest={"visible_page_count": 1, "page_ids_disjoint": True},
    )
    assert invalid["status"] == "not_ready"
    assert invalid["checks"]["selected_model_allowed"] is False
    assert invalid["model"]["selection_valid"] is False

    monkeypatch.setenv(benchmark.SITE_AI_CODEX_MODEL_ENV, "gpt-5.6-luna")
    monkeypatch.setenv(benchmark.SITE_AI_CODEX_REASONING_EFFORT_ENV, "extreme")
    invalid_effort = benchmark.build_evaluation_preflight(
        paths,
        fixture_manifest={"visible_page_count": 1, "page_ids_disjoint": True},
    )
    assert invalid_effort["status"] == "not_ready"
    assert invalid_effort["checks"]["selected_reasoning_effort_allowed"] is False
    assert invalid_effort["model"]["reasoning_effort_selection_valid"] is False

    monkeypatch.setenv(benchmark.SITE_AI_CODEX_REASONING_EFFORT_ENV, "ultra")
    luna_ultra = benchmark.build_evaluation_preflight(
        paths,
        fixture_manifest={"visible_page_count": 1, "page_ids_disjoint": True},
    )
    assert luna_ultra["status"] == "not_ready"
    assert luna_ultra["checks"]["selected_reasoning_effort_allowed"] is False
    assert "ultra" not in luna_ultra["model"]["allowed_reasoning_efforts"]

    monkeypatch.setenv(benchmark.SITE_AI_CODEX_MODEL_ENV, "gpt-5.6-terra")
    terra_ultra = benchmark.build_evaluation_preflight(
        paths,
        fixture_manifest={"visible_page_count": 1, "page_ids_disjoint": True},
    )
    assert terra_ultra["status"] == "ready"
    assert terra_ultra["checks"]["selected_reasoning_effort_allowed"] is True
    assert terra_ultra["model"]["reasoning_effort"] == "ultra"


def test_preflight_mode_never_calls_real_evaluation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = Path(__file__).resolve().parents[2]
    paths = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id="preflight-test",
        workspace_root=str(tmp_path / "runtime"),
        output=str(tmp_path / "report.json"),
    )
    monkeypatch.setattr(
        benchmark,
        "build_evaluation_preflight",
        lambda *args, **kwargs: {"status": "ready", "checks": {}},
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("real evaluation must not run in default preflight mode")

    monkeypatch.setattr(benchmark, "run_real_evaluation", forbidden)
    report = benchmark.run_benchmark(_args(), paths=paths, started_at=datetime.now(UTC))

    assert report["status"] == "ready"
    assert report["mode"] == "preflight"
    assert report["requested_real_llm"] is False
    assert report["uses_real_llm"] is False
    assert report["configuration"]["evaluation_id"] == "preflight-test"
    assert not paths.workspace_root.exists()


def test_atomic_report_replaces_target_without_leaving_temporary_file(tmp_path: Path) -> None:
    output = tmp_path / "reports" / "result.json"
    benchmark.write_json_atomic(output, {"status": "first"})
    benchmark.write_json_atomic(output, {"status": "second"})

    assert json.loads(output.read_text(encoding="utf-8")) == {"status": "second"}
    assert output.stat().st_mode & 0o777 == 0o600
    assert list(output.parent.glob("*.tmp")) == []


def test_main_harness_exception_does_not_falsely_claim_no_model_invocation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = tmp_path / "failed.json"
    monkeypatch.setattr(
        benchmark,
        "run_benchmark",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("harness failed")),
    )

    exit_code = benchmark.main(["--run", "--output", str(output)])
    report = json.loads(output.read_text(encoding="utf-8"))

    assert exit_code == 1
    assert report["requested_real_llm"] is True
    assert report["uses_real_llm"] is None
    assert report["model_invocation_status"] == "unknown_after_harness_exception"


def test_prepare_workspace_removes_expected_zero_byte_preflight_database(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "runtime"
    database = workspace / "evaluation.sqlite3"
    workspace.mkdir()
    database.touch()

    benchmark.prepare_workspace(
        workspace,
        disposable_empty_files=(database,),
    )

    assert workspace.is_dir()
    assert list(workspace.iterdir()) == []


@pytest.mark.parametrize("residue_kind", ["nonempty", "symlink", "unexpected"])
def test_prepare_workspace_rejects_unsafe_or_unexpected_preflight_residue(
    tmp_path: Path,
    residue_kind: str,
) -> None:
    workspace = tmp_path / "runtime"
    database = workspace / "evaluation.sqlite3"
    workspace.mkdir()
    if residue_kind == "nonempty":
        database.write_bytes(b"not disposable")
    elif residue_kind == "symlink":
        outside = tmp_path / "outside.sqlite3"
        outside.touch()
        database.symlink_to(outside)
    else:
        (workspace / "unexpected.txt").touch()

    with pytest.raises(FileExistsError):
        benchmark.prepare_workspace(
            workspace,
            disposable_empty_files=(database,),
        )

    assert workspace.exists()


def test_seed_uses_file_sqlite_and_real_local_artifact_storage(tmp_path: Path) -> None:
    repo = Path(__file__).resolve().parents[2]
    paths = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id="seed-test",
        workspace_root=str(tmp_path / "runtime"),
        output=str(tmp_path / "report.json"),
    )
    visible = benchmark.synthetic_pages()[:2]
    benchmark.prepare_workspace(paths.workspace_root)

    with benchmark.configured_environment(paths, proxy=None, timeout_seconds=None):
        engine, db, seed = benchmark.create_seeded_session(
            paths,
            apex_hostname="example.test",
            pages=visible,
        )
        try:
            from webarchiver.db.models import (
                Artifact,
                GetCapture,
                GetUrl,
            )
            from webarchiver.storage.factory import build_artifact_storage

            assert db.query(GetUrl).count() == 2
            assert db.query(GetCapture).count() == 2
            assert db.query(Artifact).count() == 2
            first = seed["captures"][0]
            assert build_artifact_storage().get_bytes(first["artifact_key"]) == visible[0].html.encode("utf-8")
            assert paths.database_path.is_file()
            assert any(paths.artifact_root.rglob("*.pack"))
        finally:
            db.close()
            engine.dispose()
            benchmark._clear_codebook_caches()


def test_live_seed_copies_isolated_script_runtime_proxy_and_apex_subject(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = Path(__file__).resolve().parents[2]
    paths = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id="live-seed-runtime-test",
        workspace_root=str(tmp_path / "runtime"),
        output=str(tmp_path / "report.json"),
    )
    monkeypatch.setitem(
        benchmark.SUBJECT_TERMS_BY_APEX,
        "example.test",
        "mapped topic",
    )
    entries = tuple(
        benchmark.EvaluationPage(f"entry-{index}", url, "")
        for index, url in enumerate(
            (
                "https://example.test/one",
                "https://example.test/two",
                "https://example.test/three",
            ),
            start=1,
        )
    )
    benchmark.prepare_workspace(paths.workspace_root)

    with benchmark.configured_environment(
        paths,
        proxy="http://127.0.0.1:10808",
        timeout_seconds=None,
        live={},
    ):
        engine, db, seed = benchmark.create_live_seeded_session(
            paths,
            apex_hostname="example.test",
            entries=entries,
            proxy="http://127.0.0.1:10808",
        )
        try:
            from webarchiver.db.models import ApexDomain, CrawlerScript, ProxyEndpoint

            script = db.query(CrawlerScript).filter(CrawlerScript.id == 0).one()
            assert Path(script.script_path).is_relative_to(paths.scripts_root)
            assert (paths.scripts_root / "system" / "script_base.py").is_file()
            from webarchiver.script_runtime.loader import load_script_module

            assert load_script_module(script.script_path).capture_url is not None
            assert db.query(ProxyEndpoint).count() == 1
            assert seed["proxy_pool_seeded"] is True
            apex = db.query(ApexDomain).filter(ApexDomain.apex_hostname == "example.test").one()
            assert apex.notes_json == {
                "site_ai_subject_term": "mapped topic",
                "site_ai_entry_urls": [entry.url for entry in entries],
            }
            assert seed["subject_term"] == "mapped topic"
        finally:
            db.close()
            engine.dispose()
            benchmark._clear_codebook_caches()


def test_generated_package_evaluation_checks_assert_round_trip_and_gold_fields(tmp_path: Path) -> None:
    from webarchiver.site_ai.codec_governance import prepare_codec_template
    from webarchiver.site_ai.template_tree.codec import to_codec_html
    from webarchiver.site_ai.template_tree.model import Hole, Template

    package = tmp_path / "package"
    package.mkdir()
    script = package / "0.py"
    script.write_text("# evaluation route target\n", encoding="utf-8")
    router = package / "router.py"
    router.write_text(
        "from urllib.parse import urlparse\n\n"
        "def route_url(url):\n"
        "    parsed = urlparse(url)\n"
        "    return '0.py' if parsed.hostname == 'example.test' and parsed.path.startswith('/a/') else ''\n",
        encoding="utf-8",
    )
    template = prepare_codec_template(
        Template(
            page_type="article",
            sample_count=2,
            parts=["<main><h1>", Hole("title"), "</h1><p>", Hole("body"), "</p></main>"],
        ),
        apex_hostname="example.test",
    )
    (package / "0.codec.html").write_text(to_codec_html(template), encoding="utf-8")
    visible = (
        benchmark.EvaluationPage(
            "1",
            "https://example.test/a/1",
            "<main><h1>First</h1><p>Visible body</p></main>",
            {"title": ("First",), "body": ("Visible body",)},
        ),
    )
    holdout = (
        benchmark.EvaluationPage(
            "2",
            "https://example.test/a/2",
            "<main><h1>Second</h1><p>Holdout body</p></main>",
            {"title": ("Second",), "body": ("Holdout body",)},
        ),
    )
    service_result = {
        "status": "staging",
        "script_folder": {
            "folder_path": str(package),
            "router_path": str(router),
            "route_scripts": [
                {
                    "script_path": str(script),
                    "codec_relative_path": "0.codec.html",
                }
            ],
        },
    }

    result = benchmark.evaluate_generated_package(
        service_result,
        visible=visible,
        holdout=holdout,
        apex_hostname="example.test",
    )

    assert result["status"] == "ok"
    assert result["visible"]["hard_gate_passed"] is True
    assert result["holdout"]["hard_gate_passed"] is True
    assert result["field_metrics"]["holdout"]["micro_f1"] == 1.0
    assert result["field_quality_gate"]["visible"]["passed"] is True
    assert result["field_quality_gate"]["holdout"]["passed"] is True
    assert result["route_specificity"]["passed"] is True
    assert result["route_stability"]["passed"] is True
    assert result["expansion_ready"] is True
    assert result["codec_metrics"][0]["fixed_point"] is True
    assert result["codec_quality_gate"] == {
        "policy": "all_materialized_codecs_are_canonical_and_governance_stable",
        "codec_count": 1,
        "fixed_point_count": 1,
        "fixed_point_rate": 1.0,
        "governance_unchanged_count": 1,
        "governance_unchanged_rate": 1.0,
        "stored_hole_count": 2,
        "derived_hole_count": 0,
        "identity_derive_hole_count": 0,
        "passed": True,
    }


def test_route_specificity_rejects_broad_same_apex_router() -> None:
    visible = (
        benchmark.EvaluationPage(
            "1",
            "https://example.test/articles/1",
            "<main/>",
        ),
    )

    broad = benchmark.route_specificity_summary(
        {"route_url": lambda url: "0.py" if "example.test" in url else ""},
        visible=visible,
        apex_hostname="example.test",
    )
    narrow = benchmark.route_specificity_summary(
        {
            "route_url": lambda url: (
                "0.py"
                if benchmark.urlsplit(url).hostname == "example.test"
                and benchmark.urlsplit(url).path.startswith("/articles/")
                else ""
            )
        },
        visible=visible,
        apex_hostname="example.test",
    )

    assert broad["passed"] is False
    assert broad["empty_route_count"] == 1
    assert narrow["passed"] is True


def test_route_stability_requires_query_and_fragment_invariance() -> None:
    visible = (
        benchmark.EvaluationPage(
            "1",
            "https://example.test/articles/1",
            "<main/>",
        ),
    )
    stable = benchmark.route_stability_summary(
        {
            "route_url": lambda url: (
                "0.py"
                if benchmark.urlsplit(url).hostname == "example.test"
                and benchmark.urlsplit(url).path.startswith("/articles/")
                else ""
            )
        },
        visible=visible,
    )
    strict = benchmark.route_stability_summary(
        {
            "route_url": lambda url: (
                "0.py"
                if benchmark.urlsplit(url).hostname == "example.test"
                and benchmark.urlsplit(url).path.startswith("/articles/")
                and not benchmark.urlsplit(url).query
                and not benchmark.urlsplit(url).fragment
                else ""
            )
        },
        visible=visible,
    )

    assert stable["passed"] is True
    assert strict["passed"] is False
    assert strict["matched_count"] == 0


def test_canonical_codec_gate_rejects_non_fixed_or_governance_rewritten_codec() -> None:
    metrics = [
        {
            "fixed_point": False,
            "governance_passed": True,
            "governance_changed_source": False,
            "stored_hole_count": 3,
            "derived_hole_count": 2,
            "identity_derive_hole_count": 2,
        },
        {
            "fixed_point": True,
            "governance_passed": True,
            "governance_changed_source": True,
            "stored_hole_count": 4,
            "derived_hole_count": 1,
            "identity_derive_hole_count": 0,
        },
    ]

    gate = benchmark.canonical_codec_gate(metrics)

    assert gate["fixed_point_rate"] == 0.5
    assert gate["governance_unchanged_rate"] == 0.5
    assert gate["stored_hole_count"] == 7
    assert gate["derived_hole_count"] == 3
    assert gate["identity_derive_hole_count"] == 2
    assert gate["passed"] is False


def test_strict_gold_field_gate_separates_structural_success_from_field_quality() -> None:
    metrics = {
        "visible": {
            "micro_precision": 1.0,
            "micro_recall": 0.5,
            "mapped_attribute_rate": 1.0,
        },
        "holdout": {
            "micro_precision": 1.0,
            "micro_recall": 1.0,
            "mapped_attribute_rate": 1.0,
        },
    }

    assert benchmark.strict_gold_field_gate(metrics, split="visible") == {
        "evaluated": True,
        "policy": "exact_visible_gold",
        "micro_precision": 1.0,
        "micro_recall": 0.5,
        "mapped_attribute_rate": 1.0,
        "required": 1.0,
        "passed": False,
    }
    assert benchmark.strict_gold_field_gate(metrics, split="holdout")["passed"] is True
    assert benchmark.strict_gold_field_gate(None, split="visible") == {
        "evaluated": False,
        "passed": True,
        "policy": "no_gold_fields",
    }


def test_baseline_comparison_reports_numeric_deltas(tmp_path: Path) -> None:
    baseline = {
        "run": {
            "agent_generation": {
                "agent": {
                    "autonomous_build": True,
                    "elapsed_seconds": 10.0,
                    "tool_call_count": 4,
                    "usage": {"total_tokens": 100},
                    "validation_revisions": 1,
                }
            },
            "workflow_metrics": {
                "validation_failure_count": 2,
                "llm_induction_attempt_count": 1,
            },
            "deterministic_evaluation": {
                "visible": {"assert_ok_rate": 1.0, "round_trip_ok_rate": 1.0},
                "holdout": {"assert_ok_rate": 0.5, "round_trip_ok_rate": 0.5},
                "field_metrics": {
                    "holdout": {
                        "micro_f1": 0.8,
                        "gold_unmapped_value_rate": 0.4,
                        "cross_field_duplicate_value_rate": 0.1,
                        "overcapture_candidate_count": 3,
                    }
                },
            },
        }
    }
    current = {
        "run": {
            "agent_generation": {
                "agent": {
                    "autonomous_build": True,
                    "elapsed_seconds": 8.0,
                    "tool_call_count": 3,
                    "usage": {"total_tokens": 80},
                    "validation_revisions": 0,
                }
            },
            "workflow_metrics": {
                "validation_failure_count": 1,
                "llm_induction_attempt_count": 0,
            },
            "deterministic_evaluation": {
                "visible": {"assert_ok_rate": 1.0, "round_trip_ok_rate": 1.0},
                "holdout": {"assert_ok_rate": 1.0, "round_trip_ok_rate": 1.0},
                "field_metrics": {
                    "holdout": {
                        "micro_f1": 0.9,
                        "gold_unmapped_value_rate": 0.2,
                        "cross_field_duplicate_value_rate": 0.25,
                        "overcapture_candidate_count": 1,
                    }
                },
            },
        }
    }
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps(baseline), encoding="utf-8")

    comparison = benchmark.compare_with_baseline(current, path)

    assert comparison["metrics"]["total_tokens"]["delta"] == -20
    assert comparison["metrics"]["holdout_assert_ok_rate"]["delta"] == 0.5
    assert comparison["metrics"]["holdout_field_gold_unmapped_value_rate"]["delta"] == -0.2
    assert comparison["metrics"]["holdout_field_cross_field_duplicate_value_rate"]["delta"] == 0.15
    assert comparison["metrics"]["holdout_field_overcapture_candidate_count"]["delta"] == -2
    assert comparison["metrics"]["validation_revisions"]["delta"] == -1
    assert comparison["metrics"]["validation_failure_count"]["delta"] == -1
    assert comparison["metrics"]["llm_induction_attempt_count"]["delta"] == -1
    assert "visible_field_micro_f1" in comparison["metrics"]
    assert "uncached_input_tokens" in comparison["metrics"]
    assert "codec_fixed_point_rate" in comparison["metrics"]
    assert "codec_identity_derive_hole_count" in comparison["metrics"]


def test_completed_item_telemetry_rolls_up_reports_and_baseline_deltas(tmp_path: Path) -> None:
    baseline_agent = {
        "turns": [
            {
                "attempts": [
                    {
                        # The r22 report used this attempt-local field name.
                        "item_type_counts": {
                            "agent_message": 2,
                            "mcp_tool_call": 1,
                        }
                    }
                ]
            }
        ]
    }
    current_agent = {
        "turns": [
            {
                "attempts": [
                    {
                        "completed_item_count": 3,
                        "completed_item_type_counts": {
                            "agent_message": 1,
                            "mcp_tool_call": 2,
                        },
                        "completed_agent_message_item_count": 1,
                    },
                    {
                        "completed_item_count": 3,
                        "completed_item_type_counts": {
                            "agent_message": 2,
                            "file_change": 1,
                        },
                        "completed_agent_message_item_count": 2,
                    },
                ]
            }
        ]
    }
    baseline = {"run": {"agent_generation": {"agent": baseline_agent}}}
    current = {"run": {"agent_generation": {"agent": current_agent}}}
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps(baseline), encoding="utf-8")

    summary = benchmark.summarize_agent_result({"agent": current_agent})
    comparison = benchmark.compare_with_baseline(current, path)

    assert summary["agent"]["completed_item_count"] == 6
    assert summary["agent"]["completed_item_type_counts"] == {
        "agent_message": 3,
        "file_change": 1,
        "mcp_tool_call": 2,
    }
    assert summary["agent"]["completed_agent_message_item_count"] == 3
    assert comparison["metrics"]["completed_item_count"] == {
        "baseline": 3,
        "current": 6,
        "delta": 3,
    }
    assert comparison["metrics"]["completed_agent_message_item_count"]["delta"] == 1
    assert comparison["completed_item_type_counts"] == {
        "agent_message": {"baseline": 2, "current": 3, "delta": 1},
        "file_change": {"baseline": 0, "current": 1, "delta": 1},
        "mcp_tool_call": {"baseline": 1, "current": 2, "delta": 1},
    }


def test_model_invocation_requires_usage_or_completed_turn() -> None:
    assert benchmark.telemetry_shows_model_invocation({"event_count": 0}) is False
    assert benchmark.telemetry_shows_model_invocation(
        {"model_invoked": False, "turn_count": 0, "usage": {"total_tokens": 0}}
    ) is False
    assert benchmark.telemetry_shows_model_invocation(
        {"model_invoked": False, "turn_count": 1, "usage": {"input_tokens": 9}}
    ) is False
    assert benchmark.telemetry_shows_model_invocation(
        {"model_invoked": True, "turn_count": 1, "usage": {"total_tokens": 0}}
    ) is True
    assert benchmark.telemetry_shows_model_invocation(
        {"attempts": [{"event_type_counts": {"turn.completed": 1}}]}
    ) is True
    assert benchmark.generation_result_shows_model_invocation(
        {"agent": {"turn_count": 1, "usage": {"total_tokens": 0}}}
    ) is True


def test_benchmark_never_reads_or_fingerprints_private_codex_config() -> None:
    assert benchmark._codex_config_fingerprint() == {
        "policy": "inherited_by_codex_cli",
        "inspected": False,
    }


def test_workflow_metrics_separate_validation_from_llm_induction() -> None:
    workflow = benchmark.summarize_generation_workflow(
        {
            "agent": {
                "autonomous_build": True,
                "build_turn_count": 3,
                "validation_revisions": 2,
                "tool_name_counts": {
                    "induce_page_codec": 1,
                    "merge_page_codecs": 1,
                    "validate_codec": 4,
                },
                "autonomous_session_budget": {
                    "configured": True,
                    "deadline_exceeded": False,
                    "elapsed_seconds": 8.5,
                },
            }
        },
        {"validation_attempts": {"failure_count": 2}},
    )

    assert workflow == {
        "profile": "webarchiver-site-ai-generation-workflow-v1",
        "autonomous_build": True,
        "build_turn_count": 3,
        "validation_revisions": 2,
        "validation_failure_count": 2,
        "autonomous_session_budget": {
            "configured": True,
            "deadline_exceeded": False,
            "elapsed_seconds": 8.5,
        },
        "autonomous_session_deadline_configured": True,
        "autonomous_session_deadline_exceeded": False,
        "autonomous_session_elapsed_seconds": 8.5,
        "llm_induction_attempt_count": 2,
    }

    empty_workflow = benchmark.summarize_generation_workflow(None, None)
    assert empty_workflow["validation_revisions"] == 0
    assert empty_workflow["validation_failure_count"] == 0
    assert empty_workflow["llm_induction_attempt_count"] == 0


def test_failed_real_evaluation_keeps_agent_and_validation_metrics(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    output_dir = run_dir / "output"
    output_dir.mkdir(parents=True)
    (output_dir / "validation-failure-01.json").write_text(
        json.dumps(
            {
                "attempt": 1,
                "maximum": 3,
                "error_kind": "DraftValidationError",
                "issues": ["invalid envelope"],
                "repair_targets": [{"path": "0.py"}],
                "repair_targets_total": 1,
                "repair_targets_omitted": 0,
            }
        ),
        encoding="utf-8",
    )
    recorder = benchmark.GenerationRecorder()
    recorder.run_dir = run_dir
    recorder.model_invoked = True
    recorder.elapsed_seconds = 1.25
    recorder.error = {
        "error_kind": "AgentGenerationError",
        "message": "invalid envelope",
        "transport_metrics": {
            "autonomous_build": True,
            "build_turn_count": 2,
            "validation_revisions": 2,
            "usage": {"total_tokens": 120},
            "tool_name_counts": {
                "validate_codec": 1,
                "induce_page_codec": 1,
            },
        },
    }

    payload = benchmark.failed_real_evaluation_payload(
        recorder,
        RuntimeError("service escaped"),
    )

    assert payload["status"] == "failed"
    assert payload["model_invoked"] is True
    assert payload["agent_generation"]["status"] == "failed"
    assert payload["agent_generation"]["agent"]["usage"]["total_tokens"] == 120
    assert payload["workflow_metrics"]["autonomous_build"] is True
    assert payload["workflow_metrics"]["build_turn_count"] == 2
    assert payload["workflow_metrics"]["validation_revisions"] == 2
    assert payload["workflow_metrics"]["validation_failure_count"] == 1
    assert payload["workflow_metrics"]["llm_induction_attempt_count"] == 1
    assert payload["agent_run"]["validation_attempts"]["failure_count"] == 1


def test_budget_exhaustion_is_reported_as_inconclusive_not_quality_failure() -> None:
    recorder = benchmark.GenerationRecorder()
    recorder.model_invoked = True
    recorder.elapsed_seconds = 3.0
    recorder.error = {
        "error_kind": "AgentGenerationError",
        "message": "codex agent turn stream budget exhausted",
        "budget_exhausted": True,
        "evaluation_classification": "inconclusive",
        "transport_metrics": {
            "budget_exhausted": True,
            "inconclusive": True,
            "tool_call_count": 160,
            "stream_budget": {
                "profile": "webarchiver-codex-stream-budget-v1",
                "configured": True,
                "observer_attached": True,
                "limits": {"completed_tool_calls": 160},
                "observed": {"completed_tool_calls": 160},
                "exhausted": True,
                "exhausted_limit": "completed_tool_calls",
                "stop_reason": "budget_exhausted",
                "evaluation_classification": "inconclusive",
            },
        },
    }

    payload = benchmark.failed_real_evaluation_payload(
        recorder,
        RuntimeError("service propagated budget stop"),
    )

    assert payload["status"] == "inconclusive"
    assert payload["evaluation_classification"] == "inconclusive"
    assert payload["budget_exhausted"] is True
    assert payload["agent_generation"]["status"] == "inconclusive"
    assert payload["stream_budget"]["exhausted_limit"] == "completed_tool_calls"
    assert payload["deterministic_evaluation"] == {
        "status": "not_evaluated",
        "reason": "budget_exhausted",
    }
    assert payload["staging_gate"] == {
        "passed": False,
        "evaluated": False,
        "reason": "budget_exhausted",
    }
    assert payload["benchmark_quality_gate"] == {
        "passed": False,
        "evaluated": False,
        "reason": "budget_exhausted",
    }


def test_agent_run_summarizes_build_validation_attempts(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "run"
    audit_dir = run_dir / "audit"
    output_dir = run_dir / "output"
    audit_dir.mkdir(parents=True)
    output_dir.mkdir()
    (audit_dir / "supervisor_events.jsonl").write_text(
        json.dumps(
            {
                "event": "validation_failed",
                "attempt": 1,
                "maximum": 3,
                "issue_count": 2,
                "repair_target_count": 3,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    for attempt, target_count in ((2, 1), (1, 3)):
        (output_dir / f"validation-failure-{attempt:02d}.json").write_text(
            json.dumps(
                {
                    "profile": "validation-v1",
                    "attempt": attempt,
                    "maximum": 3,
                    "error_kind": "DraftValidationError",
                    "issues": ["one", "two"],
                    "repair_targets": [{}] * target_count,
                    "repair_targets_total": target_count,
                    "repair_targets_omitted": 0,
                }
            ),
            encoding="utf-8",
        )

    summary = benchmark.summarize_agent_run(run_dir)

    assert summary["audit"] == {
        "event_count": 1,
        "event_name_counts": {"validation_failed": 1},
    }
    validation = summary["validation_attempts"]
    assert validation["artifact_count"] == 2
    assert validation["valid_artifact_count"] == 2
    assert validation["failure_count"] == 2
    assert validation["issue_count"] == 4
    assert validation["repair_target_count"] == 4
    assert [row["attempt"] for row in validation["attempts"]] == [1, 2]

    workflow = benchmark.summarize_generation_workflow(
        {
            "agent": {
                "autonomous_build": True,
                "build_turn_count": 3,
                "validation_revisions": 2,
                "tool_name_counts": {"validate_codec": 2},
            }
        },
        summary,
    )
    assert workflow["autonomous_build"] is True
    assert workflow["build_turn_count"] == 3
    assert workflow["validation_revisions"] == 2
    assert workflow["validation_failure_count"] == 2
    assert workflow["llm_induction_attempt_count"] == 0


class _StaticQuery:
    def __init__(self, rows=(), *, one=None):
        self._rows = list(rows)
        self._one = one

    def filter(self, *_args, **_kwargs):
        return self

    def join(self, *_args, **_kwargs):
        return self

    def outerjoin(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def all(self):
        return list(self._rows)

    def one(self):
        if self._one is not None:
            return self._one
        if len(self._rows) != 1:
            raise AssertionError(f"expected one row, got {len(self._rows)}")
        return self._rows[0]

    def one_or_none(self):
        if self._one is not None:
            return self._one
        if len(self._rows) > 1:
            raise AssertionError(f"expected at most one row, got {len(self._rows)}")
        return self._rows[0] if self._rows else None


def _capture(
    capture_id: int,
    *,
    status: CaptureStatus = CaptureStatus.COMPLETED,
    http_status: int | None = 200,
    artifact_id: int | None = 1,
    is_deleted: bool = False,
    started_at=_UNSET,
    finished_at=_UNSET,
):
    now = datetime.now(UTC)
    return SimpleNamespace(
        id=capture_id,
        status=status,
        http_status=http_status,
        artifact_id=artifact_id,
        is_deleted=is_deleted,
        started_at=now if started_at is _UNSET else started_at,
        finished_at=now if finished_at is _UNSET else finished_at,
        script_id=9,
    )


def _record(
    url: str,
    *,
    record_json: dict,
    artifact_refs_json=None,
    created_at=_UNSET,
    updated_at=_UNSET,
    record_id: int = 1,
    site_package_id: int = 1,
    stage: str = "staging",
):
    created = datetime.now(UTC) if created_at is _UNSET else created_at
    return SimpleNamespace(
        id=record_id,
        apex_domain_id=1,
        site_package_id=site_package_id,
        script_id=9,
        source_url=url,
        record_key="record-1",
        record_type="work",
        stage=stage,
        staging_run_id="run-1",
        record_json=record_json,
        artifact_refs_json=artifact_refs_json,
        created_at=created,
        updated_at=created if updated_at is _UNSET else updated_at,
        is_deleted=False,
    )


class _LiveAuditDb:
    def __init__(
        self,
        *,
        source_captures,
        latest_capture,
        url: str,
        apex_domain_id: int = 1,
        capture_evidence_rows=None,
    ):
        self.source_captures = list(source_captures)
        self.latest_capture = latest_capture
        self.url = url
        self.apex_domain_id = apex_domain_id
        self.capture_evidence_rows = capture_evidence_rows

    def query(self, *entities):
        entity_name = getattr(entities[0], "__name__", "")
        if entity_name != "GetCapture":
            raise AssertionError(f"unexpected audit query: {entities!r}")
        if len(entities) == 1:
            return _StaticQuery(self.source_captures)
        if len(entities) >= 4:
            if self.capture_evidence_rows is not None:
                return _StaticQuery(self.capture_evidence_rows)
            captures = [*self.source_captures]
            if self.latest_capture is not None and all(
                int(item.id) != int(self.latest_capture.id) for item in captures
            ):
                captures.append(self.latest_capture)
            return _StaticQuery(
                [
                    (
                        capture,
                        SimpleNamespace(original_url=self.url),
                        self.apex_domain_id,
                        "text/html",
                    )
                    for capture in captures
                ]
            )
        rows = []
        if self.latest_capture is not None:
            rows.append(
                (
                    self.latest_capture,
                    SimpleNamespace(original_url=self.url),
                    "text/html",
                )
            )
        return _StaticQuery(rows)


class _MediaAuditDb(_LiveAuditDb):
    def __init__(self, *, artifacts, **kwargs):
        super().__init__(**kwargs)
        self.artifacts = dict(artifacts)

    def get(self, _model, identity):
        return self.artifacts.get(int(identity))

    def query(self, *entities):
        entity_name = getattr(entities[0], "__name__", "")
        if entity_name == "Artifact":
            return _StaticQuery()
        return super().query(*entities)


class _MediaAuditStorage:
    def __init__(self, payloads):
        self.payloads = dict(payloads)

    def get_bytes(self, path):
        return self.payloads[path]


def _live_check_manifest(url: str, **overrides):
    from webarchiver.site_ai.contracts import LiveCheck

    values = {
        "url": url,
        "page_type": "work-list",
        "crawler": "0.py",
        "source_capture_ids": [41],
        "record_types": ["work"],
        "required_fields": ["title"],
        "min_records": 1,
    }
    values.update(overrides)
    return SimpleNamespace(live_checks=[LiveCheck(**values)])


@pytest.mark.parametrize(
    "source_captures",
    [
        [],
        [_capture(41, is_deleted=True)],
        [_capture(41, artifact_id=None)],
        [_capture(41, status=CaptureStatus.FAILED)],
        [_capture(41, http_status=503)],
    ],
    ids=("missing", "deleted", "no-artifact", "failed-status", "failed-http"),
)
def test_live_check_rejects_unusable_source_capture_evidence(source_captures) -> None:
    url = "https://example.test/works/1"
    result = benchmark._audit_live_checks(
        _LiveAuditDb(
            source_captures=source_captures,
            latest_capture=_capture(99),
            url=url,
        ),
        apex=SimpleNamespace(id=1, apex_hostname="example.test"),
        manifest=_live_check_manifest(url),
        records=[_record(url, record_json={"title": "One"})],
    )

    assert result["passed"] is False
    assert result["checks"][0]["passed"] is False
    assert any("41" in issue for issue in result["issues"])


def test_live_check_rejects_source_capture_from_another_apex() -> None:
    url = "https://example.test/works/1"
    result = benchmark._audit_live_checks(
        _LiveAuditDb(
            source_captures=[_capture(41)],
            latest_capture=_capture(99),
            url=url,
            apex_domain_id=2,
        ),
        apex=SimpleNamespace(id=1, apex_hostname="example.test"),
        manifest=_live_check_manifest(url),
        records=[_record(url, record_json={"title": "One"})],
        strict_source_evidence=True,
    )

    assert result["passed"] is False
    assert result["checks"][0]["missing_source_captures"] == [41]


def test_live_check_reports_missing_nested_required_and_media_fields() -> None:
    url = "https://example.test/works/1"
    result = benchmark._audit_live_checks(
        _LiveAuditDb(
            source_captures=[_capture(41)],
            latest_capture=_capture(99),
            url=url,
        ),
        apex=SimpleNamespace(id=1, apex_hostname="example.test"),
        manifest=_live_check_manifest(
            url,
            required_fields=["author.name"],
            expect_media=True,
            media_fields=["media.original"],
        ),
        records=[
            _record(
                url,
                record_json={
                    "author": {"id": "author-1"},
                    "media": {"thumbnail": "https://cdn.example.test/thumb.jpg"},
                },
                artifact_refs_json={"thumbnail_capture_id": 81},
            )
        ],
    )

    check = result["checks"][0]
    assert check["required_fields_missing"] == ["author.name"]
    assert check["media_fields_missing"] == ["media.original"]
    assert result["passed"] is False


def test_live_check_accepts_nested_media_url_as_stored_media_evidence() -> None:
    url = "https://example.test/works/1"
    media_url = "https://cdn.example.test/original.jpg"
    media_artifact = SimpleNamespace(
        id=81,
        storage_path="media-image",
        is_deleted=False,
    )

    class _MediaDb(_LiveAuditDb):
        def get(self, _model, identity):
            return media_artifact if int(identity) == 81 else None

    class _MediaStorage:
        def get_bytes(self, path):
            assert path == "media-image"
            return b"\xff\xd8\xffjpeg-bytes"

    result = benchmark._audit_live_checks(
        _MediaDb(
            source_captures=[_capture(41), _capture(81, artifact_id=81)],
            latest_capture=_capture(99),
            url=url,
            capture_evidence_rows=[
                (
                    _capture(41),
                    SimpleNamespace(original_url=url),
                    1,
                    "text/html",
                ),
                (
                    _capture(81, artifact_id=81),
                    SimpleNamespace(original_url=media_url),
                    1,
                    "image/jpeg",
                ),
                (
                    _capture(99),
                    SimpleNamespace(original_url=url),
                    1,
                    "text/html",
                ),
            ],
        ),
        apex=SimpleNamespace(id=1, apex_hostname="example.test"),
        manifest=_live_check_manifest(
            url,
            expect_media=True,
            media_fields=["media.original"],
        ),
        records=[
            _record(
                url,
                record_json={
                    "title": "One",
                    "media": {"original": media_url},
                },
                artifact_refs_json={
                    "media_original": {"artifact_id": 81, "url": media_url}
                },
            )
        ],
        artifact_storage=_MediaStorage(),
    )

    assert result["checks"][0]["media_fields_missing"] == []
    assert result["checks"][0]["media_present"] is True
    assert result["checks"][0]["media_binary_present"] is True
    assert result["passed"] is True


def test_live_check_fails_closed_without_artifact_storage_for_media() -> None:
    url = "https://example.test/works/1"
    result = benchmark._audit_live_checks(
        _LiveAuditDb(
            source_captures=[_capture(41)],
            latest_capture=_capture(99),
            url=url,
        ),
        apex=SimpleNamespace(id=1, apex_hostname="example.test"),
        manifest=_live_check_manifest(
            url,
            expect_media=True,
            media_fields=["media.original"],
        ),
        records=[
            _record(
                url,
                record_json={
                    "title": "One",
                    "media": {"original": "https://cdn.example.test/original.jpg"},
                },
                artifact_refs_json={"media_original": {"artifact_id": 81}},
            )
        ],
        artifact_storage=None,
    )

    check = result["checks"][0]
    assert check["media_present"] is True
    assert check["media_binary_present"] is False
    assert any("media_binary_not_stored" in issue for issue in result["issues"])
    assert result["passed"] is False


def test_live_check_rejects_html_payload_as_media_binary_evidence() -> None:
    url = "https://example.test/works/1"
    result = benchmark._audit_live_checks(
        _LiveAuditDb(
            source_captures=[_capture(41)],
            latest_capture=_capture(99),
            url=url,
        ),
        apex=SimpleNamespace(id=1, apex_hostname="example.test"),
        manifest=_live_check_manifest(
            url,
            expect_media=True,
            media_fields=["media.original"],
        ),
        records=[
            _record(
                url,
                record_json={
                    "title": "One",
                    "media": {"original": "https://cdn.example.test/original.jpg"},
                },
                artifact_refs_json={
                    "useful_payload": {
                        "artifact_id": 80,
                        "kind": "site_ai_useful_artifact",
                    }
                },
            )
        ],
    )

    assert result["checks"][0]["media_present"] is True
    assert result["checks"][0]["media_binary_present"] is False
    assert any("media_binary_not_stored" in issue for issue in result["issues"])
    assert result["passed"] is False


def test_media_binary_gate_validates_storage_bytes_and_content_type() -> None:
    html_artifact = SimpleNamespace(
        id=80,
        storage_path="html",
        is_deleted=False,
    )
    image_artifact = SimpleNamespace(
        id=81,
        storage_path="image",
        is_deleted=False,
    )
    rows = [
        (
            _capture(90, artifact_id=80),
            SimpleNamespace(original_url="https://example.test/page"),
            1,
            "text/html",
        ),
        (
            _capture(91, artifact_id=81),
            SimpleNamespace(original_url="https://cdn.example.test/image.jpg"),
            1,
            "image/jpeg",
        ),
    ]

    class _MediaDb:
        def get(self, _model, identity):
            return {80: html_artifact, 81: image_artifact}.get(int(identity))

        def query(self, *entities):
            name = getattr(entities[0], "__name__", "")
            if name == "GetCapture":
                return _StaticQuery(rows)
            if name == "Artifact":
                return _StaticQuery()
            raise AssertionError(f"unexpected media query: {entities!r}")

    class _Storage:
        def get_bytes(self, path):
            return {
                "html": b"<html><body>not media</body></html>",
                "image": b"\xff\xd8\xffjpeg-bytes",
            }[path]

    db = _MediaDb()
    storage = _Storage()
    assert benchmark._valid_media_artifact_ref(
        db,
        {"media": {"artifact_id": 80}},
        storage=storage,
    ) is False
    assert benchmark._valid_media_artifact_ref(
        db,
        {"media": {"artifact_id": 81}},
        storage=storage,
    ) is True
    assert benchmark._valid_media_artifact_ref(
        db,
        {"media": {"capture_id": 999}},
        storage=storage,
    ) is False


def test_media_group_keys_normalize_dotted_space_and_hyphen_names() -> None:
    assert benchmark._media_group_key("reader.media") == "reader_media"
    assert benchmark._media_group_key("reader media") == "reader_media"
    assert benchmark._media_group_key("reader-media") == "reader_media"
    assert benchmark._media_field_group("reader-media-artifact-id") == "reader_media"
    assert benchmark._media_field_group("reader media content type") == "reader_media"


def test_direct_store_artifact_requires_media_signature() -> None:
    artifact = SimpleNamespace(id=81, storage_path="direct", is_deleted=False)
    db = _MediaAuditDb(
        artifacts={81: artifact},
        source_captures=[],
        latest_capture=None,
        url="https://example.test/work/1",
        capture_evidence_rows=[],
    )

    assert benchmark._valid_media_artifact_ref(
        db,
        {"artifact_id": 81, "content_type": "image/png"},
        storage=_MediaAuditStorage({"direct": b"arbitrary text"}),
        apex_domain_id=1,
        allowed_capture_ids=set(),
    ) is False
    assert benchmark._valid_media_artifact_ref(
        db,
        {"artifact_id": 81, "content_type": "image/png"},
        storage=_MediaAuditStorage({"direct": b"\x89PNG\r\n\x1a\nmedia"}),
        apex_domain_id=1,
        allowed_capture_ids=set(),
    ) is True


def test_live_check_accepts_r102_artifact_mime_and_sibling_url_structure() -> None:
    url = "https://example.test/work/1"
    media_url = "https://cdn.example.test/reader.png"
    artifact = SimpleNamespace(id=81, storage_path="reader", is_deleted=False)
    result = benchmark._audit_live_checks(
        _MediaAuditDb(
            artifacts={81: artifact},
            source_captures=[_capture(41)],
            latest_capture=_capture(99),
            url=url,
            capture_evidence_rows=[
                (
                    _capture(41),
                    SimpleNamespace(original_url=url),
                    1,
                    "text/html",
                ),
                (
                    _capture(99),
                    SimpleNamespace(original_url=url),
                    1,
                    "text/html",
                ),
            ],
        ),
        apex=SimpleNamespace(id=1, apex_hostname="example.test"),
        manifest=_live_check_manifest(
            url,
            expect_media=True,
            media_fields=[
                "reader_media_artifact_id",
                "reader_media_content_type",
            ],
            required_fields=[
                "title",
                "reader_media_artifact_id",
                "reader_media_content_type",
            ],
        ),
        records=[
            _record(
                url,
                record_json={
                    "title": "One",
                    "reader_media_url": media_url,
                    "reader_media_artifact_id": 81,
                    "reader_media_content_type": "image/png",
                },
                artifact_refs_json={
                    "reader_media": {
                        "artifact_id": 81,
                        "url": media_url,
                        "content_type": "image/png",
                    }
                },
            )
        ],
        artifact_storage=_MediaAuditStorage(
            {"reader": b"\x89PNG\r\n\x1a\nmedia"}
        ),
    )

    check = result["checks"][0]
    assert check["media_present"] is True
    assert check["media_binary_present"] is True
    assert check["media_coverage"][0]["resolved_units"] == [
        {
            "artifact_id": 81,
            "bytes_valid": True,
            "signature_valid": True,
            "mime_valid": True,
            "binary_valid": True,
            "detected_content_type": "image/png",
            "declared_content_type": "image/png",
            "capture_content_type": None,
            "content_type": "image/png",
            "capture_id": None,
            "url": media_url,
            "provenance": "direct",
            "_ref_group": "reader_media",
        }
    ]
    assert result["passed"] is True


def test_live_check_accepts_image_urls_list_with_source_url_store_artifact() -> None:
    """r2 artwork shape: image_urls list + artifact_refs.image_N.source_url."""

    url = "https://example.test/artworks/1"
    media_url = "https://cdn.example.test/img/0.png"
    artifact = SimpleNamespace(id=24, storage_path="png-bytes", is_deleted=False)
    result = benchmark._audit_live_checks(
        _MediaAuditDb(
            artifacts={24: artifact},
            source_captures=[_capture(41)],
            latest_capture=_capture(99),
            url=url,
            capture_evidence_rows=[
                (
                    _capture(41),
                    SimpleNamespace(original_url=url),
                    1,
                    "text/html",
                ),
                (
                    _capture(99),
                    SimpleNamespace(original_url=url),
                    1,
                    "text/html",
                ),
            ],
        ),
        apex=SimpleNamespace(id=1, apex_hostname="example.test"),
        manifest=_live_check_manifest(
            url,
            page_type="artwork",
            # _record fixture defaults record_type to "work"
            record_types=["work"],
            expect_media=True,
            media_fields=["image_urls"],
            required_fields=["title", "image_urls"],
        ),
        records=[
            _record(
                url,
                record_json={
                    "title": "One",
                    "image_urls": [
                        {
                            "artifact_id": 24,
                            "source_url": media_url,
                            "content_type": "image/png",
                            "page_index": 0,
                        }
                    ],
                },
                artifact_refs_json={
                    "image_0": {
                        "artifact_id": 24,
                        "source_url": media_url,
                        "content_type": "image/png",
                    }
                },
            )
        ],
        artifact_storage=_MediaAuditStorage(
            {"png-bytes": b"\x89PNG\r\n\x1a\nmedia"}
        ),
    )

    check = result["checks"][0]
    coverage = check["media_coverage"][0]
    assert check["media_present"] is True
    assert check["media_binary_present"] is True
    assert coverage["missing_binaries"] == []
    assert coverage["passed"] is True
    assert any(
        int(unit.get("artifact_id") or 0) == 24
        and unit.get("url") == media_url
        and unit.get("binary_valid") is True
        for unit in coverage["resolved_units"]
    )
    assert result["passed"] is True


def test_media_entry_declared_url_accepts_source_url() -> None:
    assert (
        benchmark._media_entry_declared_url(
            {"artifact_id": 1, "source_url": "https://cdn.example.test/a.png"}
        )
        == "https://cdn.example.test/a.png"
    )
    assert (
        benchmark._media_entry_declared_url(
            {"url": "https://cdn.example.test/b.png", "source_url": "https://ignored"}
        )
        == "https://cdn.example.test/b.png"
    )


def test_live_check_rejects_two_media_urls_sharing_one_artifact() -> None:
    url = "https://example.test/work/1"
    first = "https://cdn.example.test/one.png"
    second = "https://cdn.example.test/two.png"
    artifact = SimpleNamespace(id=81, storage_path="reader", is_deleted=False)
    result = benchmark._audit_live_checks(
        _MediaAuditDb(
            artifacts={81: artifact},
            source_captures=[_capture(41)],
            latest_capture=_capture(99),
            url=url,
            capture_evidence_rows=[
                (
                    _capture(41),
                    SimpleNamespace(original_url=url),
                    1,
                    "text/html",
                ),
                (
                    _capture(99),
                    SimpleNamespace(original_url=url),
                    1,
                    "text/html",
                ),
            ],
        ),
        apex=SimpleNamespace(id=1, apex_hostname="example.test"),
        manifest=_live_check_manifest(
            url,
            expect_media=True,
            media_fields=["gallery_urls"],
        ),
        records=[
            _record(
                url,
                record_json={"title": "One", "gallery_urls": [first, second]},
                artifact_refs_json={
                    "gallery": {"artifact_id": 81, "url": first}
                },
            )
        ],
        artifact_storage=_MediaAuditStorage(
            {"reader": b"\x89PNG\r\n\x1a\nmedia"}
        ),
    )

    check = result["checks"][0]
    assert check["media_present"] is True
    assert check["media_binary_present"] is False
    assert check["media_coverage"][0]["duplicate_artifacts"]
    assert result["passed"] is False


def test_live_check_requires_media_binary_for_every_matched_record() -> None:
    url = "https://example.test/work/1"
    media_url = "https://cdn.example.test/one.png"
    artifact = SimpleNamespace(id=81, storage_path="reader", is_deleted=False)
    result = benchmark._audit_live_checks(
        _MediaAuditDb(
            artifacts={81: artifact},
            source_captures=[_capture(41)],
            latest_capture=_capture(99),
            url=url,
            capture_evidence_rows=[
                (
                    _capture(41),
                    SimpleNamespace(original_url=url),
                    1,
                    "text/html",
                ),
                (
                    _capture(99),
                    SimpleNamespace(original_url=url),
                    1,
                    "text/html",
                ),
            ],
        ),
        apex=SimpleNamespace(id=1, apex_hostname="example.test"),
        manifest=_live_check_manifest(
            url,
            expect_media=True,
            media_fields=["media_url"],
        ),
        records=[
            _record(
                url,
                record_id=1,
                record_json={"title": "One", "media_url": media_url},
                artifact_refs_json={
                    "media": {"artifact_id": 81, "url": media_url}
                },
            ),
            _record(
                url,
                record_id=2,
                record_json={"title": "Two", "media_url": media_url},
                artifact_refs_json=None,
            ),
        ],
        artifact_storage=_MediaAuditStorage(
            {"reader": b"\x89PNG\r\n\x1a\nmedia"}
        ),
    )

    check = result["checks"][0]
    assert check["media_present"] is True
    assert check["media_binary_present"] is False
    assert check["media_coverage"][0]["passed"] is True
    assert check["media_coverage"][1]["passed"] is False
    assert result["passed"] is False


def test_media_capture_reference_rejects_wrong_apex() -> None:
    url = "https://example.test/work/1"
    media_url = "https://cdn.example.test/one.png"
    artifact = SimpleNamespace(id=81, storage_path="reader", is_deleted=False)
    db = _MediaAuditDb(
        artifacts={81: artifact},
        source_captures=[_capture(81, artifact_id=81)],
        latest_capture=None,
        url=url,
        capture_evidence_rows=[
            (
                _capture(81, artifact_id=81),
                SimpleNamespace(original_url=media_url),
                2,
                "image/png",
            )
        ],
    )

    assert benchmark._resolve_media_reference_entry(
        db,
        {"capture_id": 81, "url": media_url, "content_type": "image/png"},
        storage=_MediaAuditStorage(
            {"reader": b"\x89PNG\r\n\x1a\nmedia"}
        ),
        apex_domain_id=1,
        allowed_capture_ids={81},
    ) is None


def test_media_url_equivalence_handles_unicode_without_decoding_reserved_slash() -> None:
    unicode_url = "https://cdn.example.test/画像/表紙.png"
    encoded_url = (
        "https://cdn.example.test/%E7%94%BB%E5%83%8F/"
        "%E8%A1%A8%E7%B4%99.png"
    )

    assert benchmark._urls_equivalent(unicode_url, encoded_url) is True
    assert benchmark._urls_equivalent(
        "https://cdn.example.test/a%2Fb.png",
        "https://cdn.example.test/a/b.png",
    ) is False


def test_live_check_requires_each_record_to_have_required_fields() -> None:
    url = "https://example.test/works/1"
    result = benchmark._audit_live_checks(
        _LiveAuditDb(
            source_captures=[_capture(41)],
            latest_capture=_capture(99),
            url=url,
        ),
        apex=SimpleNamespace(id=1, apex_hostname="example.test"),
        manifest=_live_check_manifest(url, min_records=2),
        records=[
            _record(url, record_json={"title": "One"}),
            _record(url, record_json={"title": "  "}),
        ],
    )

    assert result["checks"][0]["required_fields_missing"] == ["title"]
    assert result["passed"] is False


def test_detail_live_check_requires_primary_content_in_each_record() -> None:
    url = "https://example.test/works/1"
    result = benchmark._audit_live_checks(
        _LiveAuditDb(
            source_captures=[_capture(41)],
            latest_capture=_capture(99),
            url=url,
        ),
        apex=SimpleNamespace(id=1, apex_hostname="example.test"),
        manifest=_live_check_manifest(
            url,
            page_type="work-detail",
            page_role="detail",
            required_fields=["title", "body"],
            primary_content_fields=["body"],
        ),
        records=[_record(url, record_json={"title": "Only metadata", "body": " "})],
    )

    check = result["checks"][0]
    assert check["primary_content_fields_missing"] == ["body"]
    assert any("missing_primary_content_fields=['body']" in issue for issue in result["issues"])
    assert result["passed"] is False


def test_detail_live_check_rejects_metadata_only_primary_declaration() -> None:
    url = "https://example.test/works/1"
    result = benchmark._audit_live_checks(
        _LiveAuditDb(
            source_captures=[_capture(41)],
            latest_capture=_capture(99),
            url=url,
        ),
        apex=SimpleNamespace(id=1, apex_hostname="example.test"),
        manifest=_live_check_manifest(
            url,
            page_type="work-detail",
            page_role="detail",
            required_fields=["title"],
            primary_content_fields=["title"],
        ),
        records=[_record(url, record_json={"title": "Only a title"})],
    )

    assert any("metadata_only_primary_content_fields" in issue for issue in result["issues"])
    assert result["passed"] is False


@pytest.mark.parametrize(
    ("latest_capture", "record_created_at"),
    [
        (_capture(99, started_at=None), datetime.now(UTC)),
        (_capture(99, finished_at=None), datetime.now(UTC)),
        (_capture(99), None),
    ],
    ids=("capture-started-at", "capture-finished-at", "record-created-at"),
)
def test_live_check_requires_capture_and_record_timestamps(
    latest_capture,
    record_created_at,
) -> None:
    url = "https://example.test/works/1"
    record = _record(
        url,
        record_json={"title": "One"},
        created_at=record_created_at,
    )

    result = benchmark._audit_live_checks(
        _LiveAuditDb(
            source_captures=[_capture(41)],
            latest_capture=latest_capture,
            url=url,
        ),
        apex=SimpleNamespace(id=1, apex_hostname="example.test"),
        manifest=_live_check_manifest(url),
        records=[record],
    )

    assert result["passed"] is False
    assert any("missing_capture_or_record_timestamp" in issue for issue in result["issues"])


def test_live_check_normalizes_sqlite_naive_capture_timestamps() -> None:
    url = "https://example.test/works/1"
    execution_started = datetime.now(UTC).replace(microsecond=0)
    sqlite_time = execution_started.replace(tzinfo=None)

    result = benchmark._audit_live_checks(
        _LiveAuditDb(
            source_captures=[_capture(41)],
            latest_capture=_capture(
                99,
                started_at=sqlite_time,
                finished_at=sqlite_time,
            ),
            url=url,
        ),
        apex=SimpleNamespace(id=1, apex_hostname="example.test"),
        manifest=_live_check_manifest(url),
        records=[
            _record(
                url,
                record_json={
                    "title": "One",
                    "crawl_time": unix_seconds(execution_started),
                    "source_capture_id": 99,
                },
                created_at=sqlite_time,
            )
        ],
        execution_capture_ids={url: [99]},
        execution_started_at={url: execution_started},
    )

    assert result["passed"] is True
    assert result["checks"][0]["passed"] is True
    assert result["checks"][0]["records_have_canonical_crawl_time"] is True
    assert result["checks"][0]["records_reference_execution_capture"] is True


@pytest.mark.parametrize(
    "crawl_time",
    [None, "", "not-a-timestamp", "2026-07-25T12:00:00Z", True],
    ids=("missing", "empty", "invalid", "iso", "boolean"),
)
def test_live_check_requires_platform_canonical_crawl_time(crawl_time) -> None:
    url = "https://example.test/works/1"
    captured_at = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)
    record_json = {
        "title": "One",
        "source_capture_id": 99,
    }
    if crawl_time is not None:
        record_json["crawl_time"] = crawl_time

    result = benchmark._audit_live_checks(
        _LiveAuditDb(
            source_captures=[_capture(41)],
            latest_capture=_capture(
                99,
                started_at=captured_at,
                finished_at=captured_at,
            ),
            url=url,
        ),
        apex=SimpleNamespace(id=1, apex_hostname="example.test"),
        manifest=_live_check_manifest(url),
        records=[_record(url, record_json=record_json, created_at=captured_at)],
        execution_capture_ids={url: [99]},
        execution_started_at={url: captured_at},
    )

    check = result["checks"][0]
    assert result["passed"] is False
    assert check["records_have_canonical_crawl_time"] is False
    assert check["record_crawl_time_invalid_count"] == 1
    assert any(
        "missing_or_invalid_record_crawl_time=1" in issue
        for issue in result["issues"]
    )


def test_live_check_rejects_fresh_db_write_with_wrong_canonical_crawl_time() -> None:
    url = "https://example.test/works/1"
    captured_at = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)

    result = benchmark._audit_live_checks(
        _LiveAuditDb(
            source_captures=[_capture(41)],
            latest_capture=_capture(
                99,
                started_at=captured_at,
                finished_at=captured_at,
            ),
            url=url,
        ),
        apex=SimpleNamespace(id=1, apex_hostname="example.test"),
        manifest=_live_check_manifest(url),
        records=[
            _record(
                url,
                record_json={
                    "title": "One",
                    "crawl_time": unix_seconds(captured_at) - 1,
                    "source_capture_id": 99,
                },
                created_at=captured_at + timedelta(seconds=1),
            )
        ],
        execution_capture_ids={url: [99]},
        execution_started_at={url: captured_at},
    )

    check = result["checks"][0]
    assert result["passed"] is False
    assert check["records_have_timestamps"] is True
    assert check["record_crawl_time_invalid_count"] == 0
    assert check["record_crawl_time_mismatch_count"] == 1
    assert any("record_crawl_time_mismatch=1" in issue for issue in result["issues"])


def test_live_check_rejects_record_bound_to_another_capture() -> None:
    url = "https://example.test/works/1"
    captured_at = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)

    result = benchmark._audit_live_checks(
        _LiveAuditDb(
            source_captures=[_capture(41)],
            latest_capture=_capture(
                99,
                started_at=captured_at,
                finished_at=captured_at,
            ),
            url=url,
        ),
        apex=SimpleNamespace(id=1, apex_hostname="example.test"),
        manifest=_live_check_manifest(url),
        records=[
            _record(
                url,
                record_json={
                    "title": "One",
                    "crawl_time": unix_seconds(captured_at),
                    "source_capture_id": 41,
                },
                created_at=captured_at,
            )
        ],
        execution_capture_ids={url: [99]},
        execution_started_at={url: captured_at},
    )

    check = result["checks"][0]
    assert result["passed"] is False
    assert check["records_have_canonical_crawl_time"] is True
    assert check["records_reference_execution_capture"] is False
    assert check["record_source_capture_mismatch_count"] == 1
    assert any(
        "record_source_capture_mismatch=1" in issue
        for issue in result["issues"]
    )


def _runtime_manifest(url: str, *, with_plan: bool):
    from webarchiver.site_ai.contracts import (
        ActiveCrawlAssessment,
        CrawlerArtifactManifest,
        LiveCheck,
        PlanRegistration,
        SiteAiPackageManifest,
    )

    return SiteAiPackageManifest(
        apex_hostname="example.test",
        script_id=9,
        crawlers=[
            CrawlerArtifactManifest(
                script_id=9,
                script="0.py",
                codec="0.codec.html",
            )
        ],
        plans=(
            [PlanRegistration(entry="plans.py:incremental", interval_seconds=60)]
            if with_plan
            else []
        ),
        active_crawl=ActiveCrawlAssessment(
            worthwhile=with_plan,
            **(
                {"evidence": "stable incremental listing evidence"}
                if with_plan
                else {"reason": "no efficient periodic discovery evidence"}
            ),
        ),
        live_checks=[
            LiveCheck(
                url=url,
                page_type="work-list",
                crawler="0.py",
                source_capture_ids=[41],
                record_types=["work"],
                required_fields=["title"],
            )
        ],
    )


_POST_STAGE_TARGET_SUBJECT = "非公開の主題"
_POST_STAGE_TARGET_ENTRY = (
    f"https://example.test/tags/{_POST_STAGE_TARGET_SUBJECT}/novels"
)


def test_run_live_execution_requires_active_crawl_assessment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import package_lineage

    manifest = _runtime_manifest(
        "https://example.test/works/1",
        with_plan=False,
    ).model_copy(update={"active_crawl": None})
    monkeypatch.setattr(
        package_lineage,
        "load_package_manifest",
        lambda _path: manifest,
    )

    result = benchmark.run_live_execution(
        SimpleNamespace(),
        paths=SimpleNamespace(),
        apex_hostname="example.test",
        service_result={"script_folder": {"folder_path": str(tmp_path)}},
        args=Namespace(proxy=None),
        passive_entry_capture_ids=[],
    )

    assert result["reason"] == "missing_active_crawl_assessment"
    assert result["active_crawl_gate"] == {
        "declared": False,
        "passed": False,
    }
    assert result["passed"] is False


def _post_stage_structural_router(url: str) -> str:
    parsed = urlsplit(url)
    segments = [unquote(item) for item in parsed.path.split("/") if item]
    if (
        parsed.hostname == "example.test"
        and len(segments) == 3
        and segments[0] == "tags"
        and segments[2] == "novels"
    ):
        return "0.py"
    return ""


@pytest.mark.parametrize(
    ("case", "check_url", "expected_category"),
    [
        ("literal", _POST_STAGE_TARGET_ENTRY, "subject_path_not_generalized"),
        (
            "near_miss",
            "https://example.test/tags/誤った主題/novels",
            "live_check_subject_near_miss",
        ),
    ],
)
def test_post_staging_live_execution_rejects_target_specific_routing_without_echo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    check_url: str,
    expected_category: str,
) -> None:
    from webarchiver.script_runtime import loader
    from webarchiver.site_ai import package_lineage

    manifest = _runtime_manifest(check_url, with_plan=False)
    monkeypatch.setattr(package_lineage, "load_package_manifest", lambda _path: manifest)

    def literal_router(url: str) -> str:
        parsed = urlsplit(url)
        segments = [unquote(item) for item in parsed.path.split("/") if item]
        if (
            parsed.hostname == "example.test"
            and segments
            == ["tags", _POST_STAGE_TARGET_SUBJECT, "novels"]
        ):
            return "0.py"
        return ""

    route_url = literal_router if case == "literal" else _post_stage_structural_router
    monkeypatch.setattr(
        loader,
        "load_script_module",
        lambda _path: SimpleNamespace(route_url=route_url),
    )
    apex = SimpleNamespace(
        id=1,
        apex_hostname="example.test",
        route_script_id=9,
        notes_json={
            "site_ai_entry_urls": [_POST_STAGE_TARGET_ENTRY],
            "site_ai_subject_term": _POST_STAGE_TARGET_SUBJECT,
        },
    )

    class _TargetRoutingDb:
        def query(self, *entities):
            if getattr(entities[0], "__name__", "") == "ApexDomain":
                return _StaticQuery(one=apex)
            raise AssertionError("target-routing rejection must precede execution")

    result = benchmark.run_live_execution(
        _TargetRoutingDb(),
        paths=SimpleNamespace(),
        apex_hostname="example.test",
        service_result={
            "script_folder": {
                "folder_path": str(tmp_path),
                "script_id": 9,
                "site_package_id": 1,
            }
        },
        args=Namespace(proxy=None),
        passive_entry_capture_ids=[41],
    )

    assert result["reason"] == "invalid_target_routing_contract"
    assert result["passed"] is False
    assert result["target_routing"]["category_counts"] == {
        expected_category: 1
    }
    serialized = repr(result)
    for secret in (
        _POST_STAGE_TARGET_SUBJECT,
        quote(_POST_STAGE_TARGET_SUBJECT, safe=""),
        "誤った主題",
        quote("誤った主題", safe=""),
        "example.test",
    ):
        assert secret not in serialized


def test_run_live_execution_rejects_wrong_declared_crawler_route(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.script_runtime import loader
    from webarchiver.site_ai import package_lineage

    url = "https://example.test/works/1"
    manifest = _runtime_manifest(url, with_plan=False)
    monkeypatch.setattr(package_lineage, "load_package_manifest", lambda _path: manifest)
    monkeypatch.setattr(
        loader,
        "load_script_module",
        lambda _path: SimpleNamespace(route_url=lambda _url: "1.py"),
    )

    class _NoQueryDb:
        def query(self, *_entities):
            raise AssertionError("invalid declaration coverage must fail before execution")

    result = benchmark.run_live_execution(
        _NoQueryDb(),
        paths=SimpleNamespace(),
        apex_hostname="example.test",
        service_result={
            "script_folder": {
                "folder_path": str(tmp_path),
                "script_id": 9,
                "site_package_id": 1,
            }
        },
        args=Namespace(proxy=None),
        passive_entry_capture_ids=[41],
    )

    assert result["reason"] == "invalid_live_check_coverage"
    assert result["passed"] is False
    assert result["issues"] == [
        "work-list:route='1.py',expected='0.py'",
    ]


@pytest.mark.parametrize(
    ("extra_crawler", "passive_entry_capture_ids", "expected_issue"),
    [
        (True, [41], "uncovered_crawlers:1.py"),
        (False, [41, 42], "uncovered_passive_entry_captures:42"),
    ],
    ids=("uncovered-crawler", "uncovered-passive-entry-capture"),
)
def test_run_live_execution_requires_complete_declaration_coverage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    extra_crawler: bool,
    passive_entry_capture_ids: list[int],
    expected_issue: str,
) -> None:
    from webarchiver.script_runtime import loader
    from webarchiver.site_ai import package_lineage
    from webarchiver.site_ai.contracts import CrawlerArtifactManifest

    url = "https://example.test/works/1"
    manifest = _runtime_manifest(url, with_plan=False)
    if extra_crawler:
        manifest.crawlers.append(
            CrawlerArtifactManifest(
                script_id=10,
                script="1.py",
                codec="1.codec.html",
            )
        )
    monkeypatch.setattr(package_lineage, "load_package_manifest", lambda _path: manifest)
    monkeypatch.setattr(
        loader,
        "load_script_module",
        lambda _path: SimpleNamespace(route_url=lambda _url: "0.py"),
    )

    class _NoQueryDb:
        def query(self, *_entities):
            raise AssertionError("incomplete declaration coverage must fail before execution")

    result = benchmark.run_live_execution(
        _NoQueryDb(),
        paths=SimpleNamespace(),
        apex_hostname="example.test",
        service_result={
            "script_folder": {
                "folder_path": str(tmp_path),
                "script_id": 9,
            }
        },
        args=Namespace(proxy=None),
        passive_entry_capture_ids=passive_entry_capture_ids,
    )

    assert result["reason"] == "invalid_live_check_coverage"
    assert result["passed"] is False
    assert result["issues"] == [expected_issue]


class _LiveExecutionDb(_LiveAuditDb):
    def __init__(
        self,
        *,
        apex,
        script,
        records,
        plan_states,
        source_captures,
        latest_capture,
        url,
        apex_urls=(),
    ):
        super().__init__(
            source_captures=source_captures,
            latest_capture=latest_capture,
            url=url,
        )
        self.apex = apex
        self.script = script
        self.records = records
        self.plan_states = plan_states
        self.apex_urls = list(apex_urls)

    def query(self, *entities):
        entity_name = getattr(entities[0], "__name__", "")
        if entity_name == "ApexDomain":
            return _StaticQuery(one=self.apex)
        if entity_name == "CrawlerScript":
            return _StaticQuery(one=self.script)
        if entity_name == "SiteAiRecordView":
            return _StaticQuery(self.records)
        if entity_name == "CrawlPlan":
            return _StaticQuery(self.plan_states)
        if entity_name == "GetUrl":
            return _StaticQuery(self.apex_urls)
        return super().query(*entities)

    def flush(self):
        return None

    def commit(self):
        return None

    def rollback(self):
        return None


def test_run_live_execution_requires_plan_last_run_timestamp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.application import crawl_plans, script_execution
    from webarchiver.capture import proxy_context
    from webarchiver.db.enums import ScriptStatus
    from webarchiver.script_runtime import loader
    from webarchiver.site_ai import package_lineage

    url = "https://example.test/works/1"
    manifest = _runtime_manifest(url, with_plan=True)
    monkeypatch.setattr(package_lineage, "load_package_manifest", lambda _path: manifest)
    monkeypatch.setattr(
        benchmark,
        "_runtime_enrichment_fields_by_crawler",
        lambda *_args, **_kwargs: {"0.py": ()},
    )
    monkeypatch.setattr(
        loader,
        "load_script_module",
        lambda _path: SimpleNamespace(route_url=lambda _url: "0.py"),
    )
    monkeypatch.setattr(proxy_context, "use_capture_proxy", lambda _proxy: nullcontext())

    class _ExecutionService:
        def _site_ai_execution(self):
            return self

        def execute_controlled_apex(self, *_args, **_kwargs):
            return SimpleNamespace(
                package_id=1,
                trial_run_id=1,
                script_id=9,
            )

    class _PlanRunner:
        def __init__(self, **_kwargs):
            pass

        def run_plan_id(self, *_args, **_kwargs):
            return SimpleNamespace(status="completed", error=None)

    monkeypatch.setattr(script_execution, "ScriptExecutionService", _ExecutionService)
    monkeypatch.setattr(crawl_plans, "PlanRunner", _PlanRunner)
    monkeypatch.setattr(
        crawl_plans,
        "register_plan",
        lambda *_args, **_kwargs: SimpleNamespace(id=1),
    )

    now = datetime.now(UTC)
    db = _LiveExecutionDb(
        apex=SimpleNamespace(id=1, apex_hostname="example.test", route_script_id=9),
        script=SimpleNamespace(status=ScriptStatus.ACTIVE, is_active=True),
        records=[_record(url, record_json={"title": "One"}, created_at=now)],
        plan_states=[
            SimpleNamespace(
                id=1,
                entrypoint="plans.py:incremental",
                status="active",
                interval_seconds=60,
                last_run_at=None,
                next_run_at=now,
                consecutive_failures=0,
            )
        ],
        source_captures=[_capture(41)],
        latest_capture=_capture(99),
        url=url,
    )

    result = benchmark.run_live_execution(
        db,
        paths=SimpleNamespace(),
        apex_hostname="example.test",
        service_result={
            "script_folder": {
                "folder_path": str(tmp_path),
                "script_id": 9,
                "site_package_id": 1,
            }
        },
        args=Namespace(proxy=None),
        passive_entry_capture_ids=[41],
    )

    assert result["crawl_plans"][0]["last_run_at"] is None
    assert result["passed"] is False
    assert result["status"] == "failed"


@pytest.mark.parametrize(
    ("plan_effect", "expected_evidence"),
    [
        ("fetch_only", False),
        ("custom_table_insert", True),
        # §18.20 item 5: URL discovery alone is not archival evidence — a
        # plan slice must land a capture, a record delta, or a durable
        # entity-table write.
        ("new_apex_url", False),
    ],
)
def test_run_live_execution_requires_durable_plan_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    plan_effect: str,
    expected_evidence: bool,
) -> None:
    from webarchiver.application import crawl_plans, script_execution
    from webarchiver.capture import proxy_context
    from webarchiver.db.enums import ScriptStatus
    from webarchiver.script_runtime import loader
    from webarchiver.script_runtime.plan_progress import report_plan_progress
    from webarchiver.site_ai import package_lineage

    url = "https://example.test/works/1"
    manifest = _runtime_manifest(url, with_plan=True)
    monkeypatch.setattr(package_lineage, "load_package_manifest", lambda _path: manifest)
    monkeypatch.setattr(
        benchmark,
        "_runtime_enrichment_fields_by_crawler",
        lambda *_args, **_kwargs: {"0.py": ()},
    )
    monkeypatch.setattr(
        loader,
        "load_script_module",
        lambda _path: SimpleNamespace(route_url=lambda _url: "0.py"),
    )
    monkeypatch.setattr(proxy_context, "use_capture_proxy", lambda _proxy: nullcontext())

    now = datetime.now(UTC)
    plan_state = SimpleNamespace(
        id=1,
        route_script_id=9,
        entrypoint="plans.py:incremental",
        status="active",
        interval_seconds=60,
        last_run_at=None,
        next_run_at=now,
        consecutive_failures=0,
    )
    db = _LiveExecutionDb(
        apex=SimpleNamespace(id=1, apex_hostname="example.test", route_script_id=9),
        script=SimpleNamespace(status=ScriptStatus.ACTIVE, is_active=True),
        records=[
            _record(
                url,
                record_json={"title": "stale"},
                created_at=now,
            )
        ],
        plan_states=[plan_state],
        source_captures=[_capture(41)],
        latest_capture=_capture(99),
        url=url,
        apex_urls=[SimpleNamespace(id=1, is_deleted=False)],
    )

    class _ExecutionService:
        def _site_ai_execution(self):
            return self

        def execute_controlled_apex(self, *_args, **_kwargs):
            captured_at = datetime.now(UTC)
            db.latest_capture = _capture(
                100,
                started_at=captured_at,
                finished_at=captured_at,
            )
            db.records.append(
                _record(
                    url,
                    record_json={
                        "title": "fresh",
                        "crawl_time": unix_seconds(captured_at),
                        "source_capture_id": 100,
                    },
                    created_at=captured_at,
                    record_id=2,
                )
            )
            return SimpleNamespace(package_id=1, trial_run_id=1)

    class _PlanRunner:
        def __init__(self, **_kwargs):
            pass

        def run_plan_id(self, runtime_db, *_args, **_kwargs):
            ran_at = datetime.now(UTC)
            plan_state.last_run_at = ran_at
            plan_state.next_run_at = ran_at.replace(microsecond=ran_at.microsecond) + benchmark.timedelta(
                seconds=60
            )
            if plan_effect == "custom_table_insert":
                report_plan_progress("table_insert")
            elif plan_effect == "new_apex_url":
                runtime_db.apex_urls.append(SimpleNamespace(id=2, is_deleted=False))
            return SimpleNamespace(
                status="rescheduled",
                error=None,
                fetches=1 if plan_effect == "fetch_only" else 0,
            )

    monkeypatch.setattr(script_execution, "ScriptExecutionService", _ExecutionService)
    monkeypatch.setattr(crawl_plans, "PlanRunner", _PlanRunner)
    monkeypatch.setattr(crawl_plans, "register_plan", lambda *_args, **_kwargs: plan_state)

    result = benchmark.run_live_execution(
        db,
        paths=SimpleNamespace(),
        apex_hostname="example.test",
        service_result={
            "script_folder": {
                "folder_path": str(tmp_path),
                "script_id": 9,
                "site_package_id": 1,
            }
        },
        args=Namespace(proxy=None),
        passive_entry_capture_ids=[41],
    )

    plan_run = result["plan_runs"][0]
    assert plan_run["evidence_ok"] is expected_evidence
    assert result["active_crawl_gate"]["worthwhile"] is True
    assert result["active_crawl_gate"]["passed"] is expected_evidence
    assert result["passed"] is expected_evidence
    if plan_effect == "fetch_only":
        assert plan_run["fetches"] == 1
        assert plan_run["new_capture_ids"] == []
        assert plan_run["new_url_ids"] == []
        assert plan_run["record_delta"] is False
        assert plan_run["durable_progress_kind_counts"] == {}
    elif plan_effect == "custom_table_insert":
        assert plan_run["durable_progress_kind_counts"] == {"table_insert": 1}
    else:
        assert plan_run["new_url_ids"] == [2]


def test_run_live_execution_rejects_empty_outcome_and_stale_records(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.application import script_execution
    from webarchiver.capture import proxy_context
    from webarchiver.script_runtime import loader
    from webarchiver.site_ai import package_lineage

    url = "https://example.test/works/1"
    monkeypatch.setattr(
        package_lineage,
        "load_package_manifest",
        lambda _path: _runtime_manifest(url, with_plan=False),
    )
    monkeypatch.setattr(
        benchmark,
        "_runtime_enrichment_fields_by_crawler",
        lambda *_args, **_kwargs: {"0.py": ()},
    )
    monkeypatch.setattr(
        loader,
        "load_script_module",
        lambda _path: SimpleNamespace(route_url=lambda _url: "0.py"),
    )
    monkeypatch.setattr(proxy_context, "use_capture_proxy", lambda _proxy: nullcontext())

    class _ExecutionService:
        def _site_ai_execution(self):
            return self

        def execute_controlled_apex(self, *_args, **_kwargs):
            return None

    monkeypatch.setattr(script_execution, "ScriptExecutionService", _ExecutionService)
    old = datetime.now(UTC).replace(microsecond=0)
    db = _LiveExecutionDb(
        apex=SimpleNamespace(id=1, apex_hostname="example.test", route_script_id=9),
        script=None,
        records=[_record(url, record_json={"title": "stale"}, created_at=old)],
        plan_states=[],
        source_captures=[_capture(41)],
        latest_capture=_capture(99, started_at=old, finished_at=old),
        url=url,
    )

    result = benchmark.run_live_execution(
        db,
        paths=SimpleNamespace(),
        apex_hostname="example.test",
        service_result={
            "script_folder": {
                "folder_path": str(tmp_path),
                "script_id": 9,
                "site_package_id": 1,
            }
        },
        args=Namespace(proxy=None),
        passive_entry_capture_ids=[41],
    )

    assert result["captures"][0]["status"] == "failed"
    assert result["captures"][0]["reason"] == "blocked_or_empty_execution"
    assert result["stored_record_count"] == 0
    assert result["passed"] is False


def test_run_live_execution_preserves_trial_failure_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.application import script_execution
    from webarchiver.application.script_execution_types import TrialExecutionError
    from webarchiver.capture import proxy_context
    from webarchiver.script_runtime import loader
    from webarchiver.site_ai import package_lineage

    url = "https://example.test/works/1"
    monkeypatch.setattr(
        package_lineage,
        "load_package_manifest",
        lambda _path: _runtime_manifest(url, with_plan=False),
    )
    monkeypatch.setattr(
        benchmark,
        "_runtime_enrichment_fields_by_crawler",
        lambda *_args, **_kwargs: {"0.py": ()},
    )
    monkeypatch.setattr(
        loader,
        "load_script_module",
        lambda _path: SimpleNamespace(route_url=lambda _url: "0.py"),
    )
    monkeypatch.setattr(proxy_context, "use_capture_proxy", lambda _proxy: nullcontext())
    old = datetime.now(UTC).replace(microsecond=0)
    db = _LiveExecutionDb(
        apex=SimpleNamespace(id=1, apex_hostname="example.test", route_script_id=9),
        script=None,
        records=[],
        plan_states=[],
        source_captures=[_capture(41)],
        latest_capture=_capture(99, started_at=old, finished_at=old),
        url=url,
    )

    class _ExecutionService:
        def _site_ai_execution(self):
            return self

        def execute_controlled_apex(self, *_args, **_kwargs):
            raise TrialExecutionError(
                package_id=1,
                trial_run_id=1,
                url=url,
                error_kind="structure_assert_fail",
                failure_message="codec structural assert failed: drift",
                evidence={"status": "drift", "drift_total": 2},
            )

    monkeypatch.setattr(script_execution, "ScriptExecutionService", _ExecutionService)
    result = benchmark.run_live_execution(
        db,
        paths=SimpleNamespace(),
        apex_hostname="example.test",
        service_result={
            "script_folder": {
                "folder_path": str(tmp_path),
                "script_id": 9,
                "site_package_id": 1,
            }
        },
        args=Namespace(proxy=None),
        passive_entry_capture_ids=[41],
    )

    capture = result["captures"][0]
    assert capture["failure_kind"] == "structure_assert_fail"
    assert capture["failure_message"] == "codec structural assert failed: drift"
    assert capture["failure_evidence"] == {"status": "drift", "drift_total": 2}


def test_run_live_execution_waits_and_retries_rate_limit_defer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.application import script_execution
    from webarchiver.capture import proxy_context
    from webarchiver.capture.politeness import RateLimitDeferred
    from webarchiver.script_runtime import loader
    from webarchiver.script_runtime.contracts import RateLimitDecision
    from webarchiver.site_ai import package_lineage

    url = "https://example.test/works/1"
    monkeypatch.setattr(
        package_lineage,
        "load_package_manifest",
        lambda _path: _runtime_manifest(url, with_plan=False),
    )
    monkeypatch.setattr(
        benchmark,
        "_runtime_enrichment_fields_by_crawler",
        lambda *_args, **_kwargs: {"0.py": ()},
    )
    monkeypatch.setattr(
        loader,
        "load_script_module",
        lambda _path: SimpleNamespace(route_url=lambda _url: "0.py"),
    )
    monkeypatch.setattr(proxy_context, "use_capture_proxy", lambda _proxy: nullcontext())
    waits: list[float] = []
    monkeypatch.setattr(benchmark.time, "sleep", waits.append)
    old = datetime.now(UTC).replace(microsecond=0)
    db = _LiveExecutionDb(
        apex=SimpleNamespace(id=1, apex_hostname="example.test", route_script_id=9),
        script=None,
        records=[],
        plan_states=[],
        source_captures=[_capture(41)],
        latest_capture=_capture(99, started_at=old, finished_at=old),
        url=url,
    )

    class _ExecutionService:
        calls = 0

        def _site_ai_execution(self):
            return self

        def execute_controlled_apex(self, *_args, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                raise RateLimitDeferred(
                    RateLimitDecision(1, False, False, 2.5, cost=10),
                    0,
                )
            now = datetime.now(UTC)
            db.latest_capture = _capture(100, started_at=now, finished_at=now)
            db.records.append(
                _record(
                    url,
                    record_json={
                        "title": "fresh",
                        "crawl_time": unix_seconds(now),
                        "source_capture_id": 100,
                    },
                    created_at=now,
                    record_id=2,
                )
            )
            return SimpleNamespace(package_id=1, trial_run_id=1)

    monkeypatch.setattr(script_execution, "ScriptExecutionService", _ExecutionService)
    result = benchmark.run_live_execution(
        db,
        paths=SimpleNamespace(),
        apex_hostname="example.test",
        service_result={
            "script_folder": {
                "folder_path": str(tmp_path),
                "script_id": 9,
                "site_package_id": 1,
            }
        },
        args=Namespace(proxy=None),
        passive_entry_capture_ids=[41],
    )

    capture = result["captures"][0]
    assert waits == [2.5]
    assert capture["status"] == "ok"
    assert capture["attempt_count"] == 2
    assert capture["rate_limit_wait_seconds"] == 2.5
    assert capture["rate_limit_deferrals"] == [
        {"attempt": 1, "retry_after_seconds": 2.5, "sent_count": 0}
    ]
    assert result["passed"] is True


def test_run_live_execution_accepts_only_same_run_capture_and_record_deltas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.application import script_execution
    from webarchiver.capture import proxy_context
    from webarchiver.script_runtime import loader
    from webarchiver.site_ai import package_lineage

    url = _POST_STAGE_TARGET_ENTRY
    monkeypatch.setattr(
        package_lineage,
        "load_package_manifest",
        lambda _path: _runtime_manifest(url, with_plan=False),
    )
    monkeypatch.setattr(
        benchmark,
        "_runtime_enrichment_fields_by_crawler",
        lambda *_args, **_kwargs: {"0.py": ()},
    )
    monkeypatch.setattr(
        loader,
        "load_script_module",
        lambda _path: SimpleNamespace(route_url=_post_stage_structural_router),
    )
    monkeypatch.setattr(proxy_context, "use_capture_proxy", lambda _proxy: nullcontext())
    old = datetime.now(UTC).replace(microsecond=0)
    db = _LiveExecutionDb(
        apex=SimpleNamespace(
            id=1,
            apex_hostname="example.test",
            route_script_id=9,
            notes_json={
                "site_ai_entry_urls": [_POST_STAGE_TARGET_ENTRY],
                "site_ai_subject_term": _POST_STAGE_TARGET_SUBJECT,
            },
        ),
        script=None,
        records=[_record(url, record_json={"title": "stale"}, created_at=old)],
        plan_states=[],
        source_captures=[_capture(41)],
        latest_capture=_capture(99, started_at=old, finished_at=old),
        url=url,
    )

    class _ExecutionService:
        def _site_ai_execution(self):
            return self

        def execute_controlled_apex(self, *_args, **_kwargs):
            now = datetime.now(UTC)
            db.latest_capture = _capture(100, started_at=now, finished_at=now)
            db.records.append(
                _record(
                    url,
                    record_json={
                        "title": "fresh",
                        "crawl_time": unix_seconds(now),
                        "source_capture_id": 100,
                    },
                    created_at=now,
                    record_id=2,
                )
            )
            return SimpleNamespace(package_id=1, trial_run_id=1)

    monkeypatch.setattr(script_execution, "ScriptExecutionService", _ExecutionService)
    result = benchmark.run_live_execution(
        db,
        paths=SimpleNamespace(),
        apex_hostname="example.test",
        service_result={
            "script_folder": {
                "folder_path": str(tmp_path),
                "script_id": 9,
                "site_package_id": 1,
            }
        },
        args=Namespace(proxy=None),
        passive_entry_capture_ids=[41],
    )

    assert result["captures"][0]["capture_ids"] == [100]
    assert result["stored_record_count"] == 1
    assert result["sample_record"]["title"] == "fresh"
    assert result["target_routing"]["passed"] is True
    assert result["target_routing"]["generalized_probe_count"] == 1
    assert _POST_STAGE_TARGET_SUBJECT not in repr(result["target_routing"])
    assert result["passed"] is True


def test_run_live_execution_commits_trial_failure_finalize(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§18.20 item 5: a TrialExecutionError must persist the recorded trial
    failure (commit), not roll it back into staging/running/not_evaluated."""
    from webarchiver.application import script_execution
    from webarchiver.application.script_execution_types import TrialExecutionError
    from webarchiver.capture import proxy_context
    from webarchiver.script_runtime import loader
    from webarchiver.site_ai import package_lineage

    url = "https://example.test/works/1"
    monkeypatch.setattr(
        package_lineage,
        "load_package_manifest",
        lambda _path: _runtime_manifest(url, with_plan=False),
    )
    monkeypatch.setattr(
        benchmark,
        "_runtime_enrichment_fields_by_crawler",
        lambda *_args, **_kwargs: {"0.py": ()},
    )
    monkeypatch.setattr(
        loader,
        "load_script_module",
        lambda _path: SimpleNamespace(route_url=lambda _url: "0.py"),
    )
    monkeypatch.setattr(proxy_context, "use_capture_proxy", lambda _proxy: nullcontext())
    old = datetime.now(UTC).replace(microsecond=0)
    db = _LiveExecutionDb(
        apex=SimpleNamespace(id=1, apex_hostname="example.test", route_script_id=9),
        script=None,
        records=[],
        plan_states=[],
        source_captures=[_capture(41)],
        latest_capture=_capture(99, started_at=old, finished_at=old),
        url=url,
    )
    commits: list[bool] = []
    rollbacks: list[bool] = []
    db.commit = lambda: commits.append(True)
    db.rollback = lambda: rollbacks.append(True)

    class _ExecutionService:
        def _site_ai_execution(self):
            return self

        def execute_controlled_apex(self, *_args, **_kwargs):
            raise TrialExecutionError(
                package_id=1,
                trial_run_id=1,
                url=url,
                error_kind="record_assert_fail",
                failure_message="record_view body is empty",
                evidence={"status": "record_assert_fail"},
            )

    monkeypatch.setattr(script_execution, "ScriptExecutionService", _ExecutionService)
    result = benchmark.run_live_execution(
        db,
        paths=SimpleNamespace(),
        apex_hostname="example.test",
        service_result={
            "script_folder": {
                "folder_path": str(tmp_path),
                "script_id": 9,
                "site_package_id": 1,
            }
        },
        args=Namespace(proxy=None),
        passive_entry_capture_ids=[41],
    )

    assert commits, "trial failure finalize must be committed"
    assert not rollbacks
    assert result["passed"] is False
    assert result["finalize_consistent"] is False or result["finalize_state"] == {
        "status": "unavailable"
    }
