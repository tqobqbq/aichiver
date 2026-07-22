from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

from scripts import benchmark_g2_readable_text as benchmark_script
from webarchiver.g2_benchmarks.readable_text_benchmark import (
    load_dragnet_documents,
    run_readable_text_benchmark,
    score_text_pair,
)


def _write_dragnet(root: Path) -> None:
    html_dir = root / "HTML"
    corrected_dir = root / "Corrected"
    html_dir.mkdir(parents=True)
    corrected_dir.mkdir(parents=True)
    article = (
        "Field report title This useful article body contains enough natural language for a realistic "
        "readability signal and a deterministic corrected-text comparison."
    )
    (root / "training.txt").write_text("A1\nA2\n", encoding="utf-8")
    (root / "test.txt").write_text("A2\n", encoding="utf-8")
    (html_dir / "A1.html").write_text(
        "<html lang='en'><body><nav>Home Login Subscribe</nav><main><article>"
        f"<h1>Field report title</h1><p>{article.removeprefix('Field report title ')}</p>"
        "</article></main><footer>Privacy Terms</footer></body></html>",
        encoding="utf-8",
    )
    (corrected_dir / "A1.html.corrected.txt").write_text(
        f"{article}\n\n!@#$%^&*()  COMMENTS\nA useful reader comment.",
        encoding="utf-8",
    )
    (html_dir / "A2.html").write_text(
        "<html><body><nav>Navigation only page with labels and links</nav></body></html>",
        encoding="utf-8",
    )
    (corrected_dir / "A2.html.corrected.txt").write_text(
        "A labeled article that the fallback parser failed to recover.",
        encoding="utf-8",
    )


def test_score_text_pair_reports_pooled_counts_and_leakage() -> None:
    exact = score_text_pair("Useful article body", "Useful article body")
    noisy = score_text_pair("Useful article body", "Useful article body navigation")

    assert exact["token_precision"] == 1.0
    assert exact["token_recall"] == 1.0
    assert exact["token_f1"] == 1.0
    assert exact["normalized_exact_match"] is True
    assert noisy["token_tp"] == 3
    assert noisy["token_fp"] == 1
    assert noisy["token_fn"] == 0
    assert noisy["noise_token_rate"] == 0.25
    assert noisy["token_recall"] == 1.0


def test_dragnet_loader_keeps_content_and_comments_separate(tmp_path: Path) -> None:
    _write_dragnet(tmp_path)

    documents = load_dragnet_documents(tmp_path, split="training", seed="fixed")

    assert {document.page_id for document in documents} == {"A1", "A2"}
    article = next(document for document in documents if document.page_id == "A1")
    assert "field report title" in article.gold_text
    assert "useful reader comment" not in article.gold_text
    assert article.gold_comments_text == "a useful reader comment."
    assert "useful reader comment" in article.gold_all_text
    assert len(article.html_sha256) == 64
    assert len(article.gold_sha256) == 64


def test_dragnet_loader_rejects_invalid_split_and_negative_limit(tmp_path: Path) -> None:
    _write_dragnet(tmp_path)

    with pytest.raises(ValueError, match="split must be"):
        load_dragnet_documents(tmp_path, split="trianing")
    with pytest.raises(ValueError, match="limit"):
        load_dragnet_documents(tmp_path, limit=-1)


def test_benchmark_reports_slices_cost_fallback_and_reward_invariants(tmp_path: Path) -> None:
    _write_dragnet(tmp_path)

    report = run_readable_text_benchmark(
        tmp_path,
        split="both",
        limit=2,
        reward_probe_limit=2,
        include_rows=True,
    )

    assert report["status"] == "ok"
    assert report["dataset"]["loaded_document_count"] == 3
    assert len(report["dataset"]["input_fingerprint_sha256"]) == 64
    summary = report["summary"]
    assert summary["page_count"] == 3
    assert summary["token_pooled"]["tp"] > 0
    assert summary["content_plus_comments_token_pooled"]["fn"] >= 4
    assert summary["raw_html_fallback_count"] == 0
    assert summary["empty_output_count"] == 0
    assert summary["runtime"]["html_bytes"] > 0
    assert summary["runtime"]["total_pages_per_second"] > 0
    assert "en" in summary["slices"]["language_bucket"]
    assert "short_lt_50" in summary["slices"]["gold_length_bucket"]
    assert report["quality_reward_probes"]["invariants"]["duplicate_zero"]["rate"] == 1.0
    assert report["quality_reward_probes"]["invariants"]["noisy_discounted"]["rate"] == 1.0
    assert (
        report["quality_reward_probes"]["invariants"]["sidebar_layout_class_preserves_clean_reward"]["rate"]
        == 1.0
    )
    branches = report["quality_reward_probes"]["reward_branch_probes"]["by_branch"]
    assert {name: payload["rate"] for name, payload in branches.items()} == {
        "duplicate_overrides_hub": 1.0,
        "hub_strong": 1.0,
        "hub_weak": 1.0,
        "malformed_quality_fails_open": 1.0,
    }
    assert not any(item["area"] == "empty extraction" for item in report["improvements"])
    assert not any(item["area"] == "attribute noise scope" for item in report["improvements"])
    assert len(report["rows"]) == 3


def test_benchmark_status_is_failed_when_dataset_is_missing(tmp_path: Path) -> None:
    report = run_readable_text_benchmark(tmp_path / "missing", split="test", limit=1)

    assert report["status"] == "failed"
    assert "dataset_load_errors" in report["status_reasons"]
    assert "no_documents_loaded" in report["status_reasons"]
    assert report["summary"] == {"status": "no_rows", "page_count": 0}


def test_cli_writes_atomic_json_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dragnet = tmp_path / "dragnet"
    output = tmp_path / "report.json"
    _write_dragnet(dragnet)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "benchmark_g2_readable_text.py",
            "--dragnet-root",
            str(dragnet),
            "--split",
            "test",
            "--limit",
            "1",
            "--reward-probe-limit",
            "1",
            "--output",
            str(output),
        ],
    )

    assert benchmark_script.main() == 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["profile"] == "g2-dragnet-readable-text-v1"
    assert payload["dataset"]["loaded_document_count"] == 1
    assert not output.with_name(f".{output.name}.tmp").exists()
