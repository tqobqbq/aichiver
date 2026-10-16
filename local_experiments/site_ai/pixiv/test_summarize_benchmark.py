from __future__ import annotations

import json
from pathlib import Path

from local_experiments.site_ai.pixiv.summarize_benchmark import (
    _round_summary,
    build_report,
)


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False),
        encoding="utf-8",
    )


def _keys(value: object) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {key for item in value.values() for key in _keys(item)}
    if isinstance(value, list):
        return {key for item in value for key in _keys(item)}
    return set()


def test_round_summary_drops_legacy_proposal_digest_fields(tmp_path: Path) -> None:
    root = tmp_path / "round"
    _write_json(
        root / "round-report.json",
        {
            "status": "completed",
            "candidate": {
                "commit_oid": "a" * 40,
                "tree": [{"path": "router.py", "bytes": 10}],
                "knowledge_manifest_sha256": "deadbeef",
                "knowledge_topics": [{"sha256": "bad"}],
            },
            # This is a legacy report shape.  It must not be copied into the
            # current benchmark summary, even when old round files are read.
            "knowledge_proposal": {
                "manifest_sha256": "deadbeef",
                "topics": [{"sha256": "bad"}],
            },
        },
    )
    _write_json(root / "activation-report.json", {"status": "not_run"})
    _write_json(
        root / "host-checkpoints" / "first-candidate.json",
        {
            "first_candidate_file": {
                "path": "router.py",
                "bytes": 10,
                "sha256": "bad",
            }
        },
    )

    summary = _round_summary(
        tmp_path,
        "round",
        "gpt-5.6-luna",
        "max",
        "test",
    )

    assert summary["candidate"] == {
        "commit_oid": "a" * 40,
        "file_count": 1,
        "total_bytes": 10,
        "paths": ["router.py"],
    }
    assert "knowledge_proposal" not in summary
    assert not {
        "sha256",
        "manifest_sha256",
        "knowledge_manifest_sha256",
        "candidate_sha256",
    } & _keys(summary)
    assert summary["first_candidate_file"] == {
        "path": "router.py",
        "bytes": 10,
    }


def test_benchmark_report_describes_controller_notes_governance(tmp_path: Path) -> None:
    report = build_report(tmp_path)

    assert report["clean_room_rules"]["global_notes_auto_promoted"] is False
    assert "controller LLM" in report["review_note"]
    assert "human review" not in report["review_note"]
    assert all(
        item["notes_governance"] == {
            "round_local_only": True,
            "baseline_auto_updated": False,
            "controller_review_required": True,
        }
        for item in report["rounds"]
    )


def _write_round_fixture(
    rounds_root: Path,
    round_id: str,
    *,
    status: str = "completed",
    formal_inputs_changed: bool = False,
    live_status: str = "qualified",
    live_percent: float = 90.0,
    inconclusive_reason: str | None = None,
) -> None:
    root = rounds_root / round_id
    _write_json(
        root / "round-report.json",
        {
            "round_id": round_id,
            "status": status,
            "formal_inputs_changed_during_round": formal_inputs_changed,
            "inconclusive_reason": inconclusive_reason,
            "candidate": {
                "commit_oid": "a" * 40,
                "tree": [{"path": "router.py", "bytes": 10}],
            },
            "generation_metrics": {
                "elapsed_seconds": 10,
                "total_tokens": 100,
            },
        },
    )
    _write_json(
        root / "evaluation.json",
        {"status": "qualified", "score": {"percent": 80}},
    )
    _write_json(
        root / "live-evaluation.json",
        {"status": live_status, "score": {"percent": live_percent}},
    )


def test_ranking_only_uses_completed_rounds_with_stable_formal_inputs(
    tmp_path: Path,
) -> None:
    _write_round_fixture(tmp_path, "luna-max-r03", live_percent=82)
    _write_round_fixture(
        tmp_path,
        "luna-max-r04",
        status="inconclusive",
        inconclusive_reason="codex_turn_timeout",
        live_percent=99,
    )
    _write_round_fixture(
        tmp_path,
        "terra-max-r01",
        status="failed",
        live_percent=98,
    )
    _write_round_fixture(
        tmp_path,
        "terra-ultra-r01",
        formal_inputs_changed=True,
        live_percent=97,
    )

    report = build_report(tmp_path)

    by_id = {item["round_id"]: item for item in report["rounds"]}
    assert "luna-max-r04" in by_id
    assert by_id["luna-max-r03"]["comparison_eligible"] is True
    assert by_id["luna-max-r04"]["comparison_eligible"] is False
    assert by_id["luna-max-r04"]["inconclusive_reason"] == "codex_turn_timeout"
    assert by_id["terra-max-r01"]["comparison_eligible"] is False
    assert by_id["terra-ultra-r01"]["comparison_eligible"] is False
    assert report["qualified_round_ids"] == ["luna-max-r03"]
    assert [item["round_id"] for item in report["ranking"]] == [
        "luna-max-r03"
    ]


def test_unproven_formal_input_stability_is_not_comparable(tmp_path: Path) -> None:
    _write_round_fixture(tmp_path, "luna-max-r03")
    report_path = tmp_path / "luna-max-r03" / "round-report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report.pop("formal_inputs_changed_during_round")
    report_path.write_text(json.dumps(report), encoding="utf-8")

    summary = _round_summary(
        tmp_path,
        "luna-max-r03",
        "gpt-5.6-luna",
        "max",
        "test",
    )

    assert summary["comparison_eligible"] is False
    assert build_report(tmp_path)["qualified_round_ids"] == []


def test_structured_llm_timeout_is_projected_as_inconclusive_without_rewriting(
    tmp_path: Path,
) -> None:
    _write_round_fixture(
        tmp_path,
        "luna-max-r04",
        status="failed",
        inconclusive_reason=None,
    )
    report_path = tmp_path / "luna-max-r04" / "round-report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["failure"] = {
        "kind": "LLMError", "adapter": "codex", "timed_out": True,
    }
    original = json.dumps(report, ensure_ascii=False, sort_keys=True)
    report_path.write_text(original, encoding="utf-8")

    summary = _round_summary(
        tmp_path,
        "luna-max-r04",
        "gpt-5.6-luna",
        "max",
        "test",
    )

    assert summary["inconclusive_reason"] == "codex_turn_timeout"
    assert summary["comparison_eligible"] is False
    assert report_path.read_text(encoding="utf-8") == original
