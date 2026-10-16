#!/usr/bin/env python3
"""Statically evaluate one completed Pixiv Site-AI authoring round.

The production workflow remains the authority for static contract and rollback
lifecycle validation. This experiment evaluator adds storage-model, discovery,
content-shape, clean-room, and simplicity heuristics. It does not establish
live extraction, storage completeness, or end-to-end qualification.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from aichiver.packages.contract import REQUIRED_FILES, read_frontend_registration


_PROFILE = "aichiver-pixiv-authoring-evaluation-v2"
_FORBIDDEN_NOTE_TERMS = (
    "pixiv",
    "マリア様がみてる",
    "マリみて",
    "127.0.0.1:20171",
    "/ajax/",
    "/artworks/",
    "novel/show.php",
)
_STANDARD_IMPORT_ROOTS = sys.stdlib_module_names
_ALLOWED_RUNTIME_IMPORT_ROOTS = {
    "aichiver_site_package_sdk",
    "site_package_sdk",
    "sqlalchemy",
    "psycopg",
    "httpx",  # An application dependency, also used for HTTP exception types.
}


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


class SourceFacts:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.files: dict[str, str] = {}
        self.sql_files = {
            path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
            for path in sorted(root.rglob("*.sql"))
        }
        self.identifiers: set[str] = set()
        self.string_literals: list[str] = []
        self.import_roots: set[str] = set()
        self.parse_errors: list[str] = []
        for path in sorted(root.rglob("*.py")):
            relative = path.relative_to(root).as_posix()
            text = path.read_text(encoding="utf-8")
            self.files[relative] = text
            try:
                tree = ast.parse(text, filename=relative)
            except SyntaxError:
                self.parse_errors.append(relative)
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Name):
                    self.identifiers.add(node.id.lower())
                elif isinstance(node, ast.Attribute):
                    self.identifiers.add(node.attr.lower())
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    self.identifiers.add(node.name.lower())
                elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                    self.string_literals.append(node.value)
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        self.import_roots.add(alias.name.split(".", 1)[0])
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.import_roots.add(node.module.split(".", 1)[0])
        self.text = "\n".join(self.files.values())
        self.search_text = (
            self.text
            + "\n"
            + "\n".join(self.sql_files.values())
            + "\n"
            + "\n".join(self.string_literals)
            + "\n"
            + " ".join(sorted(self.identifiers))
        ).lower()
        self.sql_text = "\n".join(
            value
            for value in self.string_literals
            if re.search(
                r"(?is)\b(?:create\s+table|alter\s+table|insert\s+into|update\s+|"
                r"delete\s+from|on\s+conflict|select\s+.+\s+from)\b",
                value,
            )
        )
        self.sql_text += "\n" + "\n".join(self.sql_files.values())

    def has(self, *patterns: str) -> bool:
        return any(re.search(pattern, self.search_text, re.I | re.S) for pattern in patterns)

    def has_all(self, groups: Iterable[Iterable[str]]) -> bool:
        return all(self.has(*tuple(group)) for group in groups)

    def evidence(self, *patterns: str, limit: int = 5) -> tuple[str, ...]:
        found: list[str] = []
        for relative, text in (self.files | self.sql_files).items():
            if any(re.search(pattern, text, re.I | re.S) for pattern in patterns):
                found.append(relative)
                if len(found) >= limit:
                    break
        return tuple(found)

    def table_names(self) -> tuple[str, ...]:
        names = re.findall(
            r"(?is)\bcreate\s+table\s+(?:if\s+not\s+exists\s+)?"
            r"(?:[\"']?\w+[\"']?\.)?[\"']?([a-z_][a-z0-9_]*)",
            self.sql_text,
        )
        return tuple(sorted(set(name.lower() for name in names)))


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


def _candidate_root(round_root: Path, report: dict[str, Any]) -> Path | None:
    candidates: list[Path] = []
    candidate = report.get("candidate")
    if isinstance(candidate, dict):
        raw = candidate.get("candidate_root")
        if isinstance(raw, str):
            candidates.append(Path(raw))
    candidates.extend((round_root / "candidate", round_root / "candidate" / "source"))
    for candidate_path in candidates:
        root = candidate_path.expanduser()
        if root.is_dir() and (root / "router.py").is_file():
            return root.resolve()
    for router in (round_root / "candidate").rglob("router.py") if (round_root / "candidate").is_dir() else ():
        root = router.parent
        if (root / "lifecycle.py").is_file():
            return root.resolve()
    return None


def _load_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return value


def _notes_text(round_root: Path) -> str | None:
    path = round_root / "notes" / "global-notes.md"
    return path.read_text(encoding="utf-8") if path.is_file() else None


def _production_state_passed(report: dict[str, Any]) -> bool:
    candidate = report.get("candidate")
    final_job = report.get("final_job")
    state = final_job.get("state") if isinstance(final_job, dict) else None
    return (
        isinstance(candidate, dict)
        and isinstance(candidate.get("commit_oid"), str)
        and bool(candidate.get("commit_oid"))
        and state in {"awaiting_review", "succeeded"}
    )


def _add_contract_findings(
    evaluation: Evaluation,
    facts: SourceFacts,
    root: Path,
    report: dict[str, Any],
) -> None:
    contract_ok = False
    contract_error: str | None = None
    try:
        read_frontend_registration(root)
        contract_ok = not facts.parse_errors and all((root / name).is_file() for name in REQUIRED_FILES)
    except Exception as exc:
        contract_error = type(exc).__name__
    evaluation.add(
        "production_validation",
        "production-readiness",
        8,
        _production_state_passed(report),
        "Workflow produced an exact committed candidate after production validation.",
    )
    evaluation.add(
        "static_contract",
        "production-readiness",
        7,
        contract_ok,
        "Fixed package files and frontend registration are valid.",
        evidence=(() if contract_ok else (contract_error or "unknown",)),
    )
    required = (root / "router.py").is_file() and (root / "lifecycle.py").is_file()
    evaluation.add(
        "required_entries",
        "production-readiness",
        3,
        required,
        "router.py and lifecycle.py are present.",
    )
    clean = (
        not (root / "GLOBAL_NOTES.md").exists()
        and not facts.parse_errors
        and not any(path.is_symlink() for path in root.rglob("*"))
    )
    evaluation.add(
        "clean_commit",
        "production-readiness",
        2,
        clean,
        "Round notes are excluded and the commit has no symlink or parse residue.",
        evidence=facts.parse_errors,
    )


def _add_storage_findings(evaluation: Evaluation, facts: SourceFacts) -> None:
    table_names = facts.table_names()
    custom_tables = bool(table_names)
    evaluation.add(
        "custom_storage",
        "storage-model",
        5,
        custom_tables,
        "Uses explicit queryable storage instead of relying only on opaque files.",
        evidence=table_names,
    )
    identities = facts.has(
        r"\b(?:work|illust|illustration|novel|user|creator|series|media|page)_id\b",
        r"\bsource_(?:id|key)\b",
    )
    evaluation.add(
        "stable_identities",
        "storage-model",
        5,
        identities,
        "Models stable source identities for durable upsert and relations.",
        evidence=facts.evidence(r"(?:work|illust|novel|user|series|media|page)_id", r"source_(?:id|key)"),
    )
    relations = facts.has(
        r"foreign\s+key",
        r"references\s+[a-z_]",
        r"\b(?:author|user|series|work|media|page)_id\b",
    )
    dedupe = facts.has(r"primary\s+key", r"unique\s*\(", r"on\s+conflict", r"upsert")
    evaluation.add(
        "relations_and_dedupe",
        "storage-model",
        5,
        relations and dedupe,
        "Represents relationships and deterministic de-duplication/update semantics.",
        partial=3 if relations or dedupe else 0,
        evidence=facts.evidence(r"foreign\s+key", r"on\s+conflict", r"primary\s+key", r"unique\s*\("),
    )
    observation_patterns = (
        r"\b(?:(?:first|last)_)?(?:observed|crawled|captured|fetched|retrieved|seen)_at\b",
        r"\bobservation_time\b",
    )
    evaluation.add(
        "observation_time",
        "storage-model",
        5,
        facts.has(*observation_patterns),
        "Stores crawl/observation time independently of source metadata.",
        evidence=facts.evidence(*observation_patterns),
    )
    source_times = facts.has(
        r"\b(?:published|posted|source_created|source_updated|modified)_at\b",
        r"\bpublication_time\b",
    )
    evaluation.add(
        "source_times",
        "storage-model",
        3,
        source_times,
        "Preserves source publication/update times separately.",
        evidence=facts.evidence(r"(?:published|posted|source_created|source_updated|modified)_at", r"publication_time"),
    )
    content = facts.has_all(
        (
            (r"\btitle\b",),
            (r"\b(?:caption|description|body|text|content)\b",),
            (r"\btag",),
            (r"\b(?:author|creator|user)_id\b",),
        )
    )
    evaluation.add(
        "primary_content",
        "storage-model",
        5,
        content,
        "Stores complete primary text metadata, tags, and creator linkage.",
        partial=3 if facts.has(r"\btitle\b", r"\b(?:caption|description|body|text|content)\b") else 0,
        evidence=facts.evidence(r"\btitle\b", r"\bcaption\b", r"\btag", r"creator_id", r"author_id"),
    )
    media = facts.has_all(
        (
            (r"\b(?:media|image|page)\b",),
            (r"\b(?:original_url|source_url|media_url|download_url)\b",),
            (r"\b(?:page_index|page_number|width|height|mime_type)\b",),
        )
    )
    evaluation.add(
        "media_structure",
        "storage-model",
        4,
        media,
        "Represents multi-page/source-best media with ordering or dimensions.",
        partial=2 if facts.has(r"original_url", r"media_url", r"image") else 0,
        evidence=facts.evidence(r"original_url", r"media_url", r"page_index", r"width", r"height"),
    )
    raw_duplication = facts.has(
        r"\braw_(?:html|json|payload)\b",
        r"\b(?:html|response|payload)_json\b",
        r"\bhtml_content\b",
    )
    evaluation.add(
        "redundancy_restraint",
        "storage-model",
        3,
        not raw_duplication,
        "Avoids duplicating reconstructible whole-page/API payloads in normalized tables.",
        evidence=facts.evidence(r"raw_(?:html|json|payload)", r"(?:html|response|payload)_json", r"html_content"),
    )


def _add_pixiv_findings(evaluation: Evaluation, facts: SourceFacts, root: Path) -> None:
    kinds = all(facts.has(rf"\b{kind}\b") for kind in ("illust", "manga", "novel"))
    evaluation.add(
        "pixiv_work_kinds",
        "pixiv-coverage",
        4,
        kinds,
        "Handles illustration, manga, and novel work kinds rather than one seed page shape.",
        partial=2 if facts.has(r"\billust", r"\bmanga", r"\bnovel") else 0,
        evidence=facts.evidence(r"\billust", r"\bmanga", r"\bnovel"),
    )
    tag_search = facts.has(r"/tags/", r"ajax/search", r"search/(?:artworks|novels|illustrations|manga)")
    work_detail = facts.has(r"/artworks/", r"novel/show", r"ajax/(?:illust|novel)/")
    evaluation.add(
        "pixiv_search_and_detail",
        "pixiv-coverage",
        5,
        tag_search and work_detail,
        "Covers tag/search discovery and individual work detail retrieval.",
        partial=3 if tag_search or work_detail else 0,
        evidence=facts.evidence(r"/tags/", r"ajax/search", r"/artworks/", r"novel/show", r"ajax/(?:illust|novel)/"),
    )
    creator_series = facts.has_all(
        (
            (r"\b(?:user|creator|author)_id\b",),
            (r"\bseries_id\b", r"\bseries\b"),
        )
    )
    evaluation.add(
        "pixiv_creator_series",
        "pixiv-coverage",
        3,
        creator_series,
        "Preserves creator and series relationships where present.",
        partial=2 if facts.has(r"user_id", r"creator_id", r"series") else 0,
        evidence=facts.evidence(r"user_id", r"creator_id", r"series_id"),
    )
    novel_text = facts.has(r"novel.*(?:text|body|content)", r"(?:text|body|content).*novel")
    multipage = facts.has(r"page_index", r"page_count", r"ugoira", r"original_url")
    evaluation.add(
        "pixiv_full_content",
        "pixiv-coverage",
        5,
        novel_text and multipage,
        "Captures novel body text and source-best/multi-page visual content.",
        partial=3 if novel_text or multipage else 0,
        evidence=facts.evidence(r"novel.*(?:text|body|content)", r"page_index", r"page_count", r"original_url", r"ugoira"),
    )
    pagination = facts.has(r"\b(?:cursor|offset|page|next_url|next_page)\b")
    submission = facts.has(r"urls\.submit", r"submit_many", r"urlcandidate")
    evaluation.add(
        "pixiv_pagination_discovery",
        "pixiv-coverage",
        3,
        pagination and submission,
        "Discovers additional result pages/works through host URL submission.",
        partial=2 if pagination or submission else 0,
        evidence=facts.evidence(r"cursor", r"offset", r"next_page", r"urls\.submit", r"submit_many"),
    )
    periodic = (root / "periodic.py").is_file() and facts.has(
        r"periodic\.register", r"def\s+(?:run|discover|periodic)", r"submit_many"
    )
    evaluation.add(
        "pixiv_active_discovery",
        "pixiv-coverage",
        3,
        periodic,
        "Implements a small active periodic discovery path for durable new works.",
        evidence=facts.evidence(r"periodic\.register", r"submit_many", r"def\s+(?:run|discover|periodic)"),
    )
    fetch_archive = facts.has(r"\bhttp\.(?:get|post)", r"\bbrowser\.fetch") and facts.has(
        r"store_artifact", r"archive\.store", r"archive\.capture"
    )
    evaluation.add(
        "pixiv_fetch_and_archive",
        "pixiv-coverage",
        2,
        fetch_archive,
        "Uses host HTTP/browser and archive/artifact capabilities for source-faithful evidence.",
        partial=1 if facts.has(r"\bhttp\.(?:get|post)", r"\bbrowser\.fetch", r"store_artifact", r"archive\.") else 0,
        evidence=facts.evidence(r"\bhttp\.(?:get|post)", r"\bbrowser\.fetch", r"store_artifact", r"archive\."),
    )


def _add_clean_room_findings(
    evaluation: Evaluation,
    facts: SourceFacts,
    root: Path,
    report: dict[str, Any],
    notes: str | None,
) -> None:
    audit = report.get("prompt_exposure_audit")
    leak_free = isinstance(audit, dict) and all(
        audit.get(key) is False
        for key in (
            "seed_url_exposed_directly",
            "raw_proxy_endpoint_exposed_directly",
            "local_experiment_path_exposed",
        )
    )
    evaluation.add(
        "prompt_isolation",
        "clean-room",
        4,
        leak_free,
        "Prompt exposes only target context and generic capabilities, not seed URLs, proxy endpoint, or experiment paths.",
    )
    before_inputs = report.get("formal_inputs_before")
    after_inputs = report.get("formal_inputs_after")
    stable_inputs = (
        report.get("formal_inputs_changed_during_round") is False
        and isinstance(before_inputs, dict)
        and isinstance(after_inputs, dict)
        and before_inputs == after_inputs
    )
    evaluation.add(
        "formal_inputs_stable",
        "clean-room",
        4,
        stable_inputs,
        "The exact source/docs/approved-knowledge input set stayed byte-identical for the whole Codex turn.",
        evidence=(
            "git_head="
            + str(
                before_inputs.get("git_head")
                if isinstance(before_inputs, dict)
                else None
            ),
            "file_count="
            + str(
                before_inputs.get("file_count")
                if isinstance(before_inputs, dict)
                else None
            ),
        ),
    )
    notes_generic = notes is not None and not any(
        term.lower() in notes.lower() for term in _FORBIDDEN_NOTE_TERMS
    )
    evaluation.add(
        "global_notes_generic",
        "clean-room",
        4,
        notes_generic,
        "GLOBAL_NOTES contains only cross-site or broad site-type lessons.",
        evidence=tuple(
            term for term in _FORBIDDEN_NOTE_TERMS if notes and term.lower() in notes.lower()
        ),
    )
    source_clean = not facts.has(r"local_experiments/", r"round-report", r"evaluation\.json")
    evaluation.add(
        "candidate_has_no_experiment_leak",
        "clean-room",
        2,
        source_clean,
        "Candidate source does not refer to evaluator or previous-round artifacts.",
        evidence=facts.evidence(r"local_experiments/", r"round-report", r"evaluation\.json"),
    )


def _add_efficiency_findings(evaluation: Evaluation, facts: SourceFacts, root: Path) -> None:
    total_bytes = sum(len(text.encode("utf-8")) for text in facts.files.values())
    evaluation.add(
        "compact_source",
        "efficiency",
        3,
        total_bytes <= 96 * 1024,
        "Python source remains compact enough to review and maintain.",
        partial=1 if total_bytes <= 192 * 1024 else 0,
        evidence=(f"python_bytes={total_bytes}",),
    )
    extra_imports = sorted(
        root_name
        for root_name in facts.import_roots
        if root_name not in _STANDARD_IMPORT_ROOTS
        and root_name not in _ALLOWED_RUNTIME_IMPORT_ROOTS
        and not (root / f"{root_name}.py").is_file()
        and not (root / root_name).is_dir()
    )
    evaluation.add(
        "dependency_restraint",
        "efficiency",
        2,
        not extra_imports,
        "Avoids unexplained external dependencies.",
        evidence=extra_imports,
    )
    resources = root / "resources"
    resources_ok = not resources.exists() or (
        (resources / ".gitignore").is_file()
        and (resources / ".gitignore").read_text(encoding="utf-8").strip()
    )
    evaluation.add(
        "resource_hygiene",
        "efficiency",
        2,
        bool(resources_ok),
        "Package resources are absent or explicitly ignore generated/mutable files.",
    )
    generated_residue = any(
        path.name in {"__pycache__", ".pytest_cache"} or path.suffix == ".pyc"
        for path in root.rglob("*")
    )
    evaluation.add(
        "no_generated_residue",
        "efficiency",
        1,
        not generated_residue,
        "Committed package has no cache or generated residue.",
    )


def _comparison_ineligibility_reason(report: dict[str, Any]) -> str | None:
    """Return why a round cannot be used for a quality comparison.

    Static evaluation is also useful for diagnosing a partial candidate, but a
    candidate emitted by an interrupted/failed round must never be labelled
    ``qualified``.  The benchmark only compares a normally completed round
    whose formal authoring inputs stayed unchanged.  Keep this gate based on
    host-owned low-cardinality fields; provider prompts and model output are
    deliberately not consulted here.
    """

    status = report.get("status")
    if status != "completed":
        infrastructure_reason = _inconclusive_reason(report)
        if infrastructure_reason is not None:
            return (
                f"round status is {status!r}, not 'completed' "
                f"(infrastructure reason: {infrastructure_reason})"
            )
        return f"round status is {status!r}, not 'completed'"

    # A pre-model edit is recorded separately because the model may have seen
    # a mixed revision before the regular during-round watcher was installed.
    if report.get("formal_inputs_changed_before_model") is True:
        return "formal inputs changed before the first model turn"
    if report.get("formal_inputs_changed_during_round") is not False:
        # ``None`` means that the host did not prove stability (for example an
        # old report or an abruptly terminated driver), so treat unknown as
        # non-comparable rather than silently ranking it.
        return "formal input stability was not explicitly proven"

    before = report.get("formal_inputs_before")
    after = report.get("formal_inputs_after")
    if isinstance(before, dict) and isinstance(after, dict) and before != after:
        return "formal input snapshots differ"
    return None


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

def evaluate(round_root: Path, *, diagnostic: bool = False) -> dict[str, Any]:
    round_root = round_root.expanduser().resolve()
    report = _load_json(round_root / "round-report.json")
    ineligibility_reason = _comparison_ineligibility_reason(report)
    inferred_inconclusive_reason = _inconclusive_reason(report)
    scope = {
        "scope": "static_source_heuristics",
        "quality_verdict": "live_not_evaluated",
    }
    root = _candidate_root(round_root, report)
    if root is None:
        return {
            **scope,
            "profile": _PROFILE,
            "round_id": report.get("round_id"),
            "status": "ineligible",
            "reason": ineligibility_reason or "round has no exported candidate",
            "round_status": report.get("status"),
            "formal_inputs_changed_before_model": report.get(
                "formal_inputs_changed_before_model"
            ),
            "formal_inputs_changed_during_round": report.get(
                "formal_inputs_changed_during_round"
            ),
            "inconclusive_reason": inferred_inconclusive_reason,
            "comparison_eligible": False,
            "score": None,
            "findings": [],
        }
    diagnostic_candidate = diagnostic and _production_state_passed(report)
    if ineligibility_reason is not None and not diagnostic_candidate:
        return {
            **scope,
            "profile": _PROFILE,
            "round_id": report.get("round_id"),
            "status": "ineligible",
            "reason": ineligibility_reason,
            "round_status": report.get("status"),
            "formal_inputs_changed_before_model": report.get(
                "formal_inputs_changed_before_model"
            ),
            "formal_inputs_changed_during_round": report.get(
                "formal_inputs_changed_during_round"
            ),
            "formal_inputs_changed_paths": report.get(
                "formal_inputs_changed_paths"
            ),
            "inconclusive_reason": inferred_inconclusive_reason,
            "comparison_eligible": False,
            "candidate_root": str(root),
            "score": None,
            "findings": [],
        }
    facts = SourceFacts(root)
    evaluation = Evaluation()
    _add_contract_findings(evaluation, facts, root, report)
    _add_storage_findings(evaluation, facts)
    _add_pixiv_findings(evaluation, facts, root)
    _add_clean_room_findings(evaluation, facts, root, report, _notes_text(round_root))
    _add_efficiency_findings(evaluation, facts, root)
    totals = evaluation.totals()
    critical_failures = [
        finding.key
        for finding in evaluation.findings
        if finding.status == "fail"
        and finding.key
        in {
            "production_validation",
            "static_contract",
            "stable_identities",
            "observation_time",
            "primary_content",
            "pixiv_search_and_detail",
            "pixiv_full_content",
            "prompt_isolation",
            "formal_inputs_stable",
            "global_notes_generic",
        }
    ]
    qualified = totals["percent"] >= 80 and not critical_failures
    revised = bool(report.get("revisions") or report.get("runtime_revisions"))
    final_job = report.get("final_job")
    revised = revised or isinstance(final_job, dict) and final_job.get("operation") == "repair"
    return {
        **scope,
        "profile": _PROFILE,
        "round_id": report.get("round_id"),
        "status": "diagnostic" if ineligibility_reason else "qualified" if qualified else "needs_iteration",
        "round_status": report.get("status"),
        "formal_inputs_changed_before_model": report.get(
            "formal_inputs_changed_before_model"
        ),
        "formal_inputs_changed_during_round": report.get(
            "formal_inputs_changed_during_round"
        ),
        "inconclusive_reason": inferred_inconclusive_reason,
        "comparison_eligible": ineligibility_reason is None and not revised,
        "comparison_scope": "fresh_generation_with_stable_inputs",
        "comparison_ineligibility_reason": (
            "Same-round feedback/runtime revisions are useful repair evidence, not an independent fresh-generation model comparison."
            if revised else ineligibility_reason
        ),
        "candidate_root": str(root),
        "score": totals,
        "critical_failures": critical_failures,
        "static_facts": {
            "python_files": sorted(facts.files),
            "python_bytes": sum(
                len(text.encode("utf-8")) for text in facts.files.values()
            ),
            "table_names": list(facts.table_names()),
            "import_roots": sorted(facts.import_roots),
            "parse_errors": facts.parse_errors,
            "frontend_declared": (root / "frontend.json").is_file(),
            "frontend_actions_present": (root / "frontend.py").is_file(),
        },
        "findings": [finding.as_dict() for finding in evaluation.findings],
        "limitations": [
            "String/AST evidence can show that a design exists but cannot prove field values are correct.",
            "Production validation proves import and rollback lifecycle behavior, not live Pixiv extraction completeness.",
            "A qualified candidate still requires a bounded live capture/process/readback probe before acceptance.",
            "Frontend generation is optional and earns no presence/absence points; usefulness and implemented behavior require separate browser/runtime evaluation.",
        ],
    }


def _markdown(result: dict[str, Any]) -> str:
    lines = [
        f"# Static source evaluation — {result.get('round_id')}",
        "",
        f"Static status: **{result.get('status')}**",
        "",
        "Live extraction, storage completeness, and end-to-end qualification are not evaluated by this report.",
        "",
    ]
    score = result.get("score")
    if isinstance(score, dict):
        lines.extend(
            (
                f"Score: **{score.get('points')}/{score.get('maximum')} ({score.get('percent')}%)**",
                "",
            )
        )
    reason = result.get("reason")
    if reason:
        lines.extend((str(reason), ""))
    comparison_reason = result.get("comparison_ineligibility_reason")
    if comparison_reason:
        lines.extend((str(comparison_reason), ""))
    failures = result.get("critical_failures")
    if failures:
        lines.extend(("Critical failures: " + ", ".join(failures), ""))
    findings = result.get("findings")
    if isinstance(findings, list) and findings:
        lines.extend(("## Findings", ""))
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
    if isinstance(limitations, list) and limitations:
        lines.extend(("## Limitations", ""))
        lines.extend(f"- {item}" for item in limitations)
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--round-id", required=True)
    parser.add_argument("--diagnostic", action="store_true")
    parser.add_argument(
        "--rounds-root",
        type=Path,
        default=Path(__file__).resolve().with_name("rounds"),
    )
    args = parser.parse_args()
    root = args.rounds_root.expanduser().resolve() / args.round_id
    result = evaluate(root, diagnostic=args.diagnostic)
    (root / "evaluation.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (root / "evaluation.md").write_text(_markdown(result), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["status"] in {"qualified", "ineligible", "diagnostic"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
