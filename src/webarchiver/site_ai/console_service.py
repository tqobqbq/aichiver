"""Small read/command facade used by the Site-AI operator API."""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping
from dataclasses import dataclass
import difflib
import hashlib
import json
from typing import Protocol

from sqlalchemy import func
from sqlalchemy.orm import Session

from webarchiver.db.models import ApexDomain, LlmJob, SiteAiPackage
from webarchiver.site_ai.candidate_store import CandidateStore, CandidateStoreError
from webarchiver.site_ai.delete_workflow import PackageDeleteStore
from webarchiver.site_ai.package_layout import PackageLayout, default_package_layout
from webarchiver.site_ai.package_releases import PackageReleaseStore
from webarchiver.site_ai.package_repository import PackageRepository
from webarchiver.site_ai.package_tree import (
    PackageTree,
    PackageTreeEntry,
    PackageTreeError,
    normalize_tree_path,
)
from webarchiver.site_ai.review_workflow import ReviewResult
from webarchiver.site_ai.workflow_state import (
    ACTION_ACCEPT,
    ACTION_MODIFY,
    ACTION_REJECT,
    OP_CREATE,
    OP_REPAIR,
    OP_SELECT,
    PACKAGE_ACTIVE,
    PACKAGE_STATES,
    PACKAGE_UPDATING,
    STATE_AWAITING_REVIEW,
    STATE_GENERATING,
    STATE_VALIDATING,
    JobSnapshot,
    WorkflowConflict,
    WorkflowInvariantError,
)
from webarchiver.site_ai.workflow_store import WorkflowStore
from webarchiver.time import unix_seconds


_CANCELABLE_STATES = frozenset(
    {
        STATE_GENERATING,
        STATE_VALIDATING,
        STATE_AWAITING_REVIEW,
    }
)

DEFAULT_CONTENT_PAGE_BYTES = 64 * 1024
MAX_CONTENT_PAGE_BYTES = 256 * 1024
MAX_FILE_LIST_PAGE = 200


@dataclass(frozen=True, slots=True)
class Page:
    items: list[dict[str, object]]
    has_more: bool
    next_id: int | None

    def payload(self) -> dict[str, object]:
        return {
            "items": self.items,
            "has_more": self.has_more,
        }


class WorkflowCommands(Protocol):
    def accept(
        self,
        job_id: int,
        *,
        expected_digest: str,
        expected_review_epoch: int,
    ) -> ReviewResult: ...

    def modify(
        self,
        job_id: int,
        *,
        instruction: str,
        expected_digest: str | None,
        expected_review_epoch: int,
    ) -> ReviewResult: ...

    def reject(
        self,
        job_id: int,
        *,
        expected_digest: str,
        expected_review_epoch: int,
    ) -> ReviewResult: ...

    def cancel(self, job_id: int) -> JobSnapshot: ...


