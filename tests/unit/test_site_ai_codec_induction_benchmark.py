from __future__ import annotations

import ast
import math
from pathlib import Path

from webarchiver.site_ai.codec_induction_benchmark import (
    _annotate_adjacent_growth,
    _power_law_slope,
    _scaling_summary,
    run_codec_induction_benchmark,
)
from webarchiver.site_ai.template_tree.model import Hole, Template


def _write_swde(root: Path) -> None:
    site = root / "camera" / "camera-shop(4)"
    truth = root / "groundtruth" / "camera"
    site.mkdir(parents=True)
    truth.mkdir(parents=True)
    for index in range(4):
        detail = (
            f"<article><h1>Camera {index}</h1></article>"
            if index % 2 == 0
            else f"<table><tr><td>Camera {index}</td></tr></table>"
        )
        (site / f"{index:04d}.htm").write_text(
            f"<html><body>{detail}</body></html>",
            encoding="utf-8",
        )
    lines = ["camera\tshop\tmodel", "4\t4\t4\t4"]
    lines.extend(f"{index:04d}\t1\tCamera {index}" for index in range(4))
    (truth / "camera-shop-model.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _shape_template(shape: str, sample_count: int) -> Template:
    detail = (
        ["<article><h1>", Hole(field="model"), "</h1></article>"]
        if shape == "article"
        else ["<table><tr><td>", Hole(field="model"), "</td></tr></table>"]
    )
    return Template(parts=["<html><body>", *detail, "</body></html>"], sample_count=sample_count)


def _legacy_clustered(samples: list[dict[str, str]]) -> list[Template]:
    shapes = {
        shape: sum(f"<{shape}" in sample["html"] for sample in samples)
        for shape in ("article", "table")
    }
    return [_shape_template(shape, count) for shape, count in shapes.items() if count]


def _production_unified(samples: list[dict[str, str]]) -> list[Template]:
    present = [
        shape
        for shape in ("article", "table")
        if any(f"<{shape}" in sample["html"] for sample in samples)
    ]
    if len(present) == 1:
        return [_shape_template(present[0], len(samples))]
    arms = [
        (
            shape,
            Template(parts=(
                ["<article><h1>", Hole(field="model"), "</h1></article>"]
                if shape == "article"
                else ["<table><tr><td>", Hole(field="model"), "</td></tr></table>"]
            )),
        )
        for shape in present
    ]
    return [Template(
        parts=[
            "<html><body>",
            Hole(field="page", kind="oneof", arms=arms),
            "</body></html>",
        ],
        sample_count=len(samples),
    )]


def test_induction_scaling_compares_changed_contracts_under_independent_hard_gates(tmp_path: Path) -> None:
    _write_swde(tmp_path)

    report = run_codec_induction_benchmark(
        swde_root=tmp_path,
        include_sites=("camera/shop",),
        induction_counts=(2, 4),
        legacy_inducer=_legacy_clustered,
        production_inducer=_production_unified,
    )

    assert report["status"] == "ok"
    assert report["profile"] == "webarchiver-codec-induction-production-comparison-v4"
    assert report["uses_real_llm"] is False
    assert report["configuration"]["tracemalloc_enabled"] is False
    assert report["configuration"]["timing_scope"] == "inducer_call_only"
    assert report["configuration"]["algorithm_contract_changed"] is True
    assert report["configuration"]["codec_digest_equality_required"] is False
    assert [row["induction_count"] for row in report["rows"]] == [2, 4]
    for row in report["rows"]:
        assert row["status"] == "ok"
        assert set(row["implementations"]) == {"legacy", "production"}
        assert row["comparison"]["production_speedup_x"] > 0
        assert row["comparison"]["algorithm_contract_changed"] is True
        assert row["comparison"]["codec_digest_equality_required"] is False
        assert set(row["comparison"]["quality"]) == {
            "legacy",
            "production",
            "delta_production_minus_legacy",
        }
        for name, implementation in row["implementations"].items():
            assert implementation["status"] == "ok"
            assert implementation["generated_pages_zero_drift"] is True
            assert implementation["generated_page_ok_count"] == row["induction_count"]
            assert implementation["round_trip_passed"] == implementation["round_trip_checked"] == row["induction_count"]
            assert implementation["seconds_per_page"] > 0
            assert implementation["sample_count_total"] == row["induction_count"]
            if name == "production":
                assert implementation["maximal"]["sample_count"] == row["induction_count"]
            assert implementation["maximal"]["fixed_point"] is True
            assert implementation["maximal"]["semantic_fixed_point"] is True
            assert implementation["maximal"]["governance_passed"] is True
            assert implementation["strict_page_coverage_count"] == row["induction_count"]
            assert implementation["strict_page_coverage_rate"] == 1.0
            assert all("_records" not in candidate for candidate in implementation["candidates"])
            assert all(route["route_kind"] == "strict" for route in implementation["page_routes"])

        production = row["implementations"]["production"]
        assert production["candidate_count"] == 1
        assert production["unified_single_codec"] is True
        if row["induction_count"] == 4:
            legacy = row["implementations"]["legacy"]
            assert legacy["candidate_count"] == 2
            assert legacy["route_split"] is True
            assert production["form_count"] == 2
            assert row["comparison"]["candidate_codec_digests_equal"] is False
            quality = row["comparison"]["quality"]
            assert quality["legacy"]["field_micro_f1"] == 1.0
            assert quality["production"]["field_micro_f1"] == 1.0
            assert quality["delta_production_minus_legacy"]["field_micro_f1"] == 0.0
            assert quality["delta_production_minus_legacy"]["candidate_count"] == -1
            assert quality["production"]["field_mapped_field_count"] == 1
            assert quality["production"]["field_cross_field_duplicate_value_rate"] == 0.0
            assert quality["production"]["field_cross_field_duplicate_page_rate"] == 0.0
            assert quality["production"]["field_overcapture_candidate_count"] == 0

    for name in ("legacy", "production"):
        summary = report["summary"]["implementations"][name]
        assert summary["generated_page_zero_drift_run_rate"] == 1.0
        assert summary["generated_page_ok_rate"] == 1.0
        assert summary["round_trip_rate"] == 1.0
        scaling = report["scaling"]["implementations"][name]
        assert scaling["elapsed_seconds_total"] > 0
        assert scaling["seconds_per_page"] > 0
        assert scaling["by_k"][1]["adjacent_k_growth_x"] > 0
        assert scaling["by_group"][0]["power_law_slope"] is not None
    assert report["summary"]["hard_gate_paired_run_count"] == 2
    assert report["summary"]["production_unified_run_rate"] == 1.0
    assert report["summary"]["production_speedup_total_x"] > 0


def test_scaling_math_reports_adjacent_growth_power_slope_and_total_speedup() -> None:
    rows = [
        _synthetic_row(2, legacy_seconds=4.0, production_seconds=2.0),
        _synthetic_row(4, legacy_seconds=16.0, production_seconds=4.0),
        _synthetic_row(8, legacy_seconds=64.0, production_seconds=8.0),
    ]

    _annotate_adjacent_growth(rows)
    scaling = _scaling_summary(rows)

    legacy = scaling["implementations"]["legacy"]
    production = scaling["implementations"]["production"]
    assert math.isclose(legacy["power_law_slope_by_k_total"], 2.0)
    assert math.isclose(production["power_law_slope_by_k_total"], 1.0)
    assert legacy["by_k"][1]["adjacent_k_growth_x"] == 4.0
    assert production["by_k"][1]["adjacent_k_growth_x"] == 2.0
    assert legacy["by_k"][1]["adjacent_seconds_per_page_growth_x"] == 2.0
    assert production["by_k"][1]["adjacent_seconds_per_page_growth_x"] == 1.0
    assert legacy["seconds_per_page"] == 84.0 / 14.0
    assert production["seconds_per_page"] == 14.0 / 14.0
    assert scaling["comparison"]["production_speedup_total_x"] == 6.0
    assert math.isclose(_power_law_slope([(2, 4.0), (4, 16.0), (8, 64.0)]), 2.0)


def test_contract_changed_rows_remain_valid_speedup_pairs() -> None:
    row = _synthetic_row(2, legacy_seconds=4.0, production_seconds=1.0)
    row["comparison"]["candidate_codec_digests_equal"] = False

    scaling = _scaling_summary([row])

    assert scaling["implementations"]["legacy"]["elapsed_seconds_total"] == 4.0
    assert scaling["implementations"]["production"]["elapsed_seconds_total"] == 1.0
    assert scaling["comparison"]["paired_run_count"] == 1
    assert scaling["comparison"]["hard_gate_eligible_run_count"] == 1
    assert scaling["comparison"]["production_speedup_total_x"] == 4.0


def test_production_multi_codec_result_fails_its_contract_gate(tmp_path: Path) -> None:
    _write_swde(tmp_path)

    report = run_codec_induction_benchmark(
        swde_root=tmp_path,
        include_sites=("camera/shop",),
        induction_counts=(4,),
        legacy_inducer=_legacy_clustered,
        production_inducer=_legacy_clustered,
    )

    row = report["rows"][0]
    assert row["status"] == "failed_hard_gate"
    assert row["implementations"]["legacy"]["status"] == "ok"
    assert row["implementations"]["production"]["status"] == "failed_hard_gate"
    assert row["implementations"]["production"]["candidate_count"] == 2
    assert row["implementations"]["production"]["unified_single_codec"] is False
    assert row["comparison"]["independent_hard_gates_passed"] is False
    assert report["scaling"]["comparison"]["hard_gate_eligible_run_count"] == 0


def test_induction_scaling_benchmark_has_no_llm_or_tracemalloc_dependency() -> None:
    source = Path("src/webarchiver/site_ai/codec_induction_benchmark.py").read_text(encoding="utf-8")
    imports = {
        alias.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    assert not {name for name in imports if "openai" in name or "llm" in name or "provider" in name}
    assert "tracemalloc" not in imports


def test_induction_scaling_benchmark_fails_closed_when_legacy_is_unavailable(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from webarchiver.site_ai import codec_induction_benchmark

    monkeypatch.setattr(codec_induction_benchmark, "_load_legacy_inducer", lambda: None)
    report = run_codec_induction_benchmark(
        swde_root=tmp_path,
        include_sites=(),
        induction_counts=(2,),
    )

    assert report["status"] == "failed"
    assert report["errors"] == [{"kind": "implementation_unavailable", "implementation": "legacy"}]
    assert report["rows"] == []


def test_induction_scaling_benchmark_fails_closed_on_missing_inputs(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    report = run_codec_induction_benchmark(
        swde_root=empty,
        include_sites=(),
        induction_counts=(2,),
    )
    assert report["status"] == "failed"
    assert report["summary"]["run_count"] == 0

    dataset = tmp_path / "dataset"
    _write_swde(dataset)
    report = run_codec_induction_benchmark(
        swde_root=dataset,
        include_sites=("camera/shop",),
        induction_counts=(5,),
    )
    assert report["status"] == "partial"
    assert report["rows"][0]["status"] == "insufficient_pages"


def _synthetic_row(count: int, *, legacy_seconds: float, production_seconds: float) -> dict:
    return {
        "group": "camera/shop",
        "induction_count": count,
        "status": "ok",
        "implementations": {
            "legacy": _synthetic_run(count, legacy_seconds),
            "production": _synthetic_run(count, production_seconds),
        },
        "comparison": {
            "algorithm_contract_changed": True,
            "candidate_codec_digests_equal": False,
        },
    }


def _synthetic_run(count: int, seconds: float) -> dict:
    return {
        "status": "ok",
        "induction_count": count,
        "induction_seconds": seconds,
        "seconds_per_page": seconds / count,
    }
