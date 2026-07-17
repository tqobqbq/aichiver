from __future__ import annotations

import json
from pathlib import Path

from scripts import benchmark_codec_order_invariance as benchmark_script
from webarchiver.site_ai.codec_order_invariance_benchmark import (
    run_swde_codec_order_invariance_benchmark,
)
from webarchiver.site_ai.template_tree.model import Hole, Template


def _write_swde(root: Path, *, pages: int = 4) -> None:
    site = root / "camera" / f"camera-shop({pages})"
    truth = root / "groundtruth" / "camera"
    site.mkdir(parents=True)
    truth.mkdir(parents=True)
    for index in range(pages):
        (site / f"{index:04d}.htm").write_text(
            f"<html><body><h1>Camera {index}</h1></body></html>",
            encoding="utf-8",
        )
    lines = ["camera\tshop\tmodel", "\t".join([str(pages)] * pages)]
    lines.extend(f"{index:04d}\t1\tCamera {index}" for index in range(pages))
    (truth / "camera-shop-model.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _invariant_inducer(samples: list[dict[str, str]]) -> list[Template]:
    return [Template(
        parts=["<html><body><h1>", Hole(field="model"), "</h1></body></html>"],
        sample_count=len(samples),
    )]


def _order_sensitive_inducer(samples: list[dict[str, str]]) -> list[Template]:
    first = next(str(index) for index in range(10) if f"Camera {index}" in samples[0]["html"])
    return [Template(
        parts=["<html><body><h1>", Hole(field=f"model_{first}"), "</h1></body></html>"],
        sample_count=len(samples),
    )]


def _unused_form_inducer(samples: list[dict[str, str]]) -> list[Template]:
    return [Template(
        parts=[
            "<html><body>",
            Hole(
                field="page",
                kind="oneof",
                arms=[
                    ("heading", Template(parts=["<h1>", Hole(field="model"), "</h1>"])),
                    ("table", Template(parts=["<table><td>", Hole(field="model"), "</td></table>"])),
                ],
            ),
            "</body></html>",
        ],
        sample_count=len(samples),
    )]


def test_real_swde_page_set_is_exactly_invariant_across_three_orders(tmp_path: Path) -> None:
    _write_swde(tmp_path)

    report = run_swde_codec_order_invariance_benchmark(
        swde_root=str(tmp_path),
        include_sites=("camera/shop",),
        induction_counts=(4,),
        seed="unit-order-seed",
        production_inducer=_invariant_inducer,
    )

    assert report["status"] == "ok"
    assert report["uses_real_llm"] is False
    assert report["network_used"] is False
    assert report["configuration"]["exact_codec_sequence_bytes_required"] is True
    [row] = report["rows"]
    assert len(row["input_fingerprint_sha256"]) == 64
    assert row["exact_equality"]["gate_passed"] is True
    assert row["exact_equality"]["all_sequence_bytes_equal"] is True
    assert len(row["exact_equality"]["distinct_sequence_sha256s"]) == 1
    assert [run["order"] for run in row["orders"]] == [
        "original",
        "reverse",
        "seeded_shuffle",
    ]
    assert len({run["input_set_fingerprint_sha256"] for run in row["orders"]}) == 1
    for run in row["orders"]:
        assert run["status"] == "ok"
        assert run["induction_seconds"] >= 0
        assert run["exact_equality"]["byte_equal"] is True
        assert run["hard_gates"]["all_passed"] is True
        assert run["hard_gates"]["generated_pages_zero_drift"] is True
        assert run["hard_gates"]["masked_round_trip_all"] is True
        assert run["hard_gates"]["no_unexpected_forms"] is True
        assert run["codec_sequence"]["count"] == 1
        assert run["page_metrics"]["zero_drift_count"] == 4
        assert run["page_metrics"]["round_trip_passed"] == 4
    assert report["summary"]["hard_gate_passed_order_run_count"] == 3


def test_order_dependent_codec_fails_exact_bytes_even_when_each_codec_round_trips(tmp_path: Path) -> None:
    _write_swde(tmp_path)

    report = run_swde_codec_order_invariance_benchmark(
        swde_root=str(tmp_path),
        include_sites=("camera/shop",),
        induction_counts=(4,),
        seed="unit-order-seed",
        production_inducer=_order_sensitive_inducer,
    )

    assert report["status"] == "failed"
    [row] = report["rows"]
    assert row["exact_equality"]["gate_passed"] is False
    assert len(row["exact_equality"]["distinct_sequence_sha256s"]) >= 2
    assert any(
        run["hard_gates"]["generated_pages_zero_drift"]
        and run["hard_gates"]["masked_round_trip_all"]
        and not run["hard_gates"]["exact_codec_sequence_equality"]
        for run in row["orders"]
    )
    assert any("codec_sequence_order_dependent" in reason for reason in report["status_reasons"])


def test_declared_but_unobserved_oneof_arm_is_an_unexpected_form(tmp_path: Path) -> None:
    _write_swde(tmp_path)

    report = run_swde_codec_order_invariance_benchmark(
        swde_root=str(tmp_path),
        include_sites=("camera/shop",),
        induction_counts=(4,),
        production_inducer=_unused_form_inducer,
    )

    assert report["status"] == "failed"
    for run in report["rows"][0]["orders"]:
        assert run["page_metrics"]["unexpected_form_count"] == 1
        assert run["page_metrics"]["unexpected_forms"] == [{
            "field": "page",
            "form": "table",
            "reason": "declared_but_unobserved",
        }]
        assert run["hard_gates"]["no_unexpected_forms"] is False


def test_cli_writes_full_report_atomically_and_returns_report_status(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    output = tmp_path / "reports" / "order.json"
    output.parent.mkdir(parents=True)
    output.write_text('{"status":"old"}\n', encoding="utf-8")
    report = {
        "status": "ok",
        "status_reasons": [],
        "profile": "test-profile",
        "uses_real_llm": False,
        "network_used": False,
        "summary": {"ok_row_count": 1},
        "rows": [],
    }
    monkeypatch.setattr(
        benchmark_script,
        "run_swde_codec_order_invariance_benchmark",
        lambda **_kwargs: report,
    )

    exit_code = benchmark_script.main([
        "--swde-root", str(tmp_path / "swde"),
        "--site", "camera/shop",
        "--count", "4",
        "--seed", "cli-seed",
        "--output", str(output),
    ])

    assert exit_code == 0
    assert json.loads(output.read_text(encoding="utf-8")) == report
    assert list(output.parent.glob(f".{output.name}.*.tmp")) == []
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["status"] == "ok"
    assert envelope["output"] == str(output)
