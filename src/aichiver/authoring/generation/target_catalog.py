"""Read-only catalog of reusable packages for model target selection."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path

import migagent
from migagent import AgentRequest, Configuration, PromptTemplate
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aichiver.authoring.execution_policy import Scene
from aichiver.authoring.generation.terminal import DiscoveryEnvelope
from aichiver.db.models import ApexDomain, SiteAiPackage
from aichiver.packages.source.exports import CommitExportStore
from aichiver.authoring.state import JobSnapshot
from aichiver.packages.routing import PACKAGE_PROCESSABLE

from .errors import AuthoringError
from .prompts import CLEAN_ROOM, COMMAND_GUIDANCE


SessionScope = Callable[[], AbstractContextManager[Session]]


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
            bindings = (
                select(func.count(ApexDomain.id))
                .where(ApexDomain.site_ai_package_id == SiteAiPackage.id)
                .scalar_subquery()
            )
            rows = db.execute(
                select(SiteAiPackage.id, SiteAiPackage.current_commit_oid, bindings)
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
        return TargetCatalogSnapshot(apex_hostname, tuple(
            CatalogPackage(
                package_id, commit, count,
                self._exports.materialize(package_id=package_id, commit_oid=commit).source,
                tuple(hostnames.get(package_id, ())),
            )
            for package_id, commit, count in rows
        ))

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
Apply the injected SCRIPT DESIGN PRINCIPLES for the authoritative scope and Discovery criteria,
and read AICHIVER_AUTHORING_QUICKSTART for the procedure and evidence commands.
""" + COMMAND_GUIDANCE + """
Detailed site mapping, access strategy, schema design and implementation belong to Authoring.

catalog.json lists every currently reusable nonzero package and its bound apex hostnames;
packages/<id>/ holds each release's source. It excludes packages with unfinished writers and is
not a catalog of all known domains or pending work. The evidence tool's apexes command includes
those jobs; its use is described in the quickstart. AICHIVER_SOURCE_PATHS_JSON lists the current
source/SDK/docs for concrete reuse questions.

This turn is strictly read-only: no code, catalog, notes or database writes. Focused SQL through
DATABASE_URL is SELECT or EXPLAIN only. Do not modify another job or candidate.
Return exactly one JSON object with action, package_id, apex_id and reason, nothing else:
- "create": create a new package.
- "reuse": package_id names an eligible package in catalog.json.
- "wait": apex_id names a related apex with pending authoring or a nonzero package writer.
  The host persists the dependency, releases the LLM slot and runs Discovery again when it settles.
  Self-dependencies and cycles are invalid; package 0 alone is not pending authoring.
- "skip": no durable package is justified or the decision is currently infeasible.
- "blacklist": apply the principles' whole-apex criteria; unavailable without a configured
  subject. The host persists the blacklist and binds the apex to package 0.
package_id and apex_id are null unless the action needs them. reason gives the evidence Authoring
will build on: the subject value found, related domains with apex IDs, and why the choice follows."""
)

DISCOVERY_CALL = migagent.call(
    "discovery",
    "SUBJECT_JSON={subject}\n",
    system=PromptTemplate(
        "{instructions}\n\n{clean_room}\n\n"
        "SCRIPT DESIGN PRINCIPLES (operator-maintained, authoritative):\n{design_principles}",
        fixed={"clean_room": CLEAN_ROOM},
        editable={"instructions": DISCOVERY_INSTRUCTIONS},
        collapse_blank_lines=False,
    ),
    collapse_blank_lines=False,
    group="站点包 · 选包与审核",
    label="站点选择",
    description="为新发现的主域名决定新建站点包、复用已有包、等待依赖、跳过或加入黑名单",
    output_mode="json",
    response_model=DiscoveryEnvelope,
    skip_output={
        "action": "create",
        "package_id": None,
        "apex_id": None,
        "reason": "Discovery is skipped by policy; creating a new package.",
    },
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
    policy: Configuration | None = None,
) -> AgentRequest:
    subject_payload: dict[str, object] = {
        "apex_hostname": apex_hostname,
        "subject_term": subject_term,
        "operator_instruction": job.review_instruction or "",
        "previous_resolution": job.resolution or "",
    }
    apex_domain_id = getattr(job, "apex_domain_id", None)
    if apex_domain_id is not None:
        subject_payload["apex_domain_id"] = apex_domain_id
    if subject_aliases:
        subject_payload["subject_aliases"] = list(subject_aliases)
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
        system_values={"design_principles": design_principles},
    )


__all__ = [
    "DISCOVERY_CALL",
    "DISCOVERY_INSTRUCTIONS",
    "TargetCatalog",
    "TargetCatalogSnapshot",
    "discovery_request",
]
