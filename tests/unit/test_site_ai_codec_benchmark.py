from __future__ import annotations

import ast
import socket
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

import webarchiver.site_ai.codec_benchmark as codec_benchmark
from scripts import benchmark_codec_datasets as benchmark_script
from webarchiver.site_ai.codec_benchmark import (
    _hole_signatures,
    _literal_attribute_mutation,
    run_codec_dataset_benchmark,
)
from webarchiver.site_ai.codec_benchmark_datasets import (
    BenchmarkGroup,
    BenchmarkPage,
    build_dragnet_synthetic_cases,
    load_swde_groups,
    split_group,
)
from webarchiver.site_ai.codec_benchmark_metrics import learn_field_mapping, score_field_mapping, score_roles
from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.extract import AssertResult
from webarchiver.site_ai.template_tree.model import Hole, Template


def _write_swde_site(root: Path, *, vertical: str, site: str, attributes: dict[str, list[str]]) -> None:
    site_dir = root / vertical / f"{vertical}-{site}({len(next(iter(attributes.values())))})"
    truth_dir = root / "groundtruth" / vertical
    site_dir.mkdir(parents=True)
    truth_dir.mkdir(parents=True)
    page_count = len(next(iter(attributes.values())))
    for index in range(page_count):
        values = {name: rows[index] for name, rows in attributes.items()}
        if vertical == "nbaplayer":
            page = (
                f'<base href="https://{site}.example/player/{index}"/>'
                f'<html><head><title>League profile</title></head><body><table><tr><th>Player</th>'
                f'<td class="name">{values[next(iter(attributes))]}</td></tr>'
                + "".join(
                    f'<tr><th>{name}</th><td class="{name}">{value}</td></tr>'
                    for name, value in list(values.items())[1:]
                )
                + "</table><aside>Stable league sidebar</aside></body></html>"
            )
        else:
            page = (
                f'<base href="https://{site}.example/item/{index}"/>'
                f'<html><body><main><h1>{values[next(iter(attributes))]}</h1>'
                + "".join(f'<p class="{name}">{value}</p>' for name, value in list(values.items())[1:])
                + "</main><footer>Stable footer</footer></body></html>"
            )
        (site_dir / f"{index:04d}.htm").write_text(page, encoding="utf-8")
    for attribute, rows in attributes.items():
        lines = [f"{vertical}\t{site}\t{attribute}", f"{page_count}\t{page_count}\t{page_count}\t{page_count}"]
        lines.extend(f"{index:04d}\t1\t{value}" for index, value in enumerate(rows))
        (truth_dir / f"{vertical}-{site}-{attribute}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_dragnet(root: Path) -> None:
    (root / "HTML").mkdir(parents=True)
    (root / "Corrected").mkdir()
    (root / "training.txt").write_text("R1\n", encoding="utf-8")
    (root / "test.txt").write_text("R1\n", encoding="utf-8")
    html = (
        "<html><body><nav>Subscribe to our rotating newsletter today</nav><article>"
        "<h1>Useful article title phrase for readers</h1>"
        "<p>This useful article paragraph contains detailed information for readers.</p>"
        "</article><footer>Privacy policy and navigation information</footer></body></html>"
    )
    corrected = (
        "Useful article title phrase for readers\n"
        "This useful article paragraph contains detailed information for readers.\n"
        "!@#$%^&*()  COMMENTS\n"
    )
    (root / "HTML" / "R1.html").write_text(html, encoding="utf-8")
    (root / "Corrected" / "R1.html.corrected.txt").write_text(corrected, encoding="utf-8")


def _selector_candidate(
    index: int,
    *,
    status_counts: dict[str, int],
    ok_rate: float,
    residual: float,
    extractable_f1: float,
    hole_count: int,
) -> SimpleNamespace:
    parts: list[object] = ["<main>"]
    for hole_index in range(hole_count):
        parts.extend([f"<p data-slot='{hole_index}'>", Hole(field=f"slot_{hole_index}"), "</p>"])
    parts.append("</main>")
    codec_html = to_codec_html(Template(parts=parts))
    return SimpleNamespace(
        index=index,
        codec_html=codec_html,
        plan=codec_benchmark.compile_codec_html(codec_html, cache=False),
        oracle_score=0.0,
        balanced_score=ok_rate - 0.25 * residual - min(0.2, hole_count / 5000),
        supervised_score=ok_rate - 0.25 * residual,
        natural_dev={
            "page_count": sum(status_counts.values()),
            "ok_rate": ok_rate,
            "status_counts": status_counts,
            "residual_ratio_mean": residual,
        },
        dev_field_score={"micro_f1": 0.0},
        dev_extractable_field_score={"micro_f1": extractable_f1},
    )


def test_swde_adapter_loads_values_and_source_url(tmp_path: Path) -> None:
    _write_swde_site(
        tmp_path,
        vertical="camera",
        site="shop",
        attributes={"model": [f"Camera {i}" for i in range(6)], "price": [f"${i}.00" for i in range(6)]},
    )

    groups = load_swde_groups(tmp_path, include_sites=["camera/shop"], max_pages_per_site=6)

    assert len(groups) == 1
    assert groups[0].attributes == ("model", "price")
    assert groups[0].pages[0].url.startswith("https://shop.example/item/")
    assert set(groups[0].pages[0].gold_fields or {}) == {"model", "price"}


def test_swde_adapter_rejects_missing_labels_and_unmatched_selectors(tmp_path: Path) -> None:
    site_dir = tmp_path / "camera" / "camera-shop(1)"
    site_dir.mkdir(parents=True)
    (site_dir / "0000.htm").write_text("<html><body>Camera</body></html>", encoding="utf-8")

    with pytest.raises(FileNotFoundError, match="ground truth is missing"):
        load_swde_groups(tmp_path, include_sites=["camera/shop"])
    with pytest.raises(ValueError, match="matched no dataset directory"):
        load_swde_groups(tmp_path, include_sites=["camera/missing"])


def test_split_group_rejects_negative_counts_before_slicing() -> None:
    pages = tuple(BenchmarkPage("swde", "camera/shop", str(index), "") for index in range(4))
    group = BenchmarkGroup("swde", "camera/shop", pages)

    with pytest.raises(ValueError, match="dev_count"):
        split_group(group, induction_count=2, dev_count=-1, test_count=1)
    with pytest.raises(ValueError, match="test_count"):
        split_group(group, induction_count=2, dev_count=1, test_count=-1)


def test_dragnet_adapter_constructs_same_template_variants(tmp_path: Path) -> None:
    _write_dragnet(tmp_path)

    cases = build_dragnet_synthetic_cases(
        tmp_path,
        limit=1,
        variants=4,
        induction_variants=3,
        content_token_limit=4,
        noise_token_limit=2,
    )

    assert len(cases) == 1
    assert len(cases[0].train_pages) == 3 and len(cases[0].test_pages) == 1
    assert cases[0].content_slot_count >= 2
    assert cases[0].noise_slot_count >= 1
    assert "Benchmark variant" in cases[0].train_pages[0].html


def test_dragnet_adapter_rejects_unknown_split_name(tmp_path: Path) -> None:
    _write_dragnet(tmp_path)

    with pytest.raises(ValueError, match="split must be one of"):
        build_dragnet_synthetic_cases(tmp_path, split="trianing", limit=1)


def test_field_mapping_is_learned_on_dev_and_scored_on_holdout() -> None:
    pages = [
        BenchmarkPage("swde", "camera/shop", str(i), "", gold_fields={"model": (f"M{i}",), "price": (f"${i}",)})
        for i in range(3)
    ]
    records = [{"h1": f"M{i}", "price_text": f"${i}", "extra": "noise"} for i in range(3)]

    mapping = learn_field_mapping(records[:2], pages[:2], ("model", "price"))
    score = score_field_mapping(records[2:], pages[2:], mapping, ("model", "price"))

    assert mapping.field_to_attribute == {"h1": "model", "price_text": "price"}
    assert score["micro_f1"] == 1.0
    assert score["mapping_strategy"] == "per-field-exact-coverage-many-to-one-v1"
    assert score["mapping_evidence_score_type"] == "normalized-exact-value-coverage-required-1.0"
    assert score["mapped_field_count"] == 2
    assert score["gold_unmapped_value_rate"] == score["extra_value_rate"] == 1 / 3
    assert score["duplicate_of_mapped_value_rate"] == 0.0
    assert score["novel_unmapped_value_rate"] == 1 / 3
    assert score["cross_field_duplicate_value_rate"] == 0.0
    assert score["unmapped_fields"] == {
        "extra": {
            "value_count": 1,
            "share_of_predicted_values": 1 / 3,
            "duplicate_of_mapped_value_count": 0,
            "novel_value_count": 1,
            "best_gold_attribute": None,
            "best_mapping_f1": 0.0,
        }
    }


def test_field_mapping_combines_partial_fields_for_one_multi_value_attribute() -> None:
    pages = [
        BenchmarkPage(
            "swde",
            "camera/example",
            str(index),
            "",
            gold_fields={"model": (listing_title, product_name)},
        )
        for index, (listing_title, product_name) in enumerate(
            (("Alpha Camera", "Alpha X1"), ("Beta Camera", "Beta X2"))
        )
    ]
    records = [
        {
            "listing_title": "Alpha Camera",
            "h1": "Alpha Camera",
            "product_name": "Alpha X1",
            "tracking_id": "0",
        },
        {
            "listing_title": "Beta Camera",
            "h1": "Beta Camera",
            "product_name": "Beta X2",
            "tracking_id": "1",
        },
    ]

    mapping = learn_field_mapping(records, pages, ("model",))
    score = score_field_mapping(records, pages, mapping, ("model",))

    assert mapping.field_to_attribute == {
        "h1": "model",
        "listing_title": "model",
        "product_name": "model",
    }
    assert score["micro_f1"] == score["record_exact_rate"] == 1.0
    assert score["mapped_fields_by_attribute"] == {
        "model": ["h1", "listing_title", "product_name"]
    }
    assert score["gold_unmapped_value_count"] == score["novel_unmapped_value_count"] == 2
    assert score["duplicate_of_mapped_value_count"] == 0
    assert score["cross_field_duplicate_value_count"] == 2
    assert score["cross_field_duplicate_value_rate"] == 1 / 4
    assert score["cross_field_duplicate_page_rate"] == 1.0
    assert score["cross_field_duplicate_fields"] == [
        {
            "fields": ["h1", "listing_title"],
            "mapped_attributes": ["model"],
            "unmapped_fields": [],
            "duplicate_group_count": 2,
            "duplicate_value_count": 2,
        }
    ]


def test_field_mapping_reports_overcapture_without_adding_it_to_exact_scoring() -> None:
    pages = [
        BenchmarkPage(
            "swde",
            "camera/example",
            "1",
            "",
            gold_fields={
                "manufacturer": ("Sakar International, Inc", "Vivitar"),
                "model": ("ViviCam VX029 Point & Shoot Digital Camera",),
            },
        )
    ]
    records = [
        {
            "company": "Sakar International, Inc",
            "brand": "Vivitar",
            "model": "ViviCam VX029 Point & Shoot Digital Camera",
            "brand_region": "Vivitar</td><td>Product Line</td><td>ViviCam",
            "model_region": "ViviCam VX029 Point & Shoot Digital Camera</td></tr>",
        }
    ]

    mapping = learn_field_mapping(records, pages, ("manufacturer", "model"))
    score = score_field_mapping(records, pages, mapping, ("manufacturer", "model"))

    assert mapping.field_to_attribute == {
        "brand": "manufacturer",
        "company": "manufacturer",
        "model": "model",
    }
    assert score["mapping_evidence"]["company"]["evidence_type"] == "exact"
    assert score["micro_f1"] == score["record_exact_rate"] == 1.0
    assert score["tp"] == 3
    assert score["fp"] == score["fn"] == 0
    assert score["gold_unmapped_value_count"] == score["novel_unmapped_value_count"] == 2
    assert score["overcapture_candidate_count"] == 2
    assert score["overcapture_candidates"]["brand_region"] == {
        "attribute": "manufacturer",
        "evidence_type": "containment",
        "classification": "gold-related-overcapture-not-in-exact-scoring",
        "containment_coverage": 1.0,
        "containment_score_type": "normalized-value-exact-or-min3-substring-coverage",
        "exact_value_coverage": 0.0,
        "gold_value_coverage": 0.5,
        "exact_f1": 0.0,
    }


def test_mixed_exact_and_overcapture_field_is_diagnostic_only() -> None:
    pages = [
        BenchmarkPage("swde", "camera/example", "1", "", gold_fields={"model": ("Alpha",)}),
        BenchmarkPage("swde", "camera/example", "2", "", gold_fields={"model": ("Beta",)}),
    ]
    records = [{"region": "Alpha"}, {"region": "Beta</td></tr>"}]

    mapping = learn_field_mapping(records, pages, ("model",))
    score = score_field_mapping(records, pages, mapping, ("model",))

    assert mapping.field_to_attribute == {}
    assert score["tp"] == score["fp"] == 0
    assert score["fn"] == 2
    assert score["gold_unmapped_value_count"] == score["novel_unmapped_value_count"] == 2
    assert score["overcapture_candidates"]["region"]["evidence_type"] == "mixed-exact-and-overcapture"
    assert score["overcapture_candidates"]["region"]["exact_value_coverage"] == 0.5


def test_field_mapping_separates_unmapped_duplicates_from_novel_values() -> None:
    pages = [
        BenchmarkPage(
            "synthetic",
            "article/example",
            str(index),
            "",
            gold_fields={"title": (title,)},
        )
        for index, title in enumerate(("Alpha", "Beta"))
    ]
    mapping = learn_field_mapping([{"title": "Alpha"}], pages[:1], ("title",))

    score = score_field_mapping(
        [{"title": "Beta", "h1": "Beta", "article_id": "1"}],
        pages[1:],
        mapping,
        ("title",),
    )

    assert mapping.field_to_attribute == {"title": "title"}
    assert score["gold_unmapped_value_count"] == 2
    assert score["duplicate_of_mapped_value_count"] == 1
    assert score["novel_unmapped_value_count"] == 1
    assert score["cross_field_duplicate_value_count"] == 1
    assert score["unmapped_fields"]["h1"]["duplicate_of_mapped_value_count"] == 1
    assert score["unmapped_fields"]["article_id"]["novel_value_count"] == 1


def test_dragnet_role_metric_does_not_claim_unlabeled_values_are_exact() -> None:
    page = BenchmarkPage(
        "dragnet-synthetic",
        "dragnet/R1",
        "R1-0",
        "",
        roles={"content": ("useful",), "noise": ("boilerplate",)},
    )

    score = score_roles([{"content": "useful", "unlabeled": "stable header"}], [page])

    assert score["content_complete_without_noise_rate"] == 1.0
    assert "selection_exact_rate" not in score
    assert score["page_count"] == 1


def test_natural_metrics_separate_declared_and_unexplained_residual_bytes() -> None:
    pages = tuple(
        BenchmarkPage("synthetic", "residual/example", str(index), html)
        for index, html in enumerate(("\u4e2dab", "\u00e9\u00e9\u00e9\u00e9\u00e9", "abcde"))
    )
    results = [
        AssertResult(
            status="drift",
            residual_breakdown={"declared_bytes": 1, "unexplained_bytes": 0},
            quality={"residual_bytes": 1},
        ),
        AssertResult(
            status="drift",
            residual_breakdown={"declared_bytes": 2, "unexplained_bytes": 5},
            quality={"residual_bytes": 7},
        ),
        AssertResult(
            status="drift",
            residual_breakdown={"declared_bytes": 0, "unexplained_bytes": 1},
            quality={"residual_bytes": 1},
        ),
    ]

    metrics = codec_benchmark._natural_metrics(Template(parts=[]), pages, results, [0.0] * len(pages))

    assert metrics["residual_ratio_mean"] == pytest.approx((0.2 + 0.7 + 0.2) / 3)
    assert metrics["residual_ratio_p95"] == 0.7
    summary = metrics["residual_breakdown_summary"]
    assert summary["declared_bytes"] == {
        "total": 3,
        "mean_per_page": 1.0,
        "ratio_mean": pytest.approx((0.2 + 0.2) / 3),
        "ratio_p95": 0.2,
        "ratio_max": 0.2,
    }
    assert summary["unexplained_bytes"] == {
        "total": 6,
        "mean_per_page": 2.0,
        "ratio_mean": pytest.approx((0.5 + 0.2) / 3),
        "ratio_p95": 0.5,
        "ratio_max": 0.5,
    }
    assert summary["zero_unexplained_page_count"] == 1
    assert summary["zero_unexplained_page_rate"] == pytest.approx(1 / 3)


def test_natural_metrics_empty_residual_summary_uses_zero_rates() -> None:
    metrics = codec_benchmark._natural_metrics(Template(parts=[]), (), [], [])

    assert metrics["residual_breakdown_summary"] == {
        "declared_bytes": {
            "total": 0,
            "mean_per_page": 0.0,
            "ratio_mean": 0.0,
            "ratio_p95": 0.0,
            "ratio_max": 0.0,
        },
        "unexplained_bytes": {
            "total": 0,
            "mean_per_page": 0.0,
            "ratio_mean": 0.0,
            "ratio_p95": 0.0,
            "ratio_max": 0.0,
        },
        "zero_unexplained_page_count": 0,
        "zero_unexplained_page_rate": 0.0,
    }


def test_all_status_round_trip_includes_drift_without_changing_ok_compatibility() -> None:
    template = Template(parts=["<h1>", Hole(field="title"), "</h1>"])
    plan = codec_benchmark.compile_codec_html(to_codec_html(template), cache=False)
    ok_page = BenchmarkPage("synthetic", "round-trip/example", "ok", "<h1>A</h1>")
    drift_rendered = "<h1>B</h1>"
    drift_page = BenchmarkPage("synthetic", "round-trip/example", "drift", "<h1>C</h1>")
    changed_at = drift_rendered.index("B")
    results = [
        AssertResult(status="ok", extracted={"title": "A"}),
        AssertResult(
            status="drift",
            extracted={"title": "B"},
            residual=[(changed_at, changed_at + 1, "C")],
        ),
    ]

    metrics = codec_benchmark._natural_metrics(plan, (ok_page, drift_page), results, [0.0, 0.0])

    assert metrics["round_trip_checked"] == metrics["round_trip_passed"] == 1
    assert metrics["round_trip_rate"] == 1.0
    assert metrics["all_status_round_trip"] == {
        "checked": 2,
        "passed": 2,
        "rate": 1.0,
        "by_status": {
            "drift": {"checked": 1, "passed": 1, "rate": 1.0},
            "ok": {"checked": 1, "passed": 1, "rate": 1.0},
        },
        "render_error_count": 0,
        "render_error_types": {},
    }


def test_all_status_round_trip_counts_render_errors_without_hiding_statuses(monkeypatch) -> None:
    pages = (
        BenchmarkPage("synthetic", "round-trip/example", "ok", "<main>ok</main>"),
        BenchmarkPage("synthetic", "round-trip/example", "drift", "<main>changed</main>"),
    )

    def fail_render(_plan, _record):
        raise RuntimeError("synthetic render failure")

    monkeypatch.setattr(codec_benchmark, "render", fail_render)
    metrics = codec_benchmark._natural_metrics(
        Template(parts=[]),
        pages,
        [AssertResult(status="ok"), AssertResult(status="drift")],
        [0.0, 0.0],
    )

    assert metrics["round_trip_checked"] == 1
    assert metrics["round_trip_passed"] == 0
    assert metrics["round_trip_rate"] == 0.0
    assert metrics["all_status_round_trip"] == {
        "checked": 2,
        "passed": 0,
        "rate": 0.0,
        "by_status": {
            "drift": {"checked": 1, "passed": 0, "rate": 0.0},
            "ok": {"checked": 1, "passed": 0, "rate": 0.0},
        },
        "render_error_count": 2,
        "render_error_types": {"RuntimeError": 2},
    }


def test_attribute_mutations_separate_equivalent_syntax_from_changed_value() -> None:
    template = Template(parts=[
        '<main class="layout" data-view="detail"><a class="card" href="',
        Hole(field="url"),
        '">',
        Hole(field="title"),
        "</a></main>",
    ])
    page = '<main class="layout" data-view="detail"><a class="card" href="/p/1">Camera</a></main>'

    ordered = _literal_attribute_mutation(template, page, "order")
    quoted = _literal_attribute_mutation(template, page, "quote")
    unquoted = _literal_attribute_mutation(template, page, "unquoted")
    changed = _literal_attribute_mutation(template, page, "value")

    assert ordered is not None and '<a href="/p/1" class="card">' in ordered
    assert quoted is not None and "<a class='card' href=\"/p/1\">" in quoted
    assert unquoted is not None and '<a class=card href="/p/1">' in unquoted
    assert changed is not None and '<a class="card-wa-mutated" href="/p/1">' in changed


def test_stable_structure_mutation_changes_an_asserted_template_anchor() -> None:
    template = Template(parts=["<main><article>", Hole(field="title"), "</article></main>"])
    plan = codec_benchmark.compile_codec_html(to_codec_html(template), cache=False)
    page = "<main><article>Camera</article></main><footer>residual</footer></body>"

    mutated = codec_benchmark._stable_structure_mutation(plan, page)

    assert mutated is not None
    assert "<wa-mutated-main>" in mutated
    assert mutated.endswith("</body>")
    assert codec_benchmark.assert_extract(plan, mutated).status in codec_benchmark._MUTATION_DETECTION_STATUSES


def test_stable_structure_mutation_skips_templates_without_tag_anchors() -> None:
    template = Template(parts=["stable prefix ", Hole(field="value")])
    plan = codec_benchmark.compile_codec_html(to_codec_html(template), cache=False)

    assert codec_benchmark._stable_structure_mutation(plan, "stable prefix value</body>") is None


def test_whitespace_mutation_tracks_exact_and_rich_html_semantic_records_separately() -> None:
    template = Template(parts=[
        "<main>",
        Hole(field="body", content_kind="rich_html"),
        "</main>",
    ])
    plan = codec_benchmark.compile_codec_html(to_codec_html(template), cache=False)
    page = "<main><b>Alpha</b> <i>Beta</i></main>"
    baseline = codec_benchmark.assert_extract(plan, page)
    mutated = codec_benchmark._whitespace_mutation(page)
    result = codec_benchmark.assert_extract(plan, mutated)

    assert baseline.status == result.status == "ok"
    assert baseline.extracted != result.extracted
    assert codec_benchmark._semantic_record_equal(plan, baseline.extracted, result.extracted) is True


def test_rich_html_semantic_comparison_preserves_text_and_rawtext_whitespace() -> None:
    template = Template(parts=[
        "<main>",
        Hole(field="body", content_kind="rich_html"),
        "</main>",
    ])
    plan = codec_benchmark.compile_codec_html(to_codec_html(template), cache=False)

    assert codec_benchmark._semantic_record_equal(
        plan,
        {"body": '<section class="copy"><b>Alpha</b>\n <i>Beta</i></section>'},
        {"body": "<section class='copy'><b>Alpha</b>    <i>Beta</i></section>"},
    )
    assert codec_benchmark._semantic_record_equal(
        plan,
        {"body": "<section><b>Alpha</b>\n<!-- note -->\n<i>Beta</i></section>"},
        {"body": "<section><b>Alpha</b>    <!-- note -->    <i>Beta</i></section>"},
    )
    assert codec_benchmark._semantic_record_equal(
        plan,
        {"body": "<!--[if IE]><link rel='x'><![endif]-->"},
        {"body": "<!--[if IE]>\n    <link rel='x'>\n<![endif]-->"},
    )
    assert not codec_benchmark._semantic_record_equal(
        plan,
        {"body": "<p>Alpha Beta</p>"},
        {"body": "<p>Alpha  Beta</p>"},
    )
    assert not codec_benchmark._semantic_record_equal(
        plan,
        {"body": "<script>const value = 1;</script>"},
        {"body": "<script>const  value = 1;</script>"},
    )
    assert codec_benchmark._semantic_record_equal(
        plan,
        {"body": " <b>Alpha</b>"},
        {"body": "<b>Alpha</b>"},
    )


def test_gold_mutations_require_matching_atomic_extraction_and_required_hole() -> None:
    template = Template(parts=[
        "<main><h1>",
        Hole(field="title"),
        "</h1><p>",
        Hole(field="subtitle", presence=0.5),
        "</p></main>",
    ])
    plan = codec_benchmark.compile_codec_html(to_codec_html(template), cache=False)
    page = BenchmarkPage(
        "swde",
        "camera/shop",
        "0001",
        "<main><h1>Camera One</h1><p>Optional text</p></main>",
        gold_fields={"model": ("Camera One",), "description": ("Optional text",)},
    )
    baseline = codec_benchmark.assert_extract(plan, page.html)

    changed = codec_benchmark._gold_value_mutation(plan, page, baseline, empty=False)
    emptied = codec_benchmark._gold_value_mutation(plan, page, baseline, empty=True)

    assert changed is not None and "BENCHMARK CHANGED DATA VALUE" in changed
    assert emptied == "<main><h1></h1><p>Optional text</p></main>"

    unmatched = replace(page, gold_fields={"model": ("Not extracted",)})
    assert codec_benchmark._gold_value_mutation(plan, unmatched, baseline, empty=False) is None

    optional_only = Template(parts=["<main>", Hole(field="subtitle", presence=0.5), "</main>"])
    optional_plan = codec_benchmark.compile_codec_html(to_codec_html(optional_only), cache=False)
    optional_page = BenchmarkPage(
        "swde",
        "camera/shop",
        "0002",
        "<main>Optional text</main>",
        gold_fields={"description": ("Optional text",)},
    )
    optional_baseline = codec_benchmark.assert_extract(optional_plan, optional_page.html)
    assert codec_benchmark._gold_value_mutation(
        optional_plan,
        optional_page,
        optional_baseline,
        empty=True,
    ) is None

    candidate = SimpleNamespace(plan=optional_plan, test_results=[optional_baseline])
    _baseline_metrics, scores = codec_benchmark._score_mutations(
        candidate,
        (optional_page,),
        [optional_baseline],
        foreign_page=None,
    )
    required = scores["required_value_empty_should_incomplete"]
    assert required["total"] == 0
    assert required["baseline_eligible_count"] == 1
    assert required["not_applicable_count"] == 1
    assert required["mutation_coverage"] == 0.0


def test_gold_mutation_targets_extracted_atomic_span_when_value_repeats() -> None:
    template = Template(parts=[
        "<main><aside>Camera One</aside><h1>",
        Hole(field="title"),
        "</h1></main>",
    ])
    plan = codec_benchmark.compile_codec_html(to_codec_html(template), cache=False)
    page = BenchmarkPage(
        "swde",
        "camera/shop",
        "0003",
        "<main><aside>Camera One</aside><h1>\n Camera One \n</h1></main>",
        gold_fields={"model": ("Camera One",)},
    )
    baseline = codec_benchmark.assert_extract(plan, page.html)
    assert baseline.residual

    changed = codec_benchmark._gold_value_mutation(plan, page, baseline, empty=False)
    emptied = codec_benchmark._gold_value_mutation(plan, page, baseline, empty=True)

    assert changed == (
        "<main><aside>Camera One</aside><h1>\n "
        "BENCHMARK CHANGED DATA VALUE \n</h1></main>"
    )
    assert emptied == "<main><aside>Camera One</aside><h1>\n  \n</h1></main>"
    assert codec_benchmark.assert_extract(plan, changed).status == "ok"
    assert codec_benchmark.assert_extract(plan, emptied).status == "extract_incomplete"


def test_hole_signatures_are_stable_when_codec_merges_literals_at_every_depth() -> None:
    template = Template(parts=[
        "<main>",
        "<h1>",
        Hole(field="title"),
        "</h1>",
        Hole(
            field="items",
            kind="iter",
            count=(1, 2, 4),
            max_count=4,
            item=Template(parts=["<ul>", "<li>", Hole(field="label", volatile=True), "</li>", "</ul>"]),
        ),
        Hole(
            field="promo",
            kind="opt",
            presence=0.5,
            body=Template(parts=["<aside>", "<b>", Hole(field="message"), "</b>", "</aside>"]),
        ),
        Hole(
            field="layout",
            kind="oneof",
            arms=[
                ("grid", Template(parts=["<section>", "<i>", Hole(field="cell"), "</i>", "</section>"])),
                ("list", Template(parts=["<ol>", "<li>", Hole(field="entry"), "</li>", "</ol>"])),
            ],
        ),
        "</main>",
    ])

    codec = to_codec_html(template)
    reparsed = from_codec_html(codec)
    signatures = _hole_signatures(template)

    assert to_codec_html(reparsed) == codec
    assert signatures == _hole_signatures(reparsed)
    assert [row[0] for row in signatures] == [
        ("hole", 0),
        ("hole", 1),
        ("hole", 1, "item", "hole", 0),
        ("hole", 2),
        ("hole", 2, "body", "hole", 0),
        ("hole", 3),
        ("hole", 3, "form", "grid", "hole", 0),
        ("hole", 3, "form", "list", "hole", 0),
    ]
    assert [row[1] for row in signatures] == [
        "title",
        "items",
        "label",
        "promo",
        "message",
        "layout",
        "cell",
        "entry",
    ]


def test_candidate_selector_prefers_routed_structure_over_zero_hole_route_candidate() -> None:
    # The legacy scalar incorrectly prefers the route-only candidate because it has
    # zero residual and zero holes. Route coverage must be considered first.
    route_only = _selector_candidate(
        0,
        status_counts={"route_mismatch": 4},
        ok_rate=0.0,
        residual=0.0,
        extractable_f1=0.0,
        hole_count=0,
    )
    routed_structure = _selector_candidate(
        1,
        status_counts={"drift": 4},
        ok_rate=0.0,
        residual=0.05,
        extractable_f1=0.4,
        hole_count=1,
    )

    assert route_only.supervised_score > routed_structure.supervised_score
    assert codec_benchmark._select_candidate(
        [route_only, routed_structure], score="supervised_score"
    ) is routed_structure
    assert codec_benchmark._select_candidate(
        [route_only, routed_structure], score="balanced_score"
    ) is routed_structure

    ranking = codec_benchmark._candidate_selection_ranking(
        routed_structure,
        score="supervised_score",
    )
    assert ranking["mode"] == "lexicographic_dev_evidence"
    assert ranking["values"]["dev_route_coverage"] == 1.0
    assert ranking["final_tie_break"] == "lowest_candidate_index"


def test_candidate_selector_keeps_clean_k2_supervised_choice_ahead_of_partial_fields() -> None:
    partial = _selector_candidate(
        0,
        status_counts={"drift": 2},
        ok_rate=0.0,
        residual=0.045,
        extractable_f1=0.857,
        hole_count=38,
    )
    clean = _selector_candidate(
        1,
        status_counts={"ok": 2},
        ok_rate=1.0,
        residual=0.006,
        extractable_f1=0.0,
        hole_count=4,
    )

    assert codec_benchmark._select_candidate(
        [partial, clean], score="supervised_score"
    ) is clean


def test_maximal_selector_keeps_the_largest_frozen_template_despite_drift() -> None:
    coarse = _selector_candidate(
        0,
        status_counts={"ok": 2},
        ok_rate=1.0,
        residual=0.0,
        extractable_f1=0.0,
        hole_count=1,
    )
    maximal = _selector_candidate(
        1,
        status_counts={"drift": 2},
        ok_rate=0.0,
        residual=0.1,
        extractable_f1=0.8,
        hole_count=8,
    )

    assert codec_benchmark._select_candidate([coarse, maximal], score="maximal") is maximal
    ranking = codec_benchmark._candidate_selection_ranking(maximal, score="maximal")
    assert ranking["mode"] == "maximal_template"
    assert ranking["values"]["literal_bytes"] > 0


def test_hole_signatures_keep_semantic_controls_and_flags() -> None:
    signature = _hole_signatures(Template(parts=[
        "prefix",
        "fragment",
        Hole(
            field="payload",
            kind="iter",
            content_kind="rich_html",
            item=Template(parts=["<i>fixed</i>"]),
            count=(1, 3, 5),
            min_count=2,
            max_count=7,
            presence=0.8764,
            derive=["slugify", {"field": "title"}],
            embedded="json",
            embedded_align={"data_paths": ["product.name"]},
            volatile=True,
            opaque=True,
            default=True,
            assert_depth="structure",
            extract=False,
        ),
    ]))[0]

    assert signature == (
        ("hole", 0),
        "payload",
        "iter",
        "rich_html",
        (1, 3, 5),
        2,
        7,
        0.876,
        '["slugify", {"field": "title"}]',
        "json",
        '{"data_paths": ["product.name"]}',
        True,
        True,
        True,
        "structure",
        False,
    )


def test_mutation_scoring_only_uses_clean_baselines_and_separates_fidelity_metrics(monkeypatch) -> None:
    pages = (
        BenchmarkPage("swde", "camera/shop", "drift", "ineligible"),
        BenchmarkPage("swde", "camera/shop", "ok", "eligible"),
    )
    candidate = SimpleNamespace(
        plan=SimpleNamespace(walk_holes=lambda: iter((Hole(field="title"),))),
        test_results=[
            AssertResult(status="drift", extracted={"title": "wrong"}),
            AssertResult(status="ok", extracted={"title": "same"}),
        ],
    )
    generated_sources: list[str] = []

    def mutation(source: str, label: str) -> str:
        generated_sources.append(source)
        return f"{source}|{label}"

    monkeypatch.setattr(codec_benchmark, "_whitespace_mutation", lambda html: mutation(html, "whitespace"))
    monkeypatch.setattr(
        codec_benchmark,
        "_gold_value_mutation",
        lambda _plan, page, _baseline, *, empty: mutation(page.html, "required" if empty else "data"),
    )
    monkeypatch.setattr(
        codec_benchmark,
        "_literal_attribute_mutation",
        lambda _plan, html, mode: mutation(html, f"attribute_{mode}"),
    )
    monkeypatch.setattr(
        codec_benchmark,
        "_stable_structure_mutation",
        lambda _plan, html: mutation(html, "structure"),
    )

    def assert_mutation(_plan, html: str) -> AssertResult:
        assert html.startswith("eligible|")
        if html.endswith("|required"):
            return AssertResult(status="extract_incomplete", extracted={})
        if html.endswith(("|attribute_value", "|structure")):
            return AssertResult(status="drift", extracted={"title": "same"})
        if html.endswith("|data"):
            return AssertResult(status="ok", extracted={"title": "changed"})
        return AssertResult(status="ok", extracted={"title": "same"})

    monkeypatch.setattr(codec_benchmark, "assert_extract", assert_mutation)
    monkeypatch.setattr(codec_benchmark, "_mutation_round_trip", lambda *_args: False)

    baseline, scores = codec_benchmark._score_mutations(
        candidate,
        pages,
        candidate.test_results,
        foreign_page=None,
    )

    assert baseline == {
        "page_count": 2,
        "eligible_status": "ok",
        "baseline_eligible_count": 1,
        "baseline_ineligible_count": 1,
        "baseline_eligible_coverage": 0.5,
        "status_counts": {"drift": 1, "ok": 1},
    }
    assert generated_sources and set(generated_sources) == {"eligible"}

    attribute = scores["attribute_order_should_ok"]
    assert attribute["mutation_coverage"] == 1.0
    assert attribute["status_ok_rate"] == 1.0
    assert attribute["detection_rate"] == 0.0
    assert attribute["record_preservation_rate"] == 1.0
    assert attribute["exact_record_preservation_rate"] == 1.0
    assert attribute["semantic_record_preservation_rate"] == 1.0
    assert attribute["round_trip_rate"] == 0.0
    assert attribute["status_record_preservation_rate"] == 1.0
    assert attribute["strict_all_conditions_rate"] == 0.0
    assert attribute["rate"] == attribute["strict_all_conditions_rate"]

    required = scores["required_value_empty_should_incomplete"]
    assert required["expected_status_rate"] == 1.0
    assert required["detection_rate"] == 1.0
    assert required["strict_all_conditions_rate"] == 1.0
    assert scores["stable_attribute_should_detect"]["detection_rate"] == 1.0


def test_semantic_attribute_improvements_ignore_independent_round_trip_failures() -> None:
    semantic_mutations = {
        "attribute_order_should_ok": 1.0,
        "attribute_quote_should_ok": 1.0,
        "attribute_unquoted_should_ok": 1.0,
    }
    report = {
        "datasets": {
            "swde": {
                "loaded_group_count": 1,
                "completed_group_count": 1,
                "summary": {
                    "status": "ok",
                    "supervised": {
                        "natural_ok_rate_mean": 1.0,
                        "field_micro_f1_mean": 1.0,
                        "round_trip_rate_mean": 1.0,
                    },
                    "candidate_self_consistency_rate": 1.0,
                    "singleton_candidate_rate": 0.0,
                    "codec_fixed_point_rate": 1.0,
                    "codec_semantic_fixed_point_rate": 1.0,
                    "profile_skipped_rate_mean": 0.0,
                    "mutation_rates": {
                        "data_change_should_ok": 1.0,
                        "stable_attribute_should_detect": 1.0,
                        **dict.fromkeys(semantic_mutations, 0.0),
                    },
                    "mutation_status_record_preservation_rates": semantic_mutations,
                    "mutation_detection_rates": {"stable_attribute_should_detect": 1.0},
                },
            },
            "dragnet": {"summary": {"status": "not_run"}},
        },
        "capabilities": {"mixed_template_selection": {"status": "not_run"}},
    }

    improvements = codec_benchmark._find_improvements(report)

    assert not [item for item in improvements if item["area"] == "semantic attribute matching"]


def test_zero_mutation_applicability_is_reported_and_creates_p0_improvements() -> None:
    tracks = [{
        "mutations": {
            "data_change_should_ok": {
                "baseline_gated": True,
                "total": 0,
                "applicable_count": 0,
                "not_applicable_count": 2,
                "strict_all_conditions_passed": 0,
            },
            "required_value_empty_should_incomplete": {
                "baseline_gated": True,
                "total": 0,
                "applicable_count": 0,
                "not_applicable_count": 2,
                "strict_all_conditions_passed": 0,
            },
        },
    }]
    applicability = codec_benchmark._aggregate_mutation_applicability(tracks)
    rates = codec_benchmark._aggregate_mutation_rates(
        tracks,
        numerator="strict_all_conditions_passed",
        denominator="total",
    )

    assert applicability["data_change_should_ok"] == {
        "baseline_gated": True,
        "total": 0,
        "applicable_count": 0,
        "not_applicable_count": 2,
        "eligible_count": 2,
        "coverage": 0.0,
    }
    assert rates == {
        "data_change_should_ok": None,
        "required_value_empty_should_incomplete": None,
    }

    report = {
        "status": "ok",
        "datasets": {
            "swde": {
                "loaded_group_count": 1,
                "completed_group_count": 1,
                "summary": {
                    "status": "ok",
                    "supervised": {
                        "natural_ok_rate_mean": 1.0,
                        "field_micro_f1_mean": 1.0,
                        "round_trip_rate_mean": 1.0,
                    },
                    "candidate_self_consistency_rate": 1.0,
                    "singleton_candidate_rate": 0.0,
                    "codec_fixed_point_rate": 1.0,
                    "codec_semantic_fixed_point_rate": 1.0,
                    "profile_skipped_rate_mean": 0.0,
                    "mutation_baseline": {"baseline_eligible_coverage": 1.0},
                    "mutation_applicability": applicability,
                    "mutation_rates": rates,
                    "mutation_status_record_preservation_rates": {
                        "attribute_order_should_ok": 1.0,
                        "attribute_quote_should_ok": 1.0,
                        "attribute_unquoted_should_ok": 1.0,
                    },
                    "mutation_detection_rates": {"stable_attribute_should_detect": 1.0},
                },
            },
            "dragnet": {"summary": {"status": "not_run"}},
        },
        "capabilities": {"mixed_template_selection": {"status": "not_run"}},
    }

    improvements = codec_benchmark._find_improvements(report)
    applicability_items = {
        item["area"]: item
        for item in improvements
        if item["area"].endswith("mutation applicability")
    }

    assert set(applicability_items) == {
        "data-change mutation applicability",
        "required-empty mutation applicability",
    }
    assert all(item["priority"] == "P1" for item in applicability_items.values())
    assert all("total=0; coverage=0.0%" in item["evidence"] for item in applicability_items.values())


def test_mixed_selection_compiles_one_codec_and_reports_form_negative_metrics(monkeypatch) -> None:
    def pages(group_name: str) -> tuple[BenchmarkPage, ...]:
        return tuple(
            BenchmarkPage("swde", group_name, str(index), f"{group_name}:{index}")
            for index in range(6)
        )

    groups = [
        BenchmarkGroup("swde", "camera/a", pages("camera/a")),
        BenchmarkGroup("swde", "camera/b", pages("camera/b")),
        BenchmarkGroup("swde", "book/c", pages("book/c")),
    ]

    template = Template(parts=[Hole(field="page", kind="oneof", arms=[
        ("camera", Template(parts=["<camera>fixed</camera>"])),
        ("book", Template(parts=["<book>fixed</book>"])),
    ])])
    monkeypatch.setattr(
        codec_benchmark,
        "induce_page_codec",
        lambda _pages: {
            "status": "ok",
            "unified": True,
            "form_count": 2,
            "form_names": ["camera", "book"],
            "structural_decisions": [{"decision": "oneof", "field": "page"}],
            "codec_html": "unified",
        },
    )
    compile_calls: list[str] = []

    def compile_once(codec: str, *, cache: bool = True) -> SimpleNamespace:
        compile_calls.append(codec)
        return SimpleNamespace(template=template)

    monkeypatch.setattr(codec_benchmark, "compile_codec_html", compile_once)
    monkeypatch.setattr(
        codec_benchmark,
        "assert_extract",
        lambda _plan, html: AssertResult(
            status="ok",
            extracted={"page": {"form": "camera" if "camera/" in html else "book"}},
        ),
    )
    monkeypatch.setattr(codec_benchmark, "_governance_result", lambda _template: (True, None))

    report = codec_benchmark._mixed_template_selection(groups, induction_count=2)

    assert compile_calls == ["unified"]
    assert report["groups"] == ["camera/a", "camera/b", "book/c"]
    assert report["compiled_codec_count"] == report["compile_count"] == 1
    assert report["form_count"] == 2
    assert report["form_names"] == ["camera", "book"]
    assert report["structural_decisions"] == [{"decision": "oneof", "field": "page"}]
    assert report["routing_coverage_rate"] == 1.0
    assert report["form_coverage_rate"] == 1.0
    assert report["form_accuracy"] == 2 / 3
    assert report["acceptable_form_accuracy"] == 1.0
    assert report["form_ambiguity_count"] == 8
    assert report["form_ambiguity_rate"] == 2 / 3
    assert report["negative_routing"]["same_vertical"]["false_accept_rate"] == 1.0
    assert report["negative_routing"]["same_vertical"]["acceptable_false_accept_rate"] == 0.0
    assert report["negative_routing"]["cross_vertical"]["checked"] > 0
    assert report["form_labels"][0]["acceptable_groups"] == ["camera/a", "camera/b"]
    assert report["legacy_candidate_fields"]["candidate_count"] == 1
    assert "legacy candidate fields" in report["legacy_candidate_fields"]["note"]


def test_mixed_selection_rejects_a_non_unified_tool_result(monkeypatch) -> None:
    def pages(group_name: str) -> tuple[BenchmarkPage, ...]:
        return tuple(
            BenchmarkPage("swde", group_name, str(index), f"{group_name}:{index}")
            for index in range(6)
        )

    groups = [
        BenchmarkGroup("swde", "camera/a", pages("camera/a")),
        BenchmarkGroup("swde", "book/b", pages("book/b")),
    ]
    monkeypatch.setattr(
        codec_benchmark,
        "induce_page_codec",
        lambda _pages: {"status": "ok", "unified": False, "codec_html": "legacy"},
    )

    report = codec_benchmark._mixed_template_selection(groups, induction_count=2)

    assert report == {
        "status": "tool_induction_failed",
        "tool_status": "ok",
        "tool_reason": None,
        "tool_unified": False,
    }


@pytest.mark.parametrize(
    (
        "misroute_camera_a",
        "expected_ambiguity_rate",
        "expected_wrong_rate",
        "expected_acceptable_wrong_rate",
    ),
    [(False, 2 / 3, 1 / 3, 0.0), (True, 1 / 3, 2 / 3, 1 / 3)],
)
def test_mixed_selection_distinguishes_form_label_ambiguity_from_wrong_routing(
    monkeypatch,
    misroute_camera_a: bool,
    expected_ambiguity_rate: float,
    expected_wrong_rate: float,
    expected_acceptable_wrong_rate: float,
) -> None:
    def pages(group_name: str) -> tuple[BenchmarkPage, ...]:
        return tuple(
            BenchmarkPage("swde", group_name, str(index), f"{group_name}:{index}")
            for index in range(6)
        )

    groups = [
        BenchmarkGroup("swde", "camera/a", pages("camera/a")),
        BenchmarkGroup("swde", "camera/b", pages("camera/b")),
        BenchmarkGroup("swde", "book/c", pages("book/c")),
    ]
    template = Template(parts=[Hole(field="page", kind="oneof", arms=[
        ("camera", Template(parts=["<camera>fixed</camera>"])),
        ("book", Template(parts=["<book>fixed</book>"])),
    ])])
    monkeypatch.setattr(
        codec_benchmark,
        "induce_page_codec",
        lambda _pages: {
            "status": "ok",
            "unified": True,
            "form_count": 2,
            "form_names": ["camera", "book"],
            "codec_html": "unified",
        },
    )
    monkeypatch.setattr(
        codec_benchmark,
        "compile_codec_html",
        lambda _codec, *, cache=True: SimpleNamespace(template=template),
    )

    def assert_form(_plan: object, html: str) -> AssertResult:
        is_camera_a = "camera/a" in html
        is_camera_a_holdout = is_camera_a and html.rpartition(":")[2] not in {"0", "1"}
        form = (
            "book"
            if "book/c" in html or (misroute_camera_a and is_camera_a_holdout)
            else "camera"
        )
        return AssertResult(
            status="ok",
            extracted={"page": {"form": form}},
        )

    monkeypatch.setattr(codec_benchmark, "assert_extract", assert_form)
    monkeypatch.setattr(codec_benchmark, "_governance_result", lambda _template: (True, None))

    report = codec_benchmark._mixed_template_selection(groups, induction_count=2)

    assert report["form_ambiguity_rate"] == expected_ambiguity_rate
    assert report["wrong_route_rate"] == expected_wrong_rate
    assert report["acceptable_wrong_route_rate"] == expected_acceptable_wrong_rate
    assert "candidate_overlap_rate" not in report
    assert "route_ambiguity_rate" not in report


@pytest.mark.parametrize(
    ("form_ambiguity_rate", "expects_improvement"),
    [(0.0, False), (0.25, True)],
)
def test_mixed_selection_improvement_flags_ambiguous_form_labels(
    form_ambiguity_rate: float,
    expects_improvement: bool,
) -> None:
    report = {
        "status": "ok",
        "datasets": {
            "swde": {
                "loaded_group_count": 0,
                "completed_group_count": 0,
                "summary": {"status": "not_run"},
            },
            "dragnet": {"summary": {"status": "not_run"}},
        },
        "capabilities": {
            "mixed_template_selection": {
                "status": "ok",
                "routing_coverage_rate": 1.0,
                "form_ambiguity_rate": form_ambiguity_rate,
            },
        },
    }

    improvements = codec_benchmark._find_improvements(report)
    routing = [item for item in improvements if item["area"] == "form routing ambiguity"]

    assert bool(routing) is expects_improvement
    if routing:
        assert routing[0]["evidence"] == (
            "25.0% of mixed pages selected forms whose training evidence tied across multiple route labels."
        )


def test_structure_only_selection_masks_url_and_site_identity_signals() -> None:
    page = BenchmarkPage(
        "swde",
        "camera/shop",
        "0001",
        (
            '<base href="https://shop.example/items/1"><link rel="canonical" '
            'href="https://shop.example/items/1"><main>SHOP</main>'
        ),
        url="https://shop.example/items/1",
    )

    masked = codec_benchmark._structure_only_page(page)

    assert masked.url == ""
    assert "shop.example" not in masked.html.casefold()
    assert ">shop<" not in masked.html.casefold()
    assert '<base data-wa-structure-only="1">' in masked.html
    assert '<link rel="canonical">' in masked.html


def test_dataset_benchmark_runs_without_real_llm(tmp_path: Path, monkeypatch) -> None:
    swde = tmp_path / "swde"
    dragnet = tmp_path / "dragnet"
    _write_swde_site(
        swde,
        vertical="camera",
        site="shop",
        attributes={"model": [f"Camera {i}" for i in range(8)], "price": [f"${10 + i}.00" for i in range(8)]},
    )
    _write_swde_site(
        swde,
        vertical="nbaplayer",
        site="league",
        attributes={"name": [f"Player {i}" for i in range(8)], "team": [f"Team {i}" for i in range(8)]},
    )
    _write_dragnet(dragnet)

    def forbidden_external_call(*_args, **_kwargs):
        raise AssertionError("the codec benchmark must not use network or subprocess execution")

    monkeypatch.setattr(socket, "create_connection", forbidden_external_call)
    monkeypatch.setattr(socket.socket, "connect", forbidden_external_call)
    monkeypatch.setattr(subprocess, "Popen", forbidden_external_call)
    monkeypatch.setattr(subprocess, "run", forbidden_external_call)

    report = run_codec_dataset_benchmark(
        swde_root=swde,
        dragnet_root=dragnet,
        max_swde_pages_per_site=8,
        induction_count=2,
        dev_count=2,
        test_count=2,
        dragnet_cases=1,
    )

    assert report["status"] == "ok"
    assert report["uses_real_llm"] is False
    assert len(report["datasets"]["swde"]["input_fingerprint_sha256"]) == 64
    assert len(report["datasets"]["dragnet"]["input_fingerprint_sha256"]) == 64
    assert report["datasets"]["swde"]["completed_group_count"] == 2
    assert "codec_semantic_fixed_point_rate" in report["datasets"]["swde"]["summary"]
    assert report["datasets"]["dragnet"]["completed_case_count"] == 1
    assert report["capabilities"]["mixed_template_selection"]["compiled_codec_count"] == 1
    assert report["capabilities"]["mixed_template_selection"]["form_count"] >= 2
    assert report["capabilities"]["mixed_template_selection"]["routing_coverage_rate"] == 1.0
    assert report["capabilities"]["mixed_template_selection"]["form_coverage_rate"] == 1.0
    assert report["capabilities"]["mixed_template_selection"]["structure_only"]["selection_track"] == (
        "structure_only"
    )
    swde = report["datasets"]["swde"]
    group = swde["groups"][0]
    assert group["split_manifest"]["page_id_disjoint"] is True
    assert group["split_manifest"]["content_hash_disjoint"] is True
    assert len(group["split_manifest"]["induction"]["pages"][0]["content_sha256"]) == 64
    assert set(group["candidate_audit"][0]["scores"]) == {
        "balanced_dev_score",
        "supervised_dev_score",
        "oracle_test_score",
    }
    assert group["selections"]["default"]["uses_test_labels"] is False
    assert group["selections"]["maximal"]["uses_test_labels"] is False
    assert group["selections"]["balanced"]["uses_test_labels"] is False
    assert group["selections"]["supervised"]["uses_test_labels"] is False
    assert group["selections"]["conservative"]["uses_test_labels"] is False
    assert group["selections"]["oracle_test_upper_bound"]["uses_test_labels"] is True
    assert group["selected_strategy"] == "maximal"
    assert "round_trip_passed" in group["selections"]["supervised"]["test"]
    residual_summary = group["selections"]["supervised"]["test"]["residual_breakdown_summary"]
    assert set(residual_summary) == {
        "declared_bytes",
        "unexplained_bytes",
        "zero_unexplained_page_count",
        "zero_unexplained_page_rate",
    }
    assert group["template_generation"]["induction_tracemalloc_peak_bytes"] > 0
    assert "tracemalloc_peak_bytes" not in group["template_generation"]
    assert group["runtime"]["tracemalloc_peak_bytes"] >= group["template_generation"][
        "induction_tracemalloc_peak_bytes"
    ]
    assert set(group["assert_mutation_tracks"]) == {"induction", "test"}
    for track in group["assert_mutation_tracks"].values():
        assert set(track["baseline"]) >= {
            "baseline_eligible_count",
            "baseline_eligible_coverage",
            "status_counts",
        }
        mutation = next(iter(track["mutations"].values()))
        assert set(mutation) >= {
            "rate",
            "status_counts",
            "status_ok_rate",
            "detection_rate",
            "record_preservation_rate",
            "round_trip_rate",
            "strict_all_conditions_rate",
        }
    assert set(swde["summary"]["mutation_tracks"]) == {"induction", "test"}
    assert set(swde["summary"]["mutation_tracks"]["induction"]) >= {
        "baseline",
        "status_ok_rates",
        "detection_rates",
        "record_preservation_rates",
        "round_trip_rates",
        "strict_all_conditions_rates",
    }
    assert report["improvements"]


def test_empty_benchmark_is_failed_instead_of_succeeding(tmp_path: Path) -> None:
    swde = tmp_path / "swde"
    swde.mkdir()

    report = run_codec_dataset_benchmark(
        swde_root=swde,
        dragnet_root=tmp_path / "unused-dragnet",
        dragnet_cases=0,
        induction_count=2,
        dev_count=1,
        test_count=1,
    )

    assert report["status"] == "failed"
    assert "no_swde_groups_loaded" in report["status_reasons"]
    assert report["improvements"][0]["area"] == "benchmark execution"


def test_mixed_probe_failure_is_reported_without_discarding_dataset_results(tmp_path: Path, monkeypatch) -> None:
    swde = tmp_path / "swde"
    dragnet = tmp_path / "dragnet"
    _write_swde_site(
        swde,
        vertical="camera",
        site="shop",
        attributes={"model": [f"Camera {i}" for i in range(4)]},
    )
    monkeypatch.setattr(
        codec_benchmark,
        "_mixed_template_selection",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("probe failed")),
    )

    report = run_codec_dataset_benchmark(
        swde_root=swde,
        dragnet_root=dragnet,
        dragnet_cases=0,
        max_swde_pages_per_site=4,
        induction_count=2,
        dev_count=1,
        test_count=1,
    )

    assert report["datasets"]["swde"]["completed_group_count"] == 1
    assert report["status"] == "partial"
    mixed = report["capabilities"]["mixed_template_selection"]
    assert {key: mixed[key] for key in ("status", "stage", "error_type", "error")} == {
        "status": "error",
        "stage": "mixed_template_selection.url_aware",
        "error_type": "RuntimeError",
        "error": "probe failed",
    }
    assert mixed["structure_only"]["stage"] == "mixed_template_selection.structure_only"


