from __future__ import annotations

import json
from pathlib import Path

from local_experiments.site_ai.pixiv.evaluate_live import evaluate


def _write(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def test_live_evaluator_marks_missing_activation_ineligible(tmp_path: Path) -> None:
    result = evaluate(tmp_path)

    assert result["status"] == "ineligible"
    assert result["score"] is None


def test_live_evaluator_recognizes_populated_exact_candidate(tmp_path: Path) -> None:
    commit = "a" * 40
    _write(
        tmp_path / "round-report.json",
        {
            "round_id": "synthetic-live",
            "candidate": {"commit_oid": commit},
        },
    )
    _write(
        tmp_path / "evaluation.json",
        {"status": "qualified"},
    )
    commands = [
        {
            "name": f"activated-capture-{index}",
            "returncode": 0,
            "timed_out": False,
        }
        for index in range(1, 4)
    ]
    commands.append(
        {
            "name": "activated-frontier",
            "returncode": 0,
            "timed_out": False,
        }
    )
    _write(
        tmp_path / "activation-report.json",
        {
            "status": "activated_probe_complete",
            "knowledge_promoted": False,
            "formal_inputs_changed_during_round": False,
            "final_job": {"state": "succeeded"},
            "binding_after_probe": {
                "package_active": True,
                "pending_package_id": None,
                "current_commit_oid": commit,
            },
            "live_commands": commands,
            "platform_counts_after": {"periodic_plans": 1},
            "candidate_tables": {
                "works": {
                    "row_count": 3,
                    "columns": [
                        {"name": "work_id"},
                        {"name": "work_kind"},
                        {"name": "title"},
                        {"name": "caption"},
                        {"name": "creator_id"},
                        {"name": "published_at"},
                        {"name": "source_updated_at"},
                        {"name": "observed_at"},
                        {"name": "novel_body"},
                    ],
                    "sample_rows": [
                        {
                            "work_id": 11,
                            "work_kind": "novel",
                            "title": "マリア様がみてる sample",
                            "caption": "caption",
                            "creator_id": 5,
                            "published_at": "2026-01-01T00:00:00+00:00",
                            "source_updated_at": "2026-01-02T00:00:00+00:00",
                            "observed_at": "2026-08-31T00:00:00+00:00",
                            "novel_body": {"chars": 800, "prefix": "x" * 500},
                        },
                        {
                            "work_id": 12,
                            "work_kind": "manga",
                            "title": "マリア様がみてる manga",
                            "caption": "caption",
                            "creator_id": 6,
                            "published_at": "2026-01-01T00:00:00+00:00",
                            "source_updated_at": "2026-01-02T00:00:00+00:00",
                            "observed_at": "2026-08-31T00:00:00+00:00",
                        },
                    ],
                },
                "media": {
                    "row_count": 2,
                    "columns": [
                        {"name": "work_id"},
                        {"name": "page_index"},
                        {"name": "original_url"},
                        {"name": "observed_at"},
                    ],
                    "sample_rows": [
                        {
                            "work_id": 12,
                            "page_index": 0,
                            "original_url": "https://i.pximg.net/img-original/example.jpg",
                            "observed_at": "2026-08-31T00:00:00+00:00",
                        }
                    ],
                },
                "tags": {
                    "row_count": 2,
                    "columns": [
                        {"name": "work_id"},
                        {"name": "tag"},
                    ],
                    "sample_rows": [
                        {"work_id": 11, "tag": "マリア様がみてる"}
                    ],
                },
            },
        },
    )

    result = evaluate(tmp_path)

    assert result["status"] == "qualified"
    assert result["score"]["percent"] >= 80
    assert result["critical_failures"] == []
    assert next(
        finding["status"] for finding in result["findings"]
        if finding["key"] == "production_activation"
    ) == "pass"
    assert result["candidate_row_counts"] == {
        "media": 2,
        "tags": 2,
        "works": 3,
    }
