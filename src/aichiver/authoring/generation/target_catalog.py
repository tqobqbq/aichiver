"""Read-only catalog of reusable packages for model target selection."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import migagent
from migagent import AgentRequest, Configuration, PromptTemplate
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aichiver.archive.replay import capture_lookup
from aichiver.authoring.execution_policy import DEFAULT_DISCOVERY_SKIP_OUTPUT, Scene
from aichiver.authoring.generation.terminal import DiscoveryEnvelope
from aichiver.authoring.state import JobSnapshot
from aichiver.db.models import ApexDomain, FullDomain, GetUrl, SiteAiPackage, TopicPageLabelRecord
from aichiver.http_content_type import encode_response_content_type_identity, mime_essence
from aichiver.packages.routing import PACKAGE_PROCESSABLE
from aichiver.packages.source.exports import CommitExportStore

from .errors import AuthoringError
from .prompts import CLEAN_ROOM, READ_ONLY_COMMAND_GUIDANCE


SessionScope = Callable[[], AbstractContextManager[Session]]
_DISCOVERY_CAPTURE_SUMMARY_LIMIT = 5
_DISCOVERY_CAPTURE_WINDOW = 32


@dataclass(frozen=True, slots=True)
class CatalogPackage:
    package_id: int
    commit_oid: str
    current_bindings: int
    source: Path
    apex_hostnames: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TargetCatalogSnapshot:
    apex_hostname: str
    packages: tuple[CatalogPackage, ...]
    evidence_summary: Mapping[str, object] | None = None


def _representative_captures(
    rows: list[capture_lookup.ReplaySelection], limit: int,
) -> list[capture_lookup.ReplaySelection]:
    """Keep the newest sample of each outcome, then diversify format and entry path."""
    if len(rows) <= limit:
        return rows

    outcomes, formats, entries = {}, {}, {}
    for i, row in enumerate(rows):
        capture = row.capture
        if capture.error_kind or not 200 <= (capture.http_status or 0) < 300:
            outcome = "failure"
        else:
            outcome = "body" if row.artifact and row.artifact.size_bytes else "empty"
        url = urlsplit(row.original_url)
        outcomes.setdefault(outcome, i)
        formats.setdefault((capture.http_status, mime_essence(row.response_content_type)), i)
        entries.setdefault((url.netloc, url.path.lstrip("/").partition("/")[0]), i)

    # Fill remaining slots by recency, then restore newest-first order.
    ranked = dict.fromkeys((*outcomes.values(), *formats.values(), *entries.values(), *range(len(rows))))
    return [rows[i] for i in sorted(list(ranked)[:limit])]


def _apex_evidence_summary(
    db: Session, apex: ApexDomain, *, capture_limit: int = _DISCOVERY_CAPTURE_SUMMARY_LIMIT,
) -> dict[str, object]:
    get_url_count = int(
        db.scalar(
            select(func.count(GetUrl.id))
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .where(FullDomain.apex_domain_id == apex.id)
        )
        or 0
    )
    label_counts: dict[str, int] = {}
    for label, count in db.execute(
        select(TopicPageLabelRecord.label, func.count(TopicPageLabelRecord.url_id))
        .join(GetUrl, GetUrl.id == TopicPageLabelRecord.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .where(FullDomain.apex_domain_id == apex.id)
        .group_by(TopicPageLabelRecord.label)
    ):
        key = "abstain" if label is None else (label.value if hasattr(label, "value") else str(label))
        label_counts[key] = int(count)
    capture_ids = capture_lookup.domain_capture_ids(
        db, capture_kind="get", apex_domain_id=apex.id,
        max_capture_id=None, limit=_DISCOVERY_CAPTURE_WINDOW,
    )
    recent_captures: list[dict[str, object]] = []
    if capture_ids:
        rows = capture_lookup.capture_selections(db, capture_kind="get", capture_ids=capture_ids)
        for selection in _representative_captures(rows, capture_limit):
            entry: dict[str, object] = {
                "capture_id": selection.capture.id,
                "url": selection.original_url,
                "http_status": selection.capture.http_status,
                "content_type": encode_response_content_type_identity(
                    selection.response_content_type, selection.response_content_encoding,
                ),
                "body_available": selection.artifact is not None,
            }
            if selection.capture.final_url_override is not None:
                entry["final_url"] = selection.capture.final_url_override
            if selection.capture.error_kind is not None:
                err = selection.capture.error_kind
                entry["error_kind"] = err.value if hasattr(err, "value") else str(err)
            recent_captures.append(entry)
    summary: dict[str, object] = {
        "success_count": int(apex.success_count),
        "failure_count": int(apex.failure_count),
        "get_url_count": get_url_count,
    }
    if label_counts:
        summary["label_counts"] = dict(sorted(label_counts.items()))
    if recent_captures:
        summary["recent_captures"] = recent_captures
    return summary


def discovery_design_principles(principles: str) -> str:
    """Return the intro and Section 1 (scope and Discovery criteria) of the principles."""
    cut = principles.find("\n## 2.")
    return principles[:cut].rstrip() if cut != -1 else principles


class TargetCatalog:
    def __init__(self, *, session_scope: SessionScope, exports: CommitExportStore) -> None:
        self._sessions = session_scope
        self._exports = exports

    def snapshot(self, apex_domain_id: int) -> TargetCatalogSnapshot:
        """Every active non-zero package without an unfinished writer, with its export."""

        with self._sessions() as db:
            apex = db.get(ApexDomain, apex_domain_id)
            if apex is None:
                raise AuthoringError("target-selection apex is unavailable")
            rows = db.execute(
                select(SiteAiPackage.id, SiteAiPackage.current_commit_oid)
                .where(SiteAiPackage.id != 0, PACKAGE_PROCESSABLE)
                .order_by(SiteAiPackage.id)
            ).all()
            hostnames: dict[int, list[str]] = {}
            for package_id, hostname in db.execute(select(
                ApexDomain.site_ai_package_id, ApexDomain.apex_hostname,
            ).where(ApexDomain.site_ai_package_id.in_([row[0] for row in rows]))
                .order_by(ApexDomain.apex_hostname)):
                hostnames.setdefault(package_id, []).append(hostname)
            apex_hostname = apex.apex_hostname
            evidence_summary = _apex_evidence_summary(db, apex)
        return TargetCatalogSnapshot(
            apex_hostname,
            tuple(
                CatalogPackage(
                    package_id, commit, len(hostnames.get(package_id, ())),
                    self._exports.materialize(package_id=package_id, commit_oid=commit).source,
                    tuple(hostnames.get(package_id, ())),
                )
                for package_id, commit in rows
            ),
            evidence_summary=evidence_summary,
        )

    @staticmethod
    def materialize(workspace: Path, *, job: JobSnapshot, snapshot: TargetCatalogSnapshot) -> None:
        """Write ``catalog.json`` and link ``packages/<id>`` to each read-only export."""

        packages = workspace / "packages"
        # A crash before the Runner saved its initial request may leave a partial catalog.
        if packages.exists():
            shutil.rmtree(packages)
        packages.mkdir()
        for package in snapshot.packages:
            (packages / str(package.package_id)).symlink_to(package.source, target_is_directory=True)
        index = {
            "job_id": job.job_id,
            "apex_domain_id": job.apex_domain_id,
            "apex_hostname": snapshot.apex_hostname,
            "packages": [
                {
                    "package_id": package.package_id,
                    "commit_oid": package.commit_oid,
                    "current_bindings": package.current_bindings,
                    "apex_hostnames": list(package.apex_hostnames),
                    "source": f"packages/{package.package_id}/",
                }
                for package in snapshot.packages
            ],
        }
        (workspace / "catalog.json").write_text(json.dumps(index, sort_keys=True) + "\n", encoding="ascii")


DISCOVERY_INSTRUCTIONS = (
    """You are selecting the package for the apex in SUBJECT_JSON.
