from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from scripts import benchmark_codec_repair
from webarchiver.site_ai import codec_repair_benchmark
from webarchiver.site_ai.codec_benchmark_datasets import BenchmarkGroup, BenchmarkPage
from webarchiver.site_ai.codec_repair_benchmark import (
    run_codec_repair_benchmark,
    run_codec_repair_group,
)
from webarchiver.site_ai.drift_hints import drift_hint
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.extract import AssertResult, DriftItem
from webarchiver.site_ai.template_tree.model import Hole, Template


def _fixed_page(page_id: str, value: str) -> BenchmarkPage:
    return BenchmarkPage(
        "swde",
        "camera/repair",
        page_id,
        (
            "<html><body><main>"
            f"<h1>Item {page_id}</h1><p>{value}</p>"
            "<footer>Stable footer</footer></main></body></html>"
        ),
    )


def test_repair_reinduces_all_history_without_regression() -> None:
    group = BenchmarkGroup(
        "swde",
        "camera/repair",
        (
            _fixed_page("0", "FROZEN"),
            _fixed_page("1", "FROZEN"),
            _fixed_page("2", "CHANGED"),
            _fixed_page("3", "ANOTHER"),
            _fixed_page("4", "FINAL-A"),
            _fixed_page("5", "FINAL-B"),
        ),
    )

    result = run_codec_repair_group(
        group,
        initial_induction_count=2,
        dev_count=2,
        final_count=2,
    )

    assert result["status"] == "ok"
    assert result["split_manifest"]["final_page_ids"] == ["4", "5"]
    assert result["split_manifest"]["final_test_untouched"] is True
    assert result["metrics"]["trigger_count"] == 1
    assert result["metrics"]["repair_success_count"] == 1
    assert result["metrics"]["historical_regression_count"] == 0
    assert result["metrics"]["zero_regression_repair_count"] == 1
    event = result["events"][0]
    assert event["triggered"] is True
    assert event["repair_success"] is True
    assert event["trigger_status_proposed"] == "ok"
    assert event["trigger_round_trip_proposed"] is True
    assert event["trigger_status_after"] == "ok"
    assert event["trigger_round_trip_after"] is True
    assert event["codec_churn"]["codec_changed"] is True
    assert event["codec_churn"]["literal_bytes_delta"] < 0
    assert event["drift_total_before"] == len(event["drift_before"])
    assert event["drift_total_before"] > 0
    assert event["drift_hint_before"] == drift_hint(event["drift_before"])
    assert len(event["drift_hint_before"]) <= 300
    assert result["events"][1]["triggered"] is False
    assert result["final_test"]["before"]["status_counts"] == {"drift": 2}
    assert result["final_test"]["after"]["status_counts"] == {"ok": 2}
    assert result["final_test"]["after"]["round_trip_passed"] == 2
    for page in result["final_test"]["before"]["pages"]:
        assert page["drift_total"] == len(page["drift"])
        assert page["drift_hint"] == drift_hint(page["drift"])
    for page in result["final_test"]["after"]["pages"]:
        assert page["drift"] == []
        assert page["drift_total"] == 0
        assert page["drift_hint"] == ""
    assert result["metrics"]["final_pass_count"] == 2
    assert result["metrics"]["final_pass_rate"] == 1.0
    assert result["metrics"]["trigger_drift_hint_count"] == 1
    assert 0 < result["metrics"]["trigger_drift_hint_p50_chars"] <= 300
    assert 0 < result["metrics"]["trigger_drift_hint_p95_chars"] <= 300
    assert 0 < result["metrics"]["trigger_drift_hint_max_chars"] <= 300
    assert result["metrics"]["final_drift_hint_count"] == 0
    assert result["final_test"]["comparison"]["net_improvement"] == 2
    assert result["final_test"]["comparison"]["regressed_count"] == 0
    assert result["initial"]["literal_bytes"] > result["final_state"]["literal_bytes"]


