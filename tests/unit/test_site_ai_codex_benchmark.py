from __future__ import annotations

import json
from argparse import Namespace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scripts import benchmark_site_ai_codex as benchmark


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


def test_parser_allows_only_the_site_ai_codex_model_allowlist() -> None:
    assert benchmark.build_parser().parse_args(["--model", "gpt-5.6-terra"]).model == "gpt-5.6-terra"
    assert benchmark.build_parser().parse_args(["--model", "gpt-5.6-sol"]).model == "gpt-5.6-sol"

    with pytest.raises(SystemExit):
        benchmark.build_parser().parse_args(["--model", "gpt-5.6-unknown"])


def test_configured_environment_sets_and_restores_explicit_model(tmp_path: Path, monkeypatch) -> None:
    repo = Path(__file__).resolve().parents[2]
    paths = benchmark.build_evaluation_paths(
        repo_root=repo,
        evaluation_id="model-env-test",
        workspace_root=str(tmp_path / "runtime"),
        output=str(tmp_path / "report.json"),
    )
    monkeypatch.setenv(benchmark.SITE_AI_CODEX_MODEL_ENV, "gpt-5.6-sol")

    with benchmark.configured_environment(
        paths,
        proxy=None,
        timeout_seconds=None,
        model="gpt-5.6-terra",
    ):
        assert benchmark.os.environ[benchmark.SITE_AI_CODEX_MODEL_ENV] == "gpt-5.6-terra"

    assert benchmark.os.environ[benchmark.SITE_AI_CODEX_MODEL_ENV] == "gpt-5.6-sol"


def test_proxy_audit_records_endpoint_without_credentials() -> None:
    assert benchmark.proxy_audit(None) == {"configured": False}
    assert benchmark.proxy_audit("http://user:secret@127.0.0.1:20171") == {
        "configured": True,
        "scheme": "http",
        "hostname": "127.0.0.1",
        "port": 20171,
        "credentials_present": True,
    }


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
    assert result["model"]["model"] == "gpt-5.6-terra"
    assert result["model"]["reasoning_effort"] == "xhigh"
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
    assert result["prompt"]["generation_guide_version"] == benchmark.GENERATION_GUIDE_VERSION
    assert len(result["prompt"]["select_sha256"]) == 64
    assert len(result["prompt"]["write_sha256"]) == 64
    assert len(result["prompt"]["generation_guide_content_sha256"]) == 64

    monkeypatch.setenv(benchmark.SITE_AI_CODEX_MODEL_ENV, "gpt-5.6-unknown")
    invalid = benchmark.build_evaluation_preflight(
        paths,
        fixture_manifest={"visible_page_count": 1, "page_ids_disjoint": True},
    )
    assert invalid["status"] == "not_ready"
    assert invalid["checks"]["selected_model_allowed"] is False
    assert invalid["model"]["selection_valid"] is False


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
    assert not paths.workspace_root.exists()


def test_atomic_report_replaces_target_without_leaving_temporary_file(tmp_path: Path) -> None:
    output = tmp_path / "reports" / "result.json"
    benchmark.write_json_atomic(output, {"status": "first"})
    benchmark.write_json_atomic(output, {"status": "second"})

    assert json.loads(output.read_text(encoding="utf-8")) == {"status": "second"}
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
            from webarchiver.db.models import Artifact, GetCapture, GetUrl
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
            "agent_generation": {"agent": {"elapsed_seconds": 10.0, "tool_call_count": 4, "usage": {"total_tokens": 100}, "validation_revisions": 1, "repair_protocol_retry_count": 0, "repair_scope_retry_count": 1, "repair_scope_failure_count": 1, "write_restart_count": 0}},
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
            "agent_generation": {"agent": {"elapsed_seconds": 8.0, "tool_call_count": 3, "usage": {"total_tokens": 80}, "validation_revisions": 0, "repair_protocol_retry_count": 1, "repair_scope_retry_count": 3, "repair_scope_failure_count": 1, "write_restart_count": 1}},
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
    assert comparison["metrics"]["repair_protocol_retry_count"]["delta"] == 1
    assert comparison["metrics"]["repair_scope_retry_count"] == {
        "baseline": 1,
        "current": 3,
        "delta": 2,
    }
    assert comparison["metrics"]["repair_scope_failure_count"]["delta"] == 0
    assert comparison["metrics"]["write_restart_count"]["delta"] == 1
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