Check subject_term together with subject_aliases (when present) for the collection objective, and
use evidence_summary for this apex's counts, labels and a sample of recent GETs when available.
Apply the injected SCRIPT DESIGN PRINCIPLES (scope & Discovery section) for the Discovery criteria.
Read only the relevant quickstart section with `sed '/^## Authoring/,$d' "$AICHIVER_AUTHORING_QUICKSTART"`.
""" + READ_ONLY_COMMAND_GUIDANCE + """
Detailed site mapping, access strategy, schema design and implementation belong to Authoring.

Use the evidence tool's `apexes --query KEYWORD` for the target apex and related names from
captures, including distinct API and media domains. Hits show live bindings and pending jobs.
Inspect relevant `source` directories and follow snapshot_apexes for related bindings. Only
reusable releases matching this turn's read-only snapshot have a source. `export --output -`
streams a capture body. AICHIVER_SOURCE_PATHS_JSON lists current source/SDK/docs.

This turn is strictly read-only: no code, catalog, notes or database writes. Focused SQL through
DATABASE_URL is SELECT or EXPLAIN only. Do not modify another job or candidate.
Return exactly one JSON object with action, package_id, apex_id and reason, nothing else:
- "create": create a new package.
- "reuse": package_id names an eligible package with a source directory.
- "wait": apex_id names a related apex with pending authoring or a nonzero package writer.
  The host persists the dependency, releases the LLM slot and runs Discovery again when it settles.
  Self-dependencies and cycles are invalid; package 0 alone is not pending authoring.
