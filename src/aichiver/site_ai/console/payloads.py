"""Pagination, diff, and response encoding for the Site-AI console."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import difflib
import hashlib
import json
from typing import TYPE_CHECKING

from aichiver.site_ai.console.contracts import (
    MAX_CONTENT_PAGE_BYTES,
    MAX_FILE_LIST_PAGE,
)
from aichiver.site_ai.package.tree import (
    PackageTree,
    PackageTreeEntry,
    PackageTreeError,
    normalize_tree_path,
)
from aichiver.site_ai.source.candidates.models import (
    CandidateReview,
    CandidateStoreError,
)
from aichiver.site_ai.workflow.state import (
    PACKAGE_ACTIVE,
    PACKAGE_UPDATING,
    STATE_AWAITING_REVIEW,
    STATE_GENERATING,
    STATE_VALIDATING,
    WorkflowInvariantError,
    job_snapshot,
)
from aichiver.time import unix_seconds

if TYPE_CHECKING:
    from aichiver.db.models.console import LlmJob
    from aichiver.db.models.site_ai import SiteAiPackage


_CANCELABLE_STATES = frozenset(
    {
        STATE_GENERATING,
        STATE_VALIDATING,
        STATE_AWAITING_REVIEW,
    }
)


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


def package_payload(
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


def job_payload(
    row: LlmJob,
    *,
    review: CandidateReview | None,
) -> dict[str, object]:
    snapshot = job_snapshot(row)
    actions = set(snapshot.allowed_review_actions)
    if snapshot.state in _CANCELABLE_STATES:
        actions.add("cancel")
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
            }
            if review is not None
            else None
        ),
    }


def receipt(job_id: int, state: str) -> dict[str, object]:
    return {"job_id": int(job_id), "state": str(state)}


def normalize_relative_path(value: str) -> str:
    try:
        return normalize_tree_path(value)
    except PackageTreeError as exc:
        raise ValueError("package file path is invalid") from exc


def file_list_payload(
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


def file_payload(
    tree: PackageTree,
    relative_path: str,
    *,
    offset: int,
    limit: int,
) -> dict[str, object]:
    entry = tree.get(relative_path)
    if entry is None:
        raise LookupError(f"package file does not exist: {relative_path}")
    return {
        "tree_digest": tree.digest,
        **_entry_summary(entry),
        **_content_page(
            entry.data,
            offset=offset,
            limit=limit,
            text=_is_text(entry.data),
        ),
    }


def candidate_diff_payload(
    base: PackageTree,
    candidate: PackageTree,
    *,
    offset: int,
    limit: int,
) -> dict[str, object]:
    raw = _tree_diff(base, candidate).encode("utf-8")
    return {
        "candidate_digest": candidate.digest,
        "base_digest": base.digest,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "total_bytes": len(raw),
        **_content_page(raw, offset=offset, limit=limit, text=True),
    }


def _entry_summary(entry: PackageTreeEntry) -> dict[str, object]:
    return {
        "path": entry.path,
        "size": len(entry.data),
        "sha256": entry.sha256,
        "type": "text" if _is_text(entry.data) else "bytes",
        "executable": bool(entry.mode & 0o111),
    }


def _content_page(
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
            chunks.append(f"mode {_quoted_path(path)}: {left_mode} -> {right_mode}\n")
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
    "Page",
    "candidate_diff_payload",
    "file_list_payload",
    "file_payload",
    "job_payload",
    "normalize_relative_path",
    "package_payload",
    "receipt",
]