class SiteAiConsoleService:
    """Expose current coordination state without creating a second workflow."""

    def __init__(
        self,
        *,
        layout: PackageLayout | None = None,
        repository: PackageRepository | None = None,
        releases: PackageReleaseStore | None = None,
        candidates: CandidateStore | None = None,
        command_provider: Callable[[], WorkflowCommands] | None = None,
    ) -> None:
        self.layout = layout or default_package_layout()
        self.repository = repository or PackageRepository(self.layout)
        if self.repository.layout != self.layout:
            raise ValueError("console repository and layout must agree")
        self.releases = releases or PackageReleaseStore(
            self.layout,
            self.repository,
        )
        if self.releases.repository is not self.repository:
            raise ValueError("console releases and repository must agree")
        self.candidates = candidates or CandidateStore(self.layout.candidates)
        if self.candidates.root != self.layout.candidates:
            raise ValueError("console candidates and layout must agree")
        self._command_provider = command_provider

    def list_packages(
        self,
        db: Session,
        *,
        status: str | None,
        before_id: int | None,
        limit: int,
    ) -> Page:
        if status is not None and status not in PACKAGE_STATES:
            raise WorkflowInvariantError(f"unknown package state: {status!r}")
        query = db.query(SiteAiPackage)
        if status is not None:
            query = query.filter(
                SiteAiPackage.is_active.is_(status == PACKAGE_ACTIVE)
            )
        if before_id is not None:
            query = query.filter(SiteAiPackage.id < before_id)
        rows = query.order_by(SiteAiPackage.id.desc()).limit(limit + 1).all()
        page = rows[:limit]
        package_ids = [int(row.id) for row in page]
        current_counts: dict[int, int] = {}
        pending_counts: dict[int, int] = {}
        if package_ids:
            current_counts = dict(
                db.query(ApexDomain.site_ai_package_id, func.count(ApexDomain.id))
                .filter(
                    ApexDomain.is_deleted.is_(False),
                    ApexDomain.site_ai_package_id.in_(package_ids),
                )
                .group_by(ApexDomain.site_ai_package_id)
                .all()
            )
            pending_counts = dict(
                db.query(
                    ApexDomain.pending_site_ai_package_id,
                    func.count(ApexDomain.id),
                )
                .filter(
                    ApexDomain.is_deleted.is_(False),
                    ApexDomain.pending_site_ai_package_id.in_(package_ids),
                )
                .group_by(ApexDomain.pending_site_ai_package_id)
                .all()
            )
        return Page(
            items=[
                _package_payload(
                    row,
                    current_count=int(current_counts.get(row.id, 0)),
                    pending_count=int(pending_counts.get(row.id, 0)),
                )
                for row in page
            ],
            has_more=len(rows) > limit,
            next_id=int(page[-1].id) if len(rows) > limit and page else None,
        )

    def package(self, db: Session, package_id: int) -> dict[str, object]:
        row = _package(db, package_id)
        current = db.query(ApexDomain).filter(
            ApexDomain.is_deleted.is_(False),
            ApexDomain.site_ai_package_id == package_id,
        ).count()
        pending = db.query(ApexDomain).filter(
            ApexDomain.is_deleted.is_(False),
            ApexDomain.pending_site_ai_package_id == package_id,
        ).count()
        return _package_payload(row, current_count=current, pending_count=pending)

    def list_jobs(
        self,
        db: Session,
        *,
        before_id: int | None,
        limit: int,
    ) -> Page:
        query = db.query(LlmJob)
        if before_id is not None:
            query = query.filter(LlmJob.id < before_id)
        rows = query.order_by(LlmJob.id.desc()).limit(limit + 1).all()
        page = rows[:limit]
        return Page(
            items=[self._job_payload(row) for row in page],
            has_more=len(rows) > limit,
            next_id=int(page[-1].id) if len(rows) > limit and page else None,
        )

    def job(self, db: Session, job_id: int) -> dict[str, object]:
        row = db.get(LlmJob, job_id)
        if row is None:
            raise LookupError(f"Site-AI job {job_id} does not exist")
        return self._job_payload(row)

    def start_job(
        self,
        db: Session,
        *,
        apex_domain_id: int,
        operation: str,
        target_package_id: int | None,
        instruction: str | None,
    ) -> dict[str, object]:
        store = WorkflowStore(db)
        try:
            if operation == OP_SELECT:
                if target_package_id is not None:
                    raise WorkflowInvariantError(
                        "select chooses its package inside the LLM workflow"
                    )
                job = store.begin_apex_workflow(
                    apex_domain_id,
                    instruction=instruction,
                )
            elif operation == OP_REPAIR:
                if target_package_id is None:
                    raise WorkflowInvariantError("repair requires a target package")
                job = store.begin_repair(
                    apex_domain_id,
                    target_package_id,
                    instruction=instruction,
                )
                # Publish the rollback proof before the coordination commit.
                # A crash or immediate cancel after commit must never observe
                # a repair job whose previous accepted ref is unknowable.
                self.repository.retain_publication_base(
                    target_package_id,
                    str(job.job_id),
                )
            else:
                raise WorkflowInvariantError(f"unknown workflow operation: {operation!r}")
            db.commit()
        except BaseException:
            db.rollback()
            raise
        return _receipt(job.job_id, job.state)

    def review_job(
        self,
        *,
        job_id: int,
        action: str,
        expected_digest: str | None,
        expected_review_epoch: int,
        instruction: str | None,
    ) -> dict[str, object]:
        if action != ACTION_MODIFY and instruction is not None:
            raise WorkflowInvariantError(
                "instruction is only valid for the modify action"
            )
        commands = self._commands()
        if action == ACTION_MODIFY:
            if instruction is None:
                raise WorkflowInvariantError("modify requires an instruction")
            result = commands.modify(
                job_id,
                instruction=instruction,
                expected_digest=expected_digest,
                expected_review_epoch=expected_review_epoch,
            )
        elif action == ACTION_REJECT:
            if expected_digest is None:
                raise WorkflowInvariantError("reject requires the candidate digest")
            result = commands.reject(
                job_id,
                expected_digest=expected_digest,
                expected_review_epoch=expected_review_epoch,
            )
        elif action == ACTION_ACCEPT:
            if expected_digest is None:
                raise WorkflowInvariantError("accept requires the candidate digest")
            result = commands.accept(
                job_id,
                expected_digest=expected_digest,
                expected_review_epoch=expected_review_epoch,
            )
        else:
            raise WorkflowInvariantError(f"unknown review action: {action!r}")
        return _receipt(result.after.job_id, result.after.state)

    def cancel_job(self, *, job_id: int) -> dict[str, object]:
        job = self._commands().cancel(job_id)
        return _receipt(job.job_id, job.state)

    def _commands(self) -> WorkflowCommands:
        if self._command_provider is None:
            raise RuntimeError("Site-AI workflow commands are unavailable")
        commands = self._command_provider()
        if commands is None:
            raise RuntimeError("Site-AI workflow commands are unavailable")
        return commands

    def start_delete(
        self,
        db: Session,
        *,
        package_id: int,
        replacements: Mapping[int, int],
    ) -> dict[str, object]:
        """Durably fence a package; the delete reconciler performs slow phases."""

        try:
            _package(db, package_id)
            fence = PackageDeleteStore(db).fence(package_id, replacements)
            db.commit()
        except BaseException:
            db.rollback()
            raise
        return _receipt(fence.job.job_id, fence.job.state)

    def package_files(
        self,
        db: Session,
        *,
        package_id: int,
        offset: int,
        limit: int,
    ) -> dict[str, object]:
        _package(db, package_id)
        return self._file_list_payload(
            self._package_tree(package_id),
            offset=offset,
            limit=limit,
        )

    def package_file(
        self,
        db: Session,
        *,
        package_id: int,
        relative_path: str,
        offset: int,
        limit: int,
    ) -> dict[str, object]:
        _package(db, package_id)
        return self._file_payload(
            self._package_tree(package_id),
            relative_path,
            offset=offset,
            limit=limit,
        )

    def candidate_files(
        self,
        db: Session,
        *,
        job_id: int,
        expected_digest: str,
        offset: int,
        limit: int,
    ) -> dict[str, object]:
        tree = self._candidate_tree(
            db,
            job_id,
            expected_digest=expected_digest,
        )
        return self._file_list_payload(tree, offset=offset, limit=limit)

    def candidate_file(
        self,
        db: Session,
        *,
        job_id: int,
        relative_path: str,
        expected_digest: str,
        offset: int,
        limit: int,
    ) -> dict[str, object]:
        return self._file_payload(
            self._candidate_tree(
                db,
                job_id,
                expected_digest=expected_digest,
            ),
            relative_path,
            offset=offset,
            limit=limit,
        )

    def candidate_diff(
        self,
        db: Session,
        *,
        job_id: int,
        expected_digest: str,
        offset: int,
        limit: int,
    ) -> dict[str, object]:
        row = db.get(LlmJob, job_id)
        if row is None:
            raise LookupError(f"Site-AI job {job_id} does not exist")
        candidate = self._candidate_tree(
            db,
            job_id,
            expected_digest=expected_digest,
        )
        base = (
            PackageTree.from_entries(())
            if row.operation == OP_CREATE or row.target_package_id is None
            else self._package_tree(int(row.target_package_id))
        )
        raw = _tree_diff(base, candidate).encode("utf-8")
        return {
            "candidate_digest": candidate.digest,
            "base_digest": base.digest,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "total_bytes": len(raw),
            **self._content_page(
                raw,
                offset=offset,
                limit=limit,
                text=True,
            ),
        }

    def _candidate_tree(
        self,
        db: Session,
        job_id: int,
        *,
        expected_digest: str,
    ) -> PackageTree:
        row = db.get(LlmJob, job_id)
        if row is None:
            raise LookupError(f"Site-AI job {job_id} does not exist")
        if row.candidate_digest is None:
            raise WorkflowConflict("candidate is no longer current; reload the review")
        digest = str(row.candidate_digest)
        if expected_digest != digest:
            raise WorkflowConflict("candidate digest changed; reload the review")
        return self.candidates.tree(self.candidates.find(int(row.id), digest))

    def _package_tree(self, package_id: int) -> PackageTree:
        snapshot = self.releases.current(package_id)
        tree = PackageTree.capture(snapshot.source)
        tree.require_digest(snapshot.digest)
        return tree

    def _file_list_payload(
        self,
        tree: PackageTree,
        *,
        offset: int,
        limit: int,
    ) -> dict[str, object]:
        _page_bounds(
            offset,
            limit,
            total=len(tree.entries),
            maximum=MAX_FILE_LIST_PAGE,
        )
        end = min(len(tree.entries), offset + limit)
        return {
            "tree_digest": tree.digest,
            "items": [_entry_summary(entry) for entry in tree.entries[offset:end]],
            "offset": offset,
            "total": len(tree.entries),
            "has_more": end < len(tree.entries),
            "next_offset": end if end < len(tree.entries) else None,
        }

    def _file_payload(
        self,
        tree: PackageTree,
        relative_path: str,
        *,
        offset: int,
        limit: int,
    ) -> dict[str, object]:
        normalized = _relative_path(relative_path)
        entry = tree.get(normalized)
        if entry is None:
            raise LookupError(f"package file does not exist: {relative_path}")
        return {
            "tree_digest": tree.digest,
            **_entry_summary(entry),
            **self._content_page(
                entry.data,
                offset=offset,
                limit=limit,
                text=_is_text(entry.data),
            ),
        }

    def _content_page(
        self,
        value: bytes,
        *,
        offset: int,
        limit: int,
        text: bool,
    ) -> dict[str, object]:
        _page_bounds(
            offset,
            limit,
            total=len(value),
            maximum=MAX_CONTENT_PAGE_BYTES,
            minimum=4,
        )
        if text:
            end, content = _utf8_page(value, offset=offset, limit=limit)
            encoding = "utf-8"
        else:
            end = _binary_page_end(len(value), offset=offset, limit=limit)
            content = base64.b64encode(value[offset:end]).decode("ascii")
            encoding = "base64"
        return {
            "content": content,
            "encoding": encoding,
            "offset": offset,
            "content_bytes": end - offset,
            "has_more": end < len(value),
            "next_offset": end if end < len(value) else None,
        }

    def _job_payload(self, row: LlmJob) -> dict[str, object]:
        from webarchiver.site_ai.workflow_state import job_snapshot

        snapshot = job_snapshot(row)
        actions = set(snapshot.allowed_review_actions)
        if snapshot.state in _CANCELABLE_STATES:
            actions.add("cancel")
        review = self.candidates.reviewed(snapshot.job_id)
        matches_candidate = bool(
            review is not None
            and snapshot.candidate_digest is not None
            and review.digest == snapshot.candidate_digest
            and review.reviewed_epoch == snapshot.claim_epoch
        )
        if snapshot.state == STATE_AWAITING_REVIEW and not matches_candidate:
            raise CandidateStoreError(
                "reviewed proof does not match the coordinated candidate"
            )
        return {
            "job_id": snapshot.job_id,
            "apex_domain_id": snapshot.apex_domain_id,
            "target_package_id": snapshot.target_package_id,
            "operation": snapshot.operation,
            "state": snapshot.state,
            "review_instruction": snapshot.review_instruction,
            "candidate_digest": snapshot.candidate_digest,
            "claim_epoch": snapshot.claim_epoch,
            "created_at": unix_seconds(row.created_at),
            "updated_at": unix_seconds(row.updated_at),
            "allowed_actions": sorted(actions),
            "review": (
                {
                    "candidate_digest": review.digest,
                    "reviewed_epoch": review.reviewed_epoch,
                    "matches_candidate": matches_candidate,
                    "effective_limits": review.effective_limits.as_dict(),
                }
                if review is not None
                else None
            ),
        }


