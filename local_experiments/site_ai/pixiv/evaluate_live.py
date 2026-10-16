#!/usr/bin/env python3
"""Evaluate activation and bounded live extraction for one Pixiv round."""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator


_PROFILE = "aichiver-pixiv-live-evaluation-v1"
_SUBJECT_TERM = "マリア様がみてる"


@dataclass(frozen=True, slots=True)
class Finding:
    key: str
    category: str
    points: int
    maximum: int
    status: str
    summary: str
    evidence: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "category": self.category,
            "points": self.points,
            "maximum": self.maximum,
            "status": self.status,
            "summary": self.summary,
            "evidence": list(self.evidence),
        }


class Evaluation:
    def __init__(self) -> None:
        self.findings: list[Finding] = []

    def add(
        self,
        key: str,
        category: str,
        maximum: int,
        passed: bool,
        summary: str,
        *,
        partial: int = 0,
        evidence: Iterable[str] = (),
    ) -> None:
        points = maximum if passed else min(max(partial, 0), maximum)
        status = "pass" if points == maximum else "partial" if points else "fail"
        self.findings.append(
            Finding(
                key=key,
                category=category,
                points=points,
                maximum=maximum,
                status=status,
                summary=summary,
                evidence=tuple(evidence),
            )
        )

    def totals(self) -> dict[str, Any]:
        categories: dict[str, dict[str, int]] = {}
        for finding in self.findings:
            bucket = categories.setdefault(
                finding.category,
                {"points": 0, "maximum": 0},
            )
            bucket["points"] += finding.points
            bucket["maximum"] += finding.maximum
        points = sum(item.points for item in self.findings)
        maximum = sum(item.maximum for item in self.findings)
        return {
            "points": points,
            "maximum": maximum,
            "percent": round(100 * points / maximum, 1) if maximum else 0.0,
            "categories": categories,
        }