def test_write_bootstrap_and_workflow_metrics_separate_supervisor_from_llm(
    tmp_path: Path,
) -> None:
    audit = tmp_path / "supervisor_events.jsonl"
    events = [
        {
            "event": "write_bootstrap",
            "status": "started",
            "bootstrap_id": "lease-1",
            "codec_path": "0.codec.html",
            "capture_count": 0,
            "induction_attempt_count": 0,
            "elapsed_seconds": 0.01,
            "reused": False,
        },
        {
            "event": "write_bootstrap",
            "status": "induced",
            "bootstrap_id": "lease-1",
            "codec_path": "0.codec.html",
            "codec_sha256": "a" * 64,
            "capture_count": 5,
            "induction_attempt_count": 1,
            "elapsed_seconds": 0.5,
            "reused": False,
        },
        {
            "event": "write_bootstrap",
            "status": "complete",
            "bootstrap_id": "lease-1",
            "codec_path": "0.codec.html",
            "codec_sha256": "a" * 64,
            "capture_count": 5,
            "induction_attempt_count": 1,
            "elapsed_seconds": 0.8,
            "evidence_bytes": 4096,
            "reused": False,
        },
    ]
    audit.write_text(
        "".join(json.dumps(event) + "\n" for event in events),
        encoding="utf-8",
    )

    bootstrap = benchmark.write_bootstrap_summary(audit)
    workflow = benchmark.summarize_generation_workflow(
        {"agent": {"tool_name_counts": {"validate_codec": 1}}},
        {"write_bootstrap": bootstrap},
    )

    assert bootstrap["status_counts"] == {
        "complete": 1,
        "induced": 1,
        "started": 1,
    }
    assert bootstrap["supervisor_induction_attempt_count"] == 1
    assert bootstrap["exactly_one_induction_per_completed_lease"] is True
    assert bootstrap["leases"][0]["evidence_bytes"] == 4096
    assert workflow == {
        "profile": "webarchiver-site-ai-generation-workflow-v1",
        "validation_revisions": 0,
        "validation_failure_count": 0,
        "repair_stall_retry_count": 0,
        "repair_stall_failure_count": 0,
        "repair_scope_retry_count": 0,
        "repair_scope_failure_count": 0,
        "supervisor_induction_attempt_count": 1,
        "llm_induction_attempt_count": 0,
        "llm_reinduction_attempt_free": True,
        "bootstrap_completed_lease_count": 1,
        "bootstrap_exactly_one_induction_per_completed_lease": True,
        "bootstrap_elapsed_seconds": 0.8,
    }

    failed_workflow = benchmark.summarize_generation_workflow(
        None,
        {"write_bootstrap": bootstrap},
        agent_error={
            "transport_metrics": {"tool_name_counts": {"induce_page_codec": 1}}
        },
    )
    assert failed_workflow["llm_induction_attempt_count"] == 1
    assert failed_workflow["llm_reinduction_attempt_free"] is False
    empty_workflow = benchmark.summarize_generation_workflow(None, None)
    assert empty_workflow["validation_revisions"] == 0
    assert empty_workflow["validation_failure_count"] == 0