def _package(db: Session, package_id: int) -> SiteAiPackage:
    row = db.get(SiteAiPackage, package_id)
    if row is None:
        raise LookupError(f"Site-AI package {package_id} does not exist")
    return row


def _package_payload(
    row: SiteAiPackage,
    *,
    current_count: int,
    pending_count: int,
) -> dict[str, object]:
    if row.is_active is True:
        status = PACKAGE_ACTIVE
    elif row.is_active is False:
        status = PACKAGE_UPDATING
    else:
        raise WorkflowInvariantError("package has an invalid active flag")
    return {
        "id": int(row.id),
        "status": status,
        "created_at": unix_seconds(row.created_at),
        "updated_at": unix_seconds(row.updated_at),
        "current_binding_count": int(current_count),
        "pending_binding_count": int(pending_count),
    }


def _receipt(job_id: int, state: str) -> dict[str, object]:
    return {"job_id": int(job_id), "state": str(state)}


def _entry_summary(entry: PackageTreeEntry) -> dict[str, object]:
    return {
        "path": entry.path,
        "size": len(entry.data),
        "sha256": entry.sha256,
        "type": "text" if _is_text(entry.data) else "bytes",
        "executable": bool(entry.mode & 0o111),
    }


def _page_bounds(
    offset: int,
    limit: int,
    *,
    total: int,
    maximum: int,
    minimum: int = 1,
) -> None:
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset must be a non-negative integer")
    if offset > total:
        raise ValueError("offset exceeds the content length")
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or limit < minimum
        or limit > maximum
    ):
        raise ValueError(f"limit must be between {minimum} and {maximum}")