def test_repair_page_evidence_keeps_full_drift_and_compact_hint(monkeypatch) -> None:
    pages = (_fixed_page("0", "FROZEN"), _fixed_page("1", "FROZEN"))
    state = codec_repair_benchmark._induce_state(pages, codec_repair_benchmark.induce)
    drift = [
        DriftItem(
            f"region_{index}",
            "anchor",
            "anchor_missing",
            observed=f"observed-{index}",
            expected=f"expected-{index}",
        )
        for index in range(7)
    ]
    monkeypatch.setattr(
        codec_repair_benchmark,
        "assert_extract",
        lambda _plan, _html: AssertResult(status="drift", drift=drift),
    )

    evidence = codec_repair_benchmark._evaluate_page(
        state,
        pages[0],
        include_evidence=True,
    )

    assert evidence["drift"] == [item.to_json() for item in drift]
    assert evidence["drift_total"] == 7
    assert evidence["drift_hint"] == drift_hint(drift)
    assert len(evidence["drift_hint"]) <= 300
    assert "more in drift/drift_ref" in evidence["drift_hint"]


def test_final_before_is_evaluated_only_after_the_repair_stream(monkeypatch) -> None:
    group = BenchmarkGroup(
        "swde",
        "camera/final-order",
        (
            _fixed_page("0", "FROZEN"),
            _fixed_page("1", "FROZEN"),
            _fixed_page("2", "CHANGED"),
            _fixed_page("final", "UNTOUCHED-FINAL"),
        ),
    )
    induction_sizes: list[int] = []
    real_induce = codec_repair_benchmark.induce
    real_evaluate_page = codec_repair_benchmark._evaluate_page

    def recording_inducer(samples):
        materialized = list(samples)
        induction_sizes.append(len(materialized))
        return real_induce(materialized)

    def fail_on_final(state, page, *, include_evidence=False):
        if page.page_id == "final":
            raise RuntimeError("synthetic final holdout failure")
        return real_evaluate_page(state, page, include_evidence=include_evidence)

    monkeypatch.setattr(codec_repair_benchmark, "_evaluate_page", fail_on_final)

    with pytest.raises(RuntimeError, match="final holdout failure"):
        run_codec_repair_group(
            group,
            initial_induction_count=2,
            dev_count=1,
            final_count=1,
            inducer=recording_inducer,
        )

    assert induction_sizes == [2, 3]


def test_fixed_tail_final_pages_do_not_move_with_initial_k(monkeypatch) -> None:
    group = BenchmarkGroup(
        "swde",
        "camera/fixed-split",
        tuple(_fixed_page(str(index), f"Value {index}") for index in range(8)),
    )
    monkeypatch.setattr(
        codec_repair_benchmark,
        "load_swde_groups",
        lambda *_args, **_kwargs: [group],
    )

    k2 = run_codec_repair_benchmark(
        swde_root="unused",
        include_sites=(group.name,),
        initial_induction_count=2,
        dev_count=2,
        final_count=2,
    )
    k3 = run_codec_repair_benchmark(
        swde_root="unused",
        include_sites=(group.name,),
        initial_induction_count=3,
        dev_count=2,
        final_count=2,
    )

    assert k2["uses_real_llm"] is k3["uses_real_llm"] is False
    assert k2["profile"] == k3["profile"] == "webarchiver-codec-repair-v2"
    assert k2["configuration"]["final_test_moves_with_initial_k"] is False
    assert k2["configuration"]["codec_cardinality"] == "exactly_one_unified_codec"
    assert k2["configuration"]["form_preservation_gate"] == "all_existing_form_names"
    assert "form_split_definition" in k2["configuration"]
    assert "route_split_definition" not in k2["configuration"]
    assert "form_split_group_count" in k2["summary"]
    assert "route_split_group_count" not in k2["summary"]
    assert k2["summary"]["trigger_drift_hint_count"] >= 0
    assert k2["summary"]["trigger_drift_hint_p50_chars"] <= 300
    assert k2["summary"]["trigger_drift_hint_p95_chars"] <= 300
    assert k2["summary"]["trigger_drift_hint_max_chars"] <= 300
    assert "inducer" not in inspect.signature(run_codec_repair_benchmark).parameters
    assert k2["groups"][0]["split_manifest"]["final_page_ids"] == ["6", "7"]
    assert k3["groups"][0]["split_manifest"]["final_page_ids"] == ["6", "7"]
    assert k2["groups"][0]["split_manifest"]["final_content_sha256s"] == (
        k3["groups"][0]["split_manifest"]["final_content_sha256s"]
    )
    assert k2["groups"][0]["split_manifest"]["content_sha256_disjoint"] is True
    assert k2["groups"][0]["split_manifest"]["url_content_sha256_disjoint"] is True