def test_failed_real_evaluation_keeps_agent_and_bootstrap_metrics(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    audit_dir = run_dir / "audit"
    audit_dir.mkdir(parents=True)
    (audit_dir / "supervisor_events.jsonl").write_text(
        json.dumps(
            {
                "event": "write_bootstrap",
                "status": "induced",
                "bootstrap_id": "lease-1",
                "induction_attempt_count": 1,
                "elapsed_seconds": 0.4,
            }
        )
        + "\n",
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
            "validation_revisions": 2,
            "repair_stall_retry_count": 1,
            "repair_stall_failure_count": 1,
            "repair_scope_retry_count": 2,
            "repair_scope_failure_count": 1,
            "usage": {"total_tokens": 120},
            "tool_name_counts": {"validate_codec": 1},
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
    assert payload["workflow_metrics"]["validation_revisions"] == 2
    assert payload["workflow_metrics"]["repair_stall_retry_count"] == 1
    assert payload["workflow_metrics"]["repair_stall_failure_count"] == 1
    assert payload["agent_generation"]["agent"]["repair_scope_retry_count"] == 2
    assert payload["agent_generation"]["agent"]["repair_scope_failure_count"] == 1
    assert payload["workflow_metrics"]["repair_scope_retry_count"] == 2
    assert payload["workflow_metrics"]["repair_scope_failure_count"] == 1
    assert payload["workflow_metrics"]["supervisor_induction_attempt_count"] == 1
    assert payload["workflow_metrics"]["llm_induction_attempt_count"] == 0
    assert payload["agent_run"]["write_bootstrap"]["status_counts"] == {"induced": 1}


def test_write_bootstrap_completion_uses_last_lifecycle_status(tmp_path: Path) -> None:
    audit = tmp_path / "audit.jsonl"
    audit.write_text(
        "".join(
            json.dumps(event) + "\n"
            for event in (
                {
                    "event": "write_bootstrap",
                    "status": "complete",
                    "bootstrap_id": "lease-1",
                    "induction_attempt_count": 1,
                },
                {
                    "event": "write_bootstrap",
                    "status": "failed",
                    "bootstrap_id": "lease-1",
                    "induction_attempt_count": 1,
                },
            )
        ),
        encoding="utf-8",
    )

    summary = benchmark.write_bootstrap_summary(audit)

    assert summary["completed_lease_count"] == 0
    assert summary["exactly_one_induction_per_completed_lease"] is False
    assert summary["leases"][0]["last_status"] == "failed"


def test_agent_run_summarizes_author_prompt_and_validation_attempts(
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
                "event": "author_prompt",
                "status": "ok",
                "profile": "author-v1",
                "prompt_bytes": 900,
                "amplification_ratio": 0.9,
                "repetition_ratio": 0.01,
                "target_count": 5,
                "prompt_sha256": "a" * 64,
                "brief_sha256": "b" * 64,
                "max_prompt_bytes": 1200,
                "max_amplification_ratio": 1.08,
                "max_repetition_ratio": 0.12,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    for attempt, target_count in ((2, 1), (1, 3)):
        (output_dir / f"validation-attempt-{attempt}.json").write_text(
            json.dumps(
                {
                    "profile": "validation-v1",
                    "attempt": attempt,
                    "maximum_attempts": 3,
                    "error_kind": "DraftValidationError",
                    "issues": ["one", "two"],
                    "report": {
                        "repair_targets": [{}] * target_count,
                        "repair_targets_total": target_count,
                        "repair_targets_omitted": 0,
                    },
                }
            ),
            encoding="utf-8",
        )

    summary = benchmark.summarize_agent_run(run_dir)

    assert summary["author_prompt"]["event_count"] == 1
    assert summary["author_prompt"]["status_counts"] == {"ok": 1}
    assert summary["author_prompt"]["max_observed_prompt_bytes"] == 900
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
                "validation_revisions": 2,
                "repair_stall_retry_count": 1,
                "repair_stall_failure_count": 0,
                "repair_scope_retry_count": 3,
                "repair_scope_failure_count": 1,
            }
        },
        summary,
    )
    assert workflow["validation_revisions"] == 2
    assert workflow["validation_failure_count"] == 2
    assert workflow["repair_stall_retry_count"] == 1
    assert workflow["repair_stall_failure_count"] == 0
    assert workflow["repair_scope_retry_count"] == 3
    assert workflow["repair_scope_failure_count"] == 1


def test_comparison_reads_transport_metrics_from_legacy_failed_reports(
    tmp_path: Path,
) -> None:
    baseline = {
        "run": {
            "agent_generation": None,
            "agent_error": {
                "transport_metrics": {
                    "validation_revisions": 4,
                    "repair_stall_retry_count": 0,
                    "repair_scope_retry_count": 4,
                    "repair_scope_failure_count": 2,
                    "usage": {"total_tokens": 100},
                }
            },
            "agent_run": {
                "audit": {"event_name_counts": {"validation_attempt": 5}}
            },
        }
    }
    current = {
        "run": {
            "agent_generation": {
                "agent": {
                    "validation_revisions": 2,
                    "repair_stall_retry_count": 1,
                    "repair_scope_retry_count": 1,
                    "repair_scope_failure_count": 1,
                    "usage": {"total_tokens": 80},
                }
            },
            "workflow_metrics": {"validation_failure_count": 2},
        }
    }
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps(baseline), encoding="utf-8")

    comparison = benchmark.compare_with_baseline(current, path)

    assert comparison["metrics"]["validation_revisions"] == {
        "baseline": 4,
        "current": 2,
        "delta": -2,
    }
    assert comparison["metrics"]["repair_stall_retry_count"]["delta"] == 1
    assert comparison["metrics"]["repair_scope_retry_count"] == {
        "baseline": 4,
        "current": 1,
        "delta": -3,
    }
    assert comparison["metrics"]["repair_scope_failure_count"]["delta"] == -1
    assert comparison["metrics"]["total_tokens"]["delta"] == -20
    assert comparison["metrics"]["validation_failure_count"]["delta"] == -3


def test_comparison_keeps_new_scope_metrics_null_when_legacy_reports_omit_them(
    tmp_path: Path,
) -> None:
    baseline = {"run": {"agent_generation": {"agent": {}}}}
    current = {"run": {"agent_generation": {"agent": {}}}}
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps(baseline), encoding="utf-8")

    comparison = benchmark.compare_with_baseline(current, path)

    assert comparison["metrics"]["repair_scope_retry_count"] == {
        "baseline": None,
        "current": None,
        "delta": None,
    }
    assert comparison["metrics"]["repair_scope_failure_count"] == {
        "baseline": None,
        "current": None,
        "delta": None,
    }