def _load(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return value


def _walk(value: Any, path: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{path}.{key}" if path else str(key)
            yield child, item
            yield from _walk(item, child)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            child = f"{path}[{index}]"
            yield child, item
            yield from _walk(item, child)


def _candidate_tables(activation: dict[str, Any]) -> dict[str, dict[str, Any]]:
    value = activation.get("candidate_tables")
    if not isinstance(value, dict):
        return {}
    return {
        str(name): entry
        for name, entry in value.items()
        if isinstance(entry, dict)
    }


def _column_names(tables: dict[str, dict[str, Any]]) -> set[str]:
    names: set[str] = set()
    for entry in tables.values():
        columns = entry.get("columns")
        if not isinstance(columns, list):
            continue
        for column in columns:
            if isinstance(column, dict) and isinstance(column.get("name"), str):
                names.add(column["name"].lower())
    return names


def _sample_nodes(
    tables: dict[str, dict[str, Any]],
) -> list[tuple[str, Any]]:
    nodes: list[tuple[str, Any]] = []
    for table, entry in tables.items():
        samples = entry.get("sample_rows")
        if not isinstance(samples, list):
            continue
        for index, sample in enumerate(samples):
            if isinstance(sample, dict):
                prefix = f"{table}[{index}]"
                nodes.extend(_walk(sample, prefix))
    return nodes


def _path_matches(nodes: list[tuple[str, Any]], pattern: str) -> list[tuple[str, Any]]:
    expression = re.compile(pattern, re.I)
    return [(path, value) for path, value in nodes if expression.search(path)]


def _value_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        prefix = value.get("prefix")
        if isinstance(prefix, str):
            return prefix
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    if value is None:
        return ""
    return str(value)


def _nonempty_matches(
    nodes: list[tuple[str, Any]],
    pattern: str,
) -> list[tuple[str, Any]]:
    return [
        (path, value)
        for path, value in _path_matches(nodes, pattern)
        if _value_text(value).strip()
    ]


def _long_content_matches(
    nodes: list[tuple[str, Any]],
    pattern: str,
    *,
    minimum: int,
) -> list[tuple[str, Any]]:
    matches: list[tuple[str, Any]] = []
    for path, value in _path_matches(nodes, pattern):
        if isinstance(value, dict) and isinstance(value.get("chars"), int):
            length = int(value["chars"])
        else:
            length = len(_value_text(value))
        if length >= minimum:
            matches.append((path, value))
    return matches


def _row_counts(tables: dict[str, dict[str, Any]]) -> dict[str, int]:
    return {
        name: int(entry.get("row_count", 0))
        for name, entry in tables.items()
        if isinstance(entry.get("row_count"), int)
    }


def _command_map(activation: dict[str, Any]) -> dict[str, dict[str, Any]]:
    commands = activation.get("live_commands")
    if not isinstance(commands, list):
        return {}
    return {
        str(command.get("name")): command
        for command in commands
        if isinstance(command, dict) and isinstance(command.get("name"), str)
    }


def _binding_matches(
    activation: dict[str, Any],
    round_report: dict[str, Any],
) -> bool:
    candidate = round_report.get("candidate")
    binding = activation.get("binding_after_probe") or activation.get(
        "binding_after_activation"
    )
    if not isinstance(candidate, dict) or not isinstance(binding, dict):
        return False
    return (
        binding.get("package_active") is True
        and binding.get("pending_package_id") is None
        and binding.get("current_commit_oid") == candidate.get("commit_oid")
    )


def evaluate(round_root: Path) -> dict[str, Any]:
    round_root = round_root.expanduser().resolve()
    activation_path = round_root / "activation-report.json"
    if not activation_path.is_file():
        return {
            "profile": _PROFILE,
            "round_id": round_root.name,
            "status": "ineligible",
            "reason": "activation-report.json is unavailable",
            "score": None,
            "findings": [],
        }
    activation = _load(activation_path)
    round_report = _load(round_root / "round-report.json")
    static = _load(round_root / "evaluation.json")
    tables = _candidate_tables(activation)
    columns = _column_names(tables)
    nodes = _sample_nodes(tables)
    row_counts = _row_counts(tables)
    commands = _command_map(activation)
    evaluation = Evaluation()

    final_job = activation.get("final_job")
    activated = isinstance(final_job, dict) and final_job.get("state") == "succeeded"
    evaluation.add(
        "production_activation",
        "activation",
        10,
        activated,
        "Production publication and activation reached the succeeded state.",
        evidence=(str(final_job.get("state") if isinstance(final_job, dict) else None),),
    )
    binding_ok = _binding_matches(activation, round_report)
    evaluation.add(
        "exact_revision_binding",
        "activation",
        8,
        binding_ok,
        "The apex is bound to the exact accepted immutable commit and has no pending package.",
    )
    evaluation.add(
        "knowledge_not_auto_promoted",
        "activation",
        2,
        activation.get("knowledge_promoted") is False,
        "Candidate acceptance did not automatically promote GLOBAL_NOTES.",
    )

    capture_commands = [
        command
        for name, command in commands.items()
        if name.startswith("activated-capture-")
    ]
    captures_ok = len(capture_commands) == 3 and all(
        command.get("returncode") == 0 and command.get("timed_out") is False
        for command in capture_commands
    )
    evaluation.add(
        "activated_seed_recapture",
        "live-execution",
        6,
        captures_ok,
        "All three supplied entry observations were recaptured through the active package.",
        partial=2 if capture_commands else 0,
        evidence=tuple(
            f"{command.get('name')}:rc={command.get('returncode')},timeout={command.get('timed_out')}"
            for command in capture_commands
        ),
    )
    frontier = commands.get("activated-frontier")
    frontier_ok = isinstance(frontier, dict) and frontier.get("returncode") == 0 and frontier.get("timed_out") is False
    evaluation.add(
        "bounded_frontier",
        "live-execution",
        4,
        frontier_ok,
        "The bounded frontier/periodic loop completed without process failure.",
        evidence=(() if frontier is None else (f"rc={frontier.get('returncode')}",)),
    )

    populated_tables = {name: count for name, count in row_counts.items() if count > 0}
    evaluation.add(
        "queryable_candidate_tables",
        "live-storage",
        6,
        bool(tables),
        "Candidate-defined queryable tables are present after activation.",
        evidence=tuple(sorted(tables)),
    )
    evaluation.add(
        "populated_structured_rows",
        "live-storage",
        8,
        bool(populated_tables),
        "Live execution populated durable structured rows.",
        evidence=tuple(f"{name}={count}" for name, count in sorted(row_counts.items())),
    )
    identity_columns = sorted(
        name
        for name in columns
        if re.search(r"(?:^|_)(?:work|novel|illust|artwork|user|creator|series|media|page|source)_?id$", name)
        or name in {"source_id", "source_key", "work_id"}
    )
    identity_values = _nonempty_matches(
        nodes,
        r"(?:work|novel|illust|artwork|user|creator|series|media|page|source)(?:_|\.)?(?:id|key)$",
    )
    evaluation.add(
        "live_stable_identities",
        "live-storage",
        6,
        bool(identity_columns) and bool(identity_values),
        "Stored live rows carry stable source identities.",
        partial=3 if identity_columns else 0,
        evidence=tuple(identity_columns[:12]),
    )
    observation_columns = sorted(
        name
        for name in columns
        if re.search(r"(?:observed|crawled|captured|fetched|retrieved|seen)_at$", name)
    )
    observation_values = _nonempty_matches(
        nodes,
        r"(?:observed|crawled|captured|fetched|retrieved|seen)_at$",
    )
    evaluation.add(
        "live_observation_time",
        "live-storage",
        6,
        bool(observation_columns) and bool(observation_values),
        "Stored observations contain an actual crawl/observation timestamp.",
        partial=3 if observation_columns else 0,
        evidence=tuple(observation_columns),
    )
    source_time_columns = sorted(
        name
        for name in columns
        if re.search(r"(?:published|posted|uploaded|created|updated|modified)_at$", name)
        and name not in observation_columns
    )
    evaluation.add(
        "source_times_separate",
        "live-storage",
        4,
        bool(source_time_columns),
        "Source publication/update times are represented separately from observation time.",
        evidence=tuple(source_time_columns),
    )

    subject_matches = [
        (path, value)
        for path, value in nodes
        if _SUBJECT_TERM in _value_text(value)
    ]
    type_matches = [
        (path, value)
        for path, value in nodes
        if re.search(r"(?:novel|manga|illust|illustration|artwork)", _value_text(value), re.I)
    ]
    evaluation.add(
        "subject_and_work_kinds",
        "content",
        6,
        bool(subject_matches) and bool(type_matches),
        "Live rows preserve the target subject and distinguish work kinds.",
        partial=3 if subject_matches or type_matches else 0,
        evidence=tuple(path for path, _ in (subject_matches + type_matches)[:10]),
    )
    novel_content = _long_content_matches(
        nodes,
        r"(?:novel|body|text|content)(?:$|\.)",
        minimum=300,
    )
    evaluation.add(
        "live_novel_primary_content",
        "content",
        9,
        bool(novel_content),
        "At least one live novel row contains substantial primary text, not only metadata.",
        evidence=tuple(path for path, _ in novel_content[:5]),
    )
    media_urls = [
        (path, value)
        for path, value in _nonempty_matches(
            nodes,
            r"(?:original|media|image|illust|page).*(?:url|src)$|(?:url|src)$",
        )
        if re.search(r"(?:pximg\.net|\.(?:jpe?g|png|gif|webp)(?:\?|$))", _value_text(value), re.I)
    ]
    page_fields = sorted(
        name for name in columns if re.search(r"(?:page_index|page_number|page_count)", name)
    )
    evaluation.add(
        "live_media_pages",
        "content",
        9,
        bool(media_urls) and bool(page_fields),
        "Illustration/manga rows preserve source-best media URLs and page structure.",
        partial=4 if media_urls or page_fields else 0,
        evidence=tuple([*(path for path, _ in media_urls[:5]), *page_fields]),
    )
    descriptive = sorted(
        name
        for name in columns
        if re.search(r"(?:title|caption|description|tag|author|creator|user|series)", name)
    )
    evaluation.add(
        "live_descriptive_metadata",
        "content",
        6,
        len(descriptive) >= 3,
        "Live schema retains useful titles, descriptions/tags, creators, or series metadata.",
        partial=3 if descriptive else 0,
        evidence=tuple(descriptive[:16]),
    )

    after_counts = activation.get("platform_counts_after")
    periodic_count = (
        after_counts.get("periodic_plans")
        if isinstance(after_counts, dict)
        else None
    )
    evaluation.add(
        "active_periodic_discovery",
        "discovery",
        5,
        isinstance(periodic_count, int) and periodic_count > 0,
        "The active package schedules periodic discovery for a changing tag corpus.",
        evidence=(f"periodic_plans={periodic_count}",),
    )
    static_qualified = static.get("status") == "qualified"
    evaluation.add(
        "static_and_live_coherence",
        "quality",
        5,
        static_qualified and activation.get("formal_inputs_changed_during_round") is False,
        "The live probe uses the same stable candidate that passed static evaluation.",
    )
    no_table_errors = all("read_error" not in entry for entry in tables.values())
    evaluation.add(
        "bounded_readback_integrity",
        "quality",
        5,
        no_table_errors,
        "Every selected candidate table could be counted and sampled through ordinary SQL.",
        evidence=tuple(name for name, entry in tables.items() if "read_error" in entry),
    )

    totals = evaluation.totals()
    critical = {
        "production_activation",
        "exact_revision_binding",
        "populated_structured_rows",
        "live_stable_identities",
        "live_observation_time",
        "live_novel_primary_content",
        "live_media_pages",
    }
    critical_failures = [
        finding.key
        for finding in evaluation.findings
        if finding.key in critical and finding.status == "fail"
    ]
    qualified = totals["percent"] >= 80 and not critical_failures
    return {
        "profile": _PROFILE,
        "round_id": round_report.get("round_id"),
        "status": "qualified" if qualified else "needs_iteration",
        "score": totals,
        "critical_failures": critical_failures,
        "candidate_row_counts": row_counts,
        "findings": [finding.as_dict() for finding in evaluation.findings],
        "limitations": [
            "The probe is deliberately bounded; a small sample cannot prove full-corpus completeness.",
            "Media URLs are validated structurally, not by downloading every original asset.",
            "Host inspection still reviews whether table normalization and update semantics are elegant.",
        ],
    }


def _markdown(result: dict[str, Any]) -> str:
    score = result.get("score")
    lines = [
        f"# Live evaluation — {result.get('round_id')}",
        "",
        f"Status: **{result.get('status')}**",
        "",
    ]
    if isinstance(score, dict):
        lines.extend(
            [
                f"Score: **{score.get('points')}/{score.get('maximum')} ({score.get('percent')}%)**",
                "",
            ]
        )
    failures = result.get("critical_failures")
    if failures:
        lines.extend(["Critical failures: " + ", ".join(failures), ""])
    findings = result.get("findings")
    if isinstance(findings, list):
        lines.extend(["## Findings", ""])
        for item in findings:
            if not isinstance(item, dict):
                continue
            evidence = item.get("evidence") or []
            suffix = f" Evidence: {', '.join(map(str, evidence))}." if evidence else ""
            lines.append(
                f"- **{item.get('status')}** `{item.get('key')}` "
                f"({item.get('points')}/{item.get('maximum')}): "
                f"{item.get('summary')}{suffix}"
            )
        lines.append("")
    limitations = result.get("limitations")
    if isinstance(limitations, list):
        lines.extend(["## Limitations", ""])
        lines.extend(f"- {item}" for item in limitations)
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--round-id", required=True)
    parser.add_argument(
        "--rounds-root",
        type=Path,
        default=Path(__file__).resolve().with_name("rounds"),
    )
    args = parser.parse_args()
    root = args.rounds_root.expanduser().resolve() / args.round_id
    result = evaluate(root)
    (root / "live-evaluation.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (root / "live-evaluation.md").write_text(_markdown(result), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["status"] in {"qualified", "ineligible"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