def _utf8_page(value: bytes, *, offset: int, limit: int) -> tuple[int, str]:
    try:
        value[:offset].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("offset splits a UTF-8 code point") from exc
    end = min(len(value), offset + limit)
    while end >= offset:
        try:
            return end, value[offset:end].decode("utf-8")
        except UnicodeDecodeError:
            end -= 1
    raise RuntimeError("valid UTF-8 content could not be paged")


def _binary_page_end(total: int, *, offset: int, limit: int) -> int:
    end = min(total, offset + limit)
    if end < total:
        end -= (end - offset) % 3
    if end == offset and offset < total:
        end = min(total, offset + 3)
    return end


def _relative_path(value: str) -> str:
    try:
        return normalize_tree_path(value)
    except PackageTreeError as exc:
        raise ValueError("package file path is invalid") from exc


def _tree_diff(before: PackageTree, after: PackageTree) -> str:
    old = {entry.path: entry for entry in before.entries}
    new = {entry.path: entry for entry in after.entries}
    chunks: list[str] = []
    for path in sorted(set(old) | set(new), key=lambda value: value.encode("utf-8")):
        left = old.get(path)
        right = new.get(path)
        if left == right:
            continue
        left_data = left.data if left is not None else b""
        right_data = right.data if right is not None else b""
        left_label = _diff_path("a", path) if left is not None else "/dev/null"
        right_label = _diff_path("b", path) if right is not None else "/dev/null"
        if _is_text(left_data) and _is_text(right_data):
            lines = tuple(
                difflib.unified_diff(
                    left_data.decode("utf-8").splitlines(keepends=True),
                    right_data.decode("utf-8").splitlines(keepends=True),
                    fromfile=left_label,
                    tofile=right_label,
                )
            )
            if not lines and (left is None or right is None):
                lines = (
                    f"--- {left_label}\n",
                    f"+++ {right_label}\n",
                )
            for line in lines:
                chunks.append(line)
                if not line.endswith("\n"):
                    chunks.append("\n\\ No newline at end of file\n")
        else:
            chunks.extend(
                (
                    f"--- {left_label} (binary; size={len(left_data)}; "
                    f"sha256={hashlib.sha256(left_data).hexdigest()})\n",
                    f"+++ {right_label} (binary; size={len(right_data)}; "
                    f"sha256={hashlib.sha256(right_data).hexdigest()})\n",
                    "@@ binary base64 @@\n",
                    f"-{base64.b64encode(left_data).decode('ascii')}\n",
                    f"+{base64.b64encode(right_data).decode('ascii')}\n",
                )
            )
        left_mode = f"{left.mode:o}" if left is not None else "absent"
        right_mode = f"{right.mode:o}" if right is not None else "absent"
        if left_mode != right_mode:
            chunks.append(
                f"mode {_quoted_path(path)}: {left_mode} -> {right_mode}\n"
            )
    return "".join(chunks)


def _diff_path(prefix: str, path: str) -> str:
    return _quoted_path(f"{prefix}/{path}")


def _quoted_path(path: str) -> str:
    if all(
        " " <= character <= "~" and character not in {'"', "\\"}
        for character in path
    ):
        return path
    return json.dumps(path, ensure_ascii=True)


def _is_text(value: bytes) -> bool:
    if b"\0" in value:
        return False
    try:
        value.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


__all__ = [
    "DEFAULT_CONTENT_PAGE_BYTES",
    "MAX_CONTENT_PAGE_BYTES",
    "MAX_FILE_LIST_PAGE",
    "Page",
    "SiteAiConsoleService",
    "WorkflowCommands",
]