def test_fixed_tail_split_rejects_same_content_under_different_page_ids() -> None:
    duplicate = _fixed_page("induction", "DUPLICATE")
    final_duplicate = BenchmarkPage(
        duplicate.dataset,
        duplicate.group,
        "different-final-id",
        duplicate.html,
        url=duplicate.url,
    )
    group = BenchmarkGroup(
        "swde",
        "camera/overlap",
        (
            duplicate,
            _fixed_page("other-induction", "OTHER"),
            _fixed_page("dev", "DEV"),
            final_duplicate,
        ),
    )

    with pytest.raises(ValueError, match="overlap by HTML content SHA-256"):
        run_codec_repair_group(
            group,
            initial_induction_count=2,
            dev_count=1,
            final_count=1,
        )


def _article(page_id: str) -> BenchmarkPage:
    return BenchmarkPage(
        "swde",
        "mixed/routes",
        page_id,
        f"<html><body><article><h1>Article {page_id}</h1><p>Story {page_id}</p></article></body></html>",
    )


def _table(page_id: str) -> BenchmarkPage:
    return BenchmarkPage(
        "swde",
        "mixed/routes",
        page_id,
        (
            "<html><body><table><tr><th>Name</th><th>Price</th></tr>"
            f"<tr><td>Product {page_id}</td><td>{page_id}</td></tr></table></body></html>"
        ),
    )


def _section(page_id: str) -> BenchmarkPage:
    return BenchmarkPage(
        "swde",
        "mixed/routes",
        page_id,
        (
            "<html><body><section><h2>"
            f"Panel {page_id}</h2><em>Detail {page_id}"
            "</em></section></body></html>"
        ),
    )


def _unified_form_template(
    form_names: tuple[str, ...],
    *,
    sample_count: int,
) -> Template:
    article = Template(parts=[
        "<article><h1>",
        Hole(field="article_title"),
        "</h1><p>",
        Hole(field="article_story"),
        "</p></article>",
    ])
    table = Template(parts=[
        "<table><tr><th>Name</th><th>Price</th></tr><tr><td>",
        Hole(field="product_name"),
        "</td><td>",
        Hole(field="product_price"),
        "</td></tr></table>",
    ])
    section = Template(parts=[
        "<section><h2>",
        Hole(field="panel_title"),
        "</h2><em>",
        Hole(field="panel_detail"),
        "</em></section>",
    ])
    forms = {
        "article": article,
        "article_v2": article,
        "table": table,
        "section": section,
    }
    return Template(
        parts=[
            "<html><body>",
            Hole(
                field="page",
                kind="oneof",
                arms=[(name, forms[name]) for name in form_names],
            ),
            "</body></html>",
        ],
        sample_count=sample_count,
    )


def test_multiple_page_types_share_one_unified_form_split_codec() -> None:
    group = BenchmarkGroup(
        "swde",
        "mixed/routes",
        (
            _article("a0"),
            _table("t0"),
            _article("a1"),
            _table("t1"),
            _article("a2"),
            _table("t2"),
        ),
    )

    result = run_codec_repair_group(
        group,
        initial_induction_count=4,
        dev_count=0,
        final_count=2,
    )

    assert result["status"] == "ok"
    assert result["initial"]["form_split"] is True
    assert result["metrics"]["form_split_observed"] is True
    assert result["final_state"]["form_split"] is True
    assert result["final_state"]["candidate_count"] == 1
    assert result["final_state"]["form_count"] == 2
    assert result["final_state"]["history_covered_count"] == 4
    assert result["final_state"]["page_form_coverage_count"] == 4
    assert result["final_state"]["page_form_coverage_rate"] == 1.0
    assert result["final_state"]["form_coverage_count"] == 2
    assert result["final_state"]["form_coverage_rate"] == 1.0
    assert sorted(result["final_state"]["form_selection_counts"].values()) == [2, 2]

    history = group.pages[:4]
    [template] = codec_repair_benchmark.induce(
        [{"html": page.html, "url": page.url} for page in history]
    )
    codec = to_codec_html(template)
    assert codec.count("{{#oneof ") == 1
    assert codec.count("{{#form ") == 2
    assert result["final_test"]["after"]["status_counts"] == {"ok": 2}
    assert result["final_test"]["after"]["round_trip_passed"] == 2
    selected_forms = {
        page["selected_form"] for page in result["final_test"]["after"]["pages"]
    }
    assert None not in selected_forms
    assert len(selected_forms) == 2
    for state_summary in (result["initial"], result["final_state"]):
        assert "route_split" not in state_summary
        assert "primary_candidate_index" not in state_summary
        assert "candidate_coverage_counts" not in state_summary
    for page in result["final_test"]["after"]["pages"]:
        assert "selected_candidate" not in page
        assert "candidate_statuses" not in page