def test_failed_group_cleans_up_benchmark_owned_tracemalloc(monkeypatch) -> None:
    pages = tuple(
        BenchmarkPage("swde", "camera/shop", str(index), f"<p>{index}</p>", gold_fields={"model": (str(index),)})
        for index in range(4)
    )
    group = BenchmarkGroup("swde", "camera/shop", pages, ("model",))

    class FakeTraceMalloc:
        tracing = False
        stop_count = 0

        def is_tracing(self) -> bool:
            return self.tracing

        def start(self) -> None:
            self.tracing = True

        def stop(self) -> None:
            self.tracing = False
            self.stop_count += 1

    fake = FakeTraceMalloc()
    monkeypatch.setattr(codec_benchmark, "tracemalloc", fake)
    monkeypatch.setattr(codec_benchmark, "load_swde_groups", lambda *_args, **_kwargs: [group])
    monkeypatch.setattr(codec_benchmark, "build_dragnet_synthetic_cases", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(codec_benchmark, "_mixed_template_selection", lambda *_args, **_kwargs: {"status": "not_enough_groups"})

    def fail_group(*_args, **_kwargs):
        fake.start()
        raise RuntimeError("group failed")

    monkeypatch.setattr(codec_benchmark, "_run_swde_group", fail_group)

    report = run_codec_dataset_benchmark(
        swde_root="swde",
        dragnet_root="dragnet",
        dragnet_cases=0,
        max_swde_pages_per_site=4,
        induction_count=2,
        dev_count=1,
        test_count=1,
    )

    assert report["status"] == "failed"
    assert fake.stop_count == 1
    assert fake.tracing is False


def test_benchmark_cli_returns_nonzero_for_partial_report(monkeypatch) -> None:
    monkeypatch.setattr(
        benchmark_script,
        "run_codec_dataset_benchmark",
        lambda **_kwargs: {"status": "partial", "status_reasons": ["some_swde_groups_failed"]},
    )
    monkeypatch.setattr(
        "sys.argv",
        ["benchmark_codec_datasets.py", "--swde-root", "swde", "--dragnet-root", "dragnet"],
    )

    assert benchmark_script.main() == 1


def test_candidate_compilation_explicitly_bypasses_global_plan_cache() -> None:
    source = Path(codec_benchmark.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    build_candidate = next(
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_build_candidate"
    )
    compile_calls = [
        node
        for node in ast.walk(build_candidate)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "compile_codec_html"
    ]

    assert len(compile_calls) == 1
    assert any(
        keyword.arg == "cache" and isinstance(keyword.value, ast.Constant) and keyword.value.value is False
        for keyword in compile_calls[0].keywords
    )


def test_codec_benchmark_modules_cannot_import_llm_clients() -> None:
    root = Path(__file__).resolve().parents[2]
    paths = [
        root / "src/webarchiver/site_ai/codec_benchmark.py",
        root / "src/webarchiver/site_ai/codec_benchmark_datasets.py",
        root / "src/webarchiver/site_ai/codec_benchmark_metrics.py",
        root / "scripts/benchmark_codec_datasets.py",
        *sorted((root / "src/webarchiver/site_ai/template_tree").glob("*.py")),
        root / "src/webarchiver/site_ai/codec_governance.py",
        root / "src/webarchiver/site_ai/codec_governance_meta.py",
        root / "src/webarchiver/site_ai/codec_governance_validation.py",
        root / "src/webarchiver/site_ai/contracts.py",
    ]
    forbidden_modules = (
        "openai",
        "anthropic",
        "cohere",
        "mistralai",
        "litellm",
        "ollama",
        "transformers",
        "google.genai",
        "google.generativeai",
        "agent_generation",
        "cli_agent",
        "providers",
        "subprocess",
        "socket",
        "http.client",
        "urllib.request",
        "requests",
        "httpx",
        "aiohttp",
        "importlib",
    )
    forbidden_calls = {
        "__import__",
        "eval",
        "exec",
        "os.system",
        "os.popen",
        "subprocess.run",
        "subprocess.Popen",
        "socket.create_connection",
        "urllib.request.urlopen",
    }
    imports: list[str] = []
    calls: list[str] = []

    def dotted_name(node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            parent = dotted_name(node.value)
            return f"{parent}.{node.attr}" if parent else node.attr
        return None

    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.append(node.module)
            elif isinstance(node, ast.Call):
                if name := dotted_name(node.func):
                    calls.append(name)

    assert not [name for name in imports if any(part in name for part in forbidden_modules)]
    assert not [name for name in calls if name in forbidden_calls or name.endswith(".import_module")]
