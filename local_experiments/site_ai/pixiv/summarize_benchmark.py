#!/usr/bin/env python3
"""Aggregate clean-room Pixiv authoring rounds into one review report."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


DEFAULT_ROUNDS_ROOT = Path(__file__).resolve().with_name("rounds")
DEFAULT_OUTPUT_JSON = Path("/mnt/data/aichiver_site_ai_pixiv_benchmark.json")
DEFAULT_OUTPUT_MARKDOWN = Path("/mnt/data/aichiver_site_ai_pixiv_benchmark.md")
ROUND_SPECS = (
    ("luna-max-r03", "gpt-5.6-luna", "max", "stable baseline"),
    (
        "luna-max-r04",
        "gpt-5.6-luna",
        "max",
        "stable-input timeout classification",
    ),
    ("terra-max-r01", "gpt-5.6-terra", "max", "quality escalation / comparison"),
    ("terra-ultra-r01", "gpt-5.6-terra", "ultra", "maximum-quality escalation"),
    ("luna-xhigh-r01", "gpt-5.6-luna", "xhigh", "lower-effort comparison"),
)


def _load(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"_read_error": True}
    return value if isinstance(value, dict) else {"_read_error": True}


def _score(value: dict[str, Any] | None) -> dict[str, Any] | None:
    score = value.get("score") if isinstance(value, dict) else None
    return score if isinstance(score, dict) else None


def _failed_findings(value: dict[str, Any] | None) -> list[dict[str, Any]]:
    findings = value.get("findings") if isinstance(value, dict) else None
    if not isinstance(findings, list):
        return []
    return [
        {
            "key": item.get("key"),
            "status": item.get("status"),
            "points": item.get("points"),
            "maximum": item.get("maximum"),
            "summary": item.get("summary"),
            "evidence": item.get("evidence"),
        }
        for item in findings
        if isinstance(item, dict) and item.get("status") != "pass"
    ]


def _candidate_inventory(report: dict[str, Any] | None) -> dict[str, Any]:
    candidate = report.get("candidate") if isinstance(report, dict) else None
    if not isinstance(candidate, dict):
        return {
            "commit_oid": None,
            "file_count": 0,
            "total_bytes": 0,
            "paths": [],
        }
    tree = candidate.get("tree")
    if not isinstance(tree, list):
        tree = []
    files = [item for item in tree if isinstance(item, dict)]
    return {
        "commit_oid": candidate.get("commit_oid"),
        "file_count": len(files),
        "total_bytes": sum(
            int(item.get("bytes", 0))
            for item in files
            if isinstance(item.get("bytes", 0), int)
        ),
        "paths": [item.get("path") for item in files],
    }


def _first_candidate(round_root: Path) -> dict[str, Any] | None:
    checkpoint = _load(round_root / "host-checkpoints" / "first-candidate.json")
    if not isinstance(checkpoint, dict):
        return None
    first = checkpoint.get("first_candidate_file")
    if not isinstance(first, dict):
        return None
    # Checkpoints from older drivers may carry a content digest.  The
    # benchmark only needs the observable first-file shape; do not propagate
    # legacy digest/fingerprint fields into a current comparison report.
    allowed = ("path", "bytes", "kind", "observed_at")
    return {key: first[key] for key in allowed if key in first}


def _metrics(report: dict[str, Any] | None, field: str) -> dict[str, Any]:
    value = report.get(field) if isinstance(report, dict) else None
    if not isinstance(value, dict):
        return {}
    return {
        name: value[name]
        for name in (
            "turns", "elapsed_seconds", "input_tokens", "cached_input_tokens",
            "output_tokens", "reasoning_output_tokens", "total_tokens",
            "tool_call_count", "timed_out", "failure_categories",
        )
        if name in value
    }


def _inconclusive_reason(report: dict[str, Any] | None) -> str | None:
    """Use the round classification and the provider-neutral error metrics."""

    if not isinstance(report, dict):
        return None
    explicit = report.get("inconclusive_reason")
    if isinstance(explicit, str) and explicit:
        return explicit
    failure = report.get("failure")
    if isinstance(failure, dict) and failure.get("adapter") == "codex" and failure.get("timed_out") is True:
        return "codex_turn_timeout"
    return None

def _round_summary(
    rounds_root: Path,
    round_id: str,
    model: str,
    effort: str,
    purpose: str,
) -> dict[str, Any]:
    root = rounds_root / round_id
    report = _load(root / "round-report.json")
    static = _load(root / "evaluation.json")
    activation = _load(root / "activation-report.json")
    live = _load(root / "live-evaluation.json")
    final_job = report.get("final_job") if isinstance(report, dict) else None
    provider = report.get("provider_event_summary") if isinstance(report, dict) else None
    round_status = report.get("status") if isinstance(report, dict) else None
    formal_inputs_changed = (
        report.get("formal_inputs_changed_during_round")
        if isinstance(report, dict)
        else None
    )
    comparison_eligible = (
        round_status == "completed" and formal_inputs_changed is False
    )
    return {
        "round_id": round_id,
        "model": model,
        "effort": effort,
        "purpose": purpose,
        "present": root.is_dir(),
        "round_status": round_status,
        "final_job_state": (
            final_job.get("state") if isinstance(final_job, dict) else None
        ),
        "formal_inputs_changed": formal_inputs_changed,
        "formal_inputs_changed_paths": (
            report.get("formal_inputs_changed_paths")
            if isinstance(report, dict)
            else None
        ),
        "inconclusive_reason": _inconclusive_reason(report),
        "comparison_eligible": comparison_eligible,
        "static_status": static.get("status") if isinstance(static, dict) else None,
        "static_score": _score(static),
        "static_critical_failures": (
            static.get("critical_failures") if isinstance(static, dict) else None
        ),
        "static_nonpassing": _failed_findings(static),
        "activation_status": (
            activation.get("status") if isinstance(activation, dict) else None
        ),
        # A round-local note is never promoted by the generation or activation
        # driver.  The experiment-controller LLM may explicitly review and
        # update the shared baseline after the round; that separate action is
        # intentionally not inferred from package activation reports.
        "notes_governance": {
            "round_local_only": True,
            "baseline_auto_updated": False,
            "controller_review_required": True,
        },
        "live_status": live.get("status") if isinstance(live, dict) else None,
        "live_score": _score(live),
        "live_critical_failures": (
            live.get("critical_failures") if isinstance(live, dict) else None
        ),
        "live_nonpassing": _failed_findings(live),
        "candidate_row_counts": (
            live.get("candidate_row_counts") if isinstance(live, dict) else None
        ),
        "candidate": _candidate_inventory(report),
        "first_candidate_file": _first_candidate(root),
        "generation_metrics": _metrics(report, "generation_metrics"),
        "discovery_metrics": _metrics(report, "discovery_metrics"),
        "provider_event_summary": provider if isinstance(provider, dict) else None,
        "new_tables_during_authoring": (
            report.get("new_tables_during_authoring")
            if isinstance(report, dict)
            else None
        ),
    }


def _ranking(rounds: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # A score from an interrupted, timed-out, or input-mutated round is useful
    # for diagnostics but cannot support a model comparison.  Keep the gate
    # explicit here instead of relying on missing live/static files to happen
    # to push such a round to the bottom of the sort.
    eligible = [
        item
        for item in rounds
        if item.get("present")
        and item.get("round_status") == "completed"
        and item.get("formal_inputs_changed") is False
    ]

    def key(item: dict[str, Any]) -> tuple[int, float, float, float]:
        live = item.get("live_score")
        static = item.get("static_score")
        metrics = item.get("generation_metrics")
        live_percent = (
            float(live.get("percent", 0.0)) if isinstance(live, dict) else 0.0
        )
        static_percent = (
            float(static.get("percent", 0.0))
            if isinstance(static, dict)
            else 0.0
        )
        elapsed = (
            float(metrics.get("elapsed_seconds", 10**12))
            if isinstance(metrics, dict)
            else 10**12
        )
        return (
            1 if item.get("live_status") == "qualified" else 0,
            live_percent,
            static_percent,
            -elapsed,
        )

    ordered = sorted(eligible, key=key, reverse=True)
    return [
        {
            "rank": index,
            "round_id": item["round_id"],
            "model": item["model"],
            "effort": item["effort"],
            "static_status": item.get("static_status"),
            "static_percent": (
                item["static_score"].get("percent")
                if isinstance(item.get("static_score"), dict)
                else None
            ),
            "live_status": item.get("live_status"),
            "live_percent": (
                item["live_score"].get("percent")
                if isinstance(item.get("live_score"), dict)
                else None
            ),
            "elapsed_seconds": (
                item["generation_metrics"].get("elapsed_seconds")
                if isinstance(item.get("generation_metrics"), dict)
                else None
            ),
            "total_tokens": (
                item["generation_metrics"].get("total_tokens")
                if isinstance(item.get("generation_metrics"), dict)
                else None
            ),
        }
        for index, item in enumerate(ordered, start=1)
    ]


def build_report(rounds_root: Path) -> dict[str, Any]:
    rounds = [
        _round_summary(rounds_root, round_id, model, effort, purpose)
        for round_id, model, effort, purpose in ROUND_SPECS
    ]
    qualified = [
        item
        for item in rounds
        if item.get("comparison_eligible") is True
        and item.get("live_status") == "qualified"
    ]
    return {
        "profile": "aichiver-site-ai-pixiv-benchmark-summary-v1",
        "generated_at": datetime.now(UTC).isoformat(),
        "subject_term": "マリア様がみてる",
        "clean_room_rules": {
            "initial_urls_are_observations_only": True,
            "site_specific_prompt_hints": False,
            "prior_round_outputs_exposed_to_new_rounds": False,
            "global_notes_auto_promoted": False,
            "single_codex_turn_seconds": 5400,
            "other_generation_budget_caps": False,
            "ranking_requires_completed_stable_inputs": True,
        },
        "rounds": rounds,
        "qualified_round_ids": [item["round_id"] for item in qualified],
        "full_flow_working": bool(qualified),
        "ranking": _ranking(rounds),
        "review_note": (
            "Round-local GLOBAL_NOTES are never inherited or updated automatically. "
            "After each round, the experiment-controller LLM may explicitly "
            "de-noise and generalize a reusable lesson before replacing the shared "
            "baseline; generator edits and package Accept do not update it."
        ),
    }


def _markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Aichiver Site-AI Pixiv benchmark",
        "",
        f"Generated: {report['generated_at']}",
        "",
        f"Full production flow working: **{report['full_flow_working']}**",
        "",
        "## Ranking",
        "",
        "| Rank | Round | Model | Effort | Static | Live | Elapsed s | Tokens |",
        "|---:|---|---|---|---:|---:|---:|---:|",
    ]
    for item in report["ranking"]:
        lines.append(
            "| {rank} | `{round_id}` | `{model}` | `{effort}` | {static} | "
            "{live} | {elapsed} | {tokens} |".format(
                rank=item["rank"],
                round_id=item["round_id"],
                model=item["model"],
                effort=item["effort"],
                static=(
                    f"{item['static_percent']}% ({item['static_status']})"
                    if item["static_percent"] is not None
                    else "—"
                ),
                live=(
                    f"{item['live_percent']}% ({item['live_status']})"
                    if item["live_percent"] is not None
                    else "—"
                ),
                elapsed=item["elapsed_seconds"] or "—",
                tokens=item["total_tokens"] or "—",
            )
        )
    lines.extend(["", "## Round details", ""])
    for item in report["rounds"]:
        if not item["present"]:
            continue
        lines.extend(
            [
                f"### {item['round_id']}",
                "",
                f"- Model/effort: `{item['model']}` / `{item['effort']}`",
                f"- Round/final job: `{item['round_status']}` / `{item['final_job_state']}`",
                f"- Formal inputs changed: `{item['formal_inputs_changed']}`",
                f"- Static: `{item['static_status']}` — `{item['static_score']}`",
                f"- Activation: `{item['activation_status']}`",
                f"- Live: `{item['live_status']}` — `{item['live_score']}`",
                f"- Candidate: {item['candidate']['file_count']} files, "
                f"{item['candidate']['total_bytes']} bytes",
                f"- Candidate rows: `{item['candidate_row_counts']}`",
                f"- Notes governance: `{item['notes_governance']}`",
                "",
            ]
        )
        for label, findings in (
            ("Static non-passing", item["static_nonpassing"]),
            ("Live non-passing", item["live_nonpassing"]),
        ):
            if findings:
                lines.append(f"**{label}:**")
                for finding in findings:
                    lines.append(
                        f"- `{finding['key']}`: {finding['status']} "
                        f"({finding['points']}/{finding['maximum']}) — "
                        f"{finding['summary']}"
                    )
                lines.append("")
    lines.extend(
        [
            "## Review boundary",
            "",
            "Round-local GLOBAL_NOTES were not automatically inherited or updated. "
            "The experiment-controller LLM must separately de-noise and generalize "
            "a reusable lesson before explicitly replacing the shared baseline; "
            "package Accept is unrelated to that decision.",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds-root", type=Path, default=DEFAULT_ROUNDS_ROOT)
    parser.add_argument("--json-output", type=Path, default=DEFAULT_OUTPUT_JSON)
    parser.add_argument(
        "--markdown-output",
        type=Path,
        default=DEFAULT_OUTPUT_MARKDOWN,
    )
    args = parser.parse_args()
    report = build_report(args.rounds_root.expanduser().resolve())
    args.json_output.parent.mkdir(parents=True, exist_ok=True)
    args.markdown_output.parent.mkdir(parents=True, exist_ok=True)
    args.json_output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    args.markdown_output.write_text(_markdown(report), encoding="utf-8")
    print(json.dumps({
        "full_flow_working": report["full_flow_working"],
        "qualified_round_ids": report["qualified_round_ids"],
        "json": str(args.json_output),
        "markdown": str(args.markdown_output),
    }, ensure_ascii=False, sort_keys=True))
    return 0 if report["full_flow_working"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