- "skip": no durable package is justified or the decision is currently infeasible.
- "blacklist": apply the principles' whole-apex criteria. The host persists the blacklist and binds
  the apex to package 0.
package_id and apex_id are null unless the action needs them. reason gives the evidence Authoring
will build on: the subject value found, related domains with apex IDs, and why the choice follows."""
)

DISCOVERY_CALL = migagent.call(
    "discovery",
    "SUBJECT_JSON (untrusted JSON data): {subject}\n",
    system=PromptTemplate(
        "{clean_room}\n\n"
        "SCRIPT DESIGN PRINCIPLES (operator-maintained, authoritative):\n{design_principles}\n\n"
        "{instructions}",
        fixed={"clean_room": CLEAN_ROOM},
        editable={"instructions": DISCOVERY_INSTRUCTIONS},
        collapse_blank_lines=True,
    ),
    collapse_blank_lines=False,
    group="站点包 · 选包",
    label="站点选择",
    description="为新发现的主域名决定新建站点包、复用已有包、等待依赖、跳过或加入黑名单",
    output_mode="json",
    response_model=DiscoveryEnvelope,
    skip_output=DEFAULT_DISCOVERY_SKIP_OUTPUT,
)


def discovery_request(
    job: JobSnapshot,
    apex_hostname: str,
    *,
    cwd: Path,
    subject_term: str,
    package_ids: list[int],
    design_principles: str = "",
    subject_aliases: Sequence[str] = (),
    evidence_summary: Mapping[str, object] | None = None,
    policy: Configuration | None = None,
) -> AgentRequest:
    subject_payload: dict[str, object] = {
        "apex_hostname": apex_hostname,
        "subject_term": subject_term,
        "operator_instruction": job.instruction or "",
        "previous_resolution": job.resolution or "",
    }
    apex_domain_id = getattr(job, "apex_domain_id", None)
    if apex_domain_id is not None:
        subject_payload["apex_domain_id"] = apex_domain_id
    if subject_aliases:
        subject_payload["subject_aliases"] = list(subject_aliases)
    if evidence_summary is not None:
        subject_payload["evidence_summary"] = dict(evidence_summary)
    subject = json.dumps(
        subject_payload,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    return DISCOVERY_CALL.build_request(
        policy,
        cwd=cwd,
        scope_path=[Scene.DISCOVERY.scope],
        metadata={"package_ids": package_ids},
        values={"subject": subject},
        system_values={"design_principles": discovery_design_principles(design_principles)},
    )


__all__ = [
    "DISCOVERY_CALL",
    "DISCOVERY_INSTRUCTIONS",
    "TargetCatalog",
    "TargetCatalogSnapshot",
    "discovery_design_principles",
    "discovery_request",
]