def test_unknown_structure_triggers_form_uncovered_and_adds_a_form() -> None:
    group = BenchmarkGroup(
        "swde",
        "mixed/routes",
        (
            _article("article-initial"),
            _table("table-initial"),
            _section("section-dev"),
            _section("section-final"),
        ),
    )

    def expanding_inducer(samples) -> list[Template]:
        materialized = list(samples)
        form_names = (
            ("article", "table")
            if len(materialized) == 2
            else ("article", "table", "section")
        )
        return [_unified_form_template(form_names, sample_count=len(materialized))]

    result = run_codec_repair_group(
        group,
        initial_induction_count=2,
        dev_count=1,
        final_count=1,
        inducer=expanding_inducer,
    )

    event = result["events"][0]
    assert result["status"] == "ok"
    assert event["triggered"] is True
    assert event["trigger_reason"] == "form_uncovered"
    assert event["selected_form_before"] is None
    assert event["form_uncovered_before"] is True
    assert event["selected_form_proposed"] == "section"
    assert event["form_uncovered_proposed"] is False
    assert event["selected_form_after"] == "section"
    assert event["old_forms_preserved"] is True
    assert event["form_names_before"] == ["article", "table"]
    assert event["form_names_proposed"] == ["article", "table", "section"]
    assert event["form_names_after"] == ["article", "table", "section"]
    assert event["codec_churn"]["form_names_added"] == ["section"]
    assert event["codec_churn"]["form_names_removed"] == []
    assert result["metrics"]["form_uncovered_trigger_count"] == 1
    assert result["final_state"]["candidate_count"] == 1
    assert result["final_state"]["form_count"] == 3
    assert result["final_state"]["form_names"] == ["article", "table", "section"]
    assert result["final_state"]["page_form_coverage_rate"] == 1.0
    [final_page] = result["final_test"]["after"]["pages"]
    assert final_page["selected_form"] == "section"
    assert final_page["passes"] is True


def test_repair_rejects_a_codec_that_renames_an_existing_form() -> None:
    group = BenchmarkGroup(
        "swde",
        "mixed/routes",
        (
            _article("article-initial"),
            _table("table-initial"),
            _section("section-dev"),
            _article("article-final"),
        ),
    )

    def renaming_inducer(samples) -> list[Template]:
        materialized = list(samples)
        form_names = (
            ("article", "table")
            if len(materialized) == 2
            else ("article_v2", "table", "section")
        )
        return [_unified_form_template(form_names, sample_count=len(materialized))]

    result = run_codec_repair_group(
        group,
        initial_induction_count=2,
        dev_count=1,
        final_count=1,
        inducer=renaming_inducer,
    )

    event = result["events"][0]
    assert result["status"] == "repair_incomplete"
    assert event["trigger_reason"] == "form_uncovered"
    assert event["trigger_page_covered"] is True
    assert event["historical_regression_count"] == 0
    assert event["proposed_history_uncovered_count"] == 0
    assert event["old_forms_preserved"] is False
    assert event["repair_success"] is False
    assert event["form_names_proposed"] == ["article_v2", "table", "section"]
    assert event["form_names_after"] == ["article", "table"]
    assert event["selected_form_proposed"] == "section"
    assert event["selected_form_after"] is None
    assert event["form_uncovered_after"] is True
    assert event["codec_churn"]["form_names_removed"] == ["article"]
    assert result["metrics"]["old_form_preservation_failure_count"] == 1
    assert result["final_state"]["form_names"] == ["article", "table"]
    assert result["final_state"]["codec_sha256"] == result["initial"]["codec_sha256"]


def test_repair_rejects_multiple_codec_candidates() -> None:
    group = BenchmarkGroup(
        "swde",
        "camera/multiple-codecs",
        (
            _fixed_page("0", "OLD"),
            _fixed_page("1", "OLD"),
            _fixed_page("dev", "NEW"),
            _fixed_page("final", "FINAL"),
        ),
    )

    def multiple_inducer(samples) -> list[Template]:
        materialized = list(samples)
        template = Template(parts=["<html><body>", Hole(field="body"), "</body></html>"])
        return [template, template]

    with pytest.raises(RuntimeError, match="exactly one codec template; received 2"):
        run_codec_repair_group(
            group,
            initial_induction_count=2,
            dev_count=1,
            final_count=1,
            inducer=multiple_inducer,
        )


def test_repair_with_historical_regression_is_rejected() -> None:
    group = BenchmarkGroup(
        "swde",
        "camera/regression",
        (
            _fixed_page("old-0", "OLD"),
            _fixed_page("old-1", "OLD"),
            _fixed_page("new", "NEW"),
            _fixed_page("final", "OLD"),
        ),
    )

    def regressing_inducer(samples) -> list[Template]:
        materialized = list(samples)
        marker = "OLD" if len(materialized) == 2 else "NEW"
        return [Template(
            parts=[
                "<html><body><main><h1>",
                Hole(field="title"),
                f"</h1><p>{marker}</p><footer>Stable footer</footer></main></body></html>",
            ],
            sample_count=len(materialized),
        )]

    result = run_codec_repair_group(
        group,
        initial_induction_count=2,
        dev_count=1,
        final_count=1,
        inducer=regressing_inducer,
    )

    event = result["events"][0]
    assert result["status"] == "repair_incomplete"
    assert event["triggered"] is True
    assert event["trigger_page_covered"] is True
    assert event["repair_success"] is False
    assert event["trigger_status_proposed"] == "ok"
    assert event["trigger_round_trip_proposed"] is True
    assert event["trigger_status_after"] == "drift"
    assert event["trigger_round_trip_after"] is None
    assert event["drift_proposed"] == []
    assert event["drift_total_proposed"] == 0
    assert event["drift_hint_proposed"] == ""
    assert event["drift_total_after"] == len(event["drift_after"])
    assert event["drift_total_after"] > 0
    assert event["drift_hint_after"] == drift_hint(event["drift_after"])
    assert event["historical_regression_count"] == 2
    assert event["historical_regression_page_ids"] == ["old-0", "old-1"]
    assert event["proposed_history_uncovered_count"] == 2
    assert result["metrics"]["zero_regression_repair_count"] == 0
    assert result["final_state"]["codec_sha256"] == result["initial"]["codec_sha256"]


def test_non_fixed_point_repair_candidate_is_rejected(monkeypatch) -> None:
    group = BenchmarkGroup(
        "swde",
        "camera/fixed-point",
        (
            _fixed_page("old-0", "OLD"),
            _fixed_page("old-1", "OLD"),
            _fixed_page("new", "NEW"),
            _fixed_page("final", "OLD"),
        ),
    )

    def marker_inducer(samples) -> list[Template]:
        materialized = list(samples)
        marker = "OLD" if len(materialized) == 2 else "NEW"
        return [Template(
            parts=[
                "<html><body><main><h1>",
                Hole(field="title"),
                f"</h1><p>{marker}</p><footer>Stable footer</footer></main></body></html>",
            ],
            sample_count=len(materialized),
        )]

    real_from_codec_html = codec_repair_benchmark.from_codec_html

    def corrupt_new_codec(codec: str) -> Template:
        if "<p>NEW</p>" in codec:
            return Template(parts=["<broken-fixed-point>"])
        return real_from_codec_html(codec)

    monkeypatch.setattr(codec_repair_benchmark, "from_codec_html", corrupt_new_codec)

    result = run_codec_repair_group(
        group,
        initial_induction_count=2,
        dev_count=1,
        final_count=1,
        inducer=marker_inducer,
    )

    event = result["events"][0]
    assert result["status"] == "repair_incomplete"
    assert event["repair_success"] is False
    assert event["repair_error_type"] == "RuntimeError"
    assert "codec fixed-point failed" in event["repair_error"]
    assert event["trigger_status_proposed"] is None
    assert result["metrics"]["zero_regression_repair_count"] == 0
    assert result["final_state"]["codec_sha256"] == result["initial"]["codec_sha256"]


def test_semantic_non_fixed_point_repair_candidate_is_rejected(monkeypatch) -> None:
    group = BenchmarkGroup(
        "swde",
        "camera/semantic-fixed-point",
        (
            _fixed_page("old-0", "OLD"),
            _fixed_page("old-1", "OLD"),
            _fixed_page("new", "NEW"),
            _fixed_page("final", "OLD"),
        ),
    )
    corrupt_template_ids: set[int] = set()

    def marker_inducer(samples) -> list[Template]:
        materialized = list(samples)
        marker = "OLD" if len(materialized) == 2 else "NEW"
        template = Template(
            parts=[
                "<html><body><main><h1>",
                Hole(field="title"),
                f"</h1><p>{marker}</p><footer>Stable footer</footer></main></body></html>",
            ],
            sample_count=len(materialized),
        )
        if marker == "NEW":
            corrupt_template_ids.add(id(template))
        return [template]

    real_signatures = codec_repair_benchmark._hole_signatures

    def corrupt_raw_semantics(template: Template):
        signatures = real_signatures(template)
        return signatures + (("corrupt",),) if id(template) in corrupt_template_ids else signatures

    monkeypatch.setattr(codec_repair_benchmark, "_hole_signatures", corrupt_raw_semantics)

    result = run_codec_repair_group(
        group,
        initial_induction_count=2,
        dev_count=1,
        final_count=1,
        inducer=marker_inducer,
    )

    event = result["events"][0]
    assert result["status"] == "repair_incomplete"
    assert event["repair_success"] is False
    assert event["repair_error_type"] == "RuntimeError"
    assert "semantic fixed-point failed" in event["repair_error"]
    assert result["metrics"]["zero_regression_repair_count"] == 0


def test_repair_cli_exposes_fixed_split_controls() -> None:
    args = benchmark_codec_repair.build_parser().parse_args([
        "--swde-root",
        "swde",
        "--site",
        "camera/shop",
        "--initial-count",
        "3",
        "--dev-count",
        "4",
        "--final-count",
        "2",
        "--page-limit",
        "20",
    ])

    assert (args.initial_count, args.dev_count, args.final_count, args.page_limit) == (3, 4, 2, 20)
    assert args.site == ["camera/shop"]


def test_repair_benchmark_has_no_llm_or_provider_dependency() -> None:
    def source_path(module: str) -> Path | None:
        stem = Path("src", *module.split("."))
        module_file = stem.with_suffix(".py")
        package_file = stem / "__init__.py"
        return module_file if module_file.is_file() else package_file if package_file.is_file() else None

    pending = ["webarchiver.site_ai.codec_repair_benchmark"]
    visited: set[str] = set()
    imports: set[str] = set()
    while pending:
        module = pending.pop()
        if module in visited:
            continue
        visited.add(module)
        path = source_path(module)
        assert path is not None
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            discovered: list[str] = []
            if isinstance(node, ast.Import):
                discovered.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                discovered.append(node.module)
                discovered.extend(
                    f"{node.module}.{alias.name}"
                    for alias in node.names
                    if alias.name != "*"
                )
            for imported in discovered:
                imports.add(imported)
                if imported.startswith("webarchiver.site_ai") and source_path(imported):
                    pending.append(imported)

    assert not {
        name
        for name in imports
        if any(forbidden in name.casefold() for forbidden in ("openai", "anthropic", "llm", "provider"))
    }
