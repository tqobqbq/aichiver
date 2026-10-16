"""Pagination, source pages and diffs for the Site-AI console."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import difflib
import json
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from aichiver.authoring.state import (
    PACKAGE_ACTIVE,
    PACKAGE_UPDATING,
    STATE_AWAITING_REVIEW,
    STATE_GENERATING,
    STATE_QUEUED,
    STATE_VALIDATING,
    allowed_review_actions,
)
from aichiver.packages.console.contracts import MAX_CONTENT_PAGE_BYTES, MAX_FILE_LIST_PAGE

if TYPE_CHECKING:
    from aichiver.db.models.console import LlmJob
    from aichiver.db.models.site_ai import SiteAiPackage

_CANCELABLE_STATES = frozenset({STATE_GENERATING, STATE_QUEUED, STATE_VALIDATING, STATE_AWAITING_REVIEW})


@dataclass(frozen=True, slots=True)
class Page:
    items: list[dict[str, object]]
    has_more: bool
    next_id: int | None

    def payload(self) -> dict[str, object]:
        return {"items": self.items, "has_more": self.has_more}


def package_payload(row: SiteAiPackage, *, current_count: int, pending_count: int) -> dict[str, object]:
    return {
        "id": row.id,
        "status": PACKAGE_ACTIVE if row.is_active else PACKAGE_UPDATING,
        "current_commit_oid": row.current_commit_oid,
        "current_binding_count": current_count,
        "pending_binding_count": pending_count,
    }


def job_payload(row: LlmJob) -> dict[str, object]:
    actions = set(allowed_review_actions(row.operation, row.state, row.candidate_commit_oid))
    if row.state in _CANCELABLE_STATES:
        actions.add("cancel")
    return {
        "job_id": row.id,
        "apex_domain_id": row.apex_domain_id,
        "target_package_id": row.target_package_id,
        "operation": row.operation,
        "state": row.state,
        "review_instruction": row.review_instruction,
        "candidate_commit_oid": row.candidate_commit_oid,
        "claim_epoch": row.claim_epoch,
        "allowed_actions": sorted(actions),
    }


def receipt(job_id: int, state: str) -> dict[str, object]:
    return {"job_id": job_id, "state": str(state)}


def normalize_relative_path(value: str) -> str:
    path = PurePosixPath(value)
    if (
        not value or "\\" in value or "\x00" in value or path.is_absolute()
        or path.as_posix() != value or any(part in {".", ".."} for part in path.parts)
    ):
        raise ValueError("package file path is invalid")
    return value


def file_list_payload(
    source: Path, *, identity_key: str, commit_oid: str | None, offset: int, limit: int,
) -> dict[str, object]:
    files = _source_files(source)
    _page_bounds(offset, limit, total=len(files), maximum=MAX_FILE_LIST_PAGE)
    end = min(len(files), offset + limit)
    return {
        identity_key: commit_oid,
        "items": [_file_summary(source, path) for path in files[offset:end]],
        "offset": offset,
        "total": len(files),
        "has_more": end < len(files),
        "next_offset": end if end < len(files) else None,
    }


def file_payload(
    source: Path, relative_path: str, *, identity_key: str, commit_oid: str | None,
    offset: int, limit: int,
) -> dict[str, object]:
    path = source / normalize_relative_path(relative_path)
    if not path.is_file():
        raise LookupError(f"package file does not exist: {relative_path}")
    data = path.read_bytes()
    text = _is_text(data)
    return {
        identity_key: commit_oid,
        **_file_summary(source, relative_path),
        "type": "text" if text else "bytes",
        **_content_page(data, offset=offset, limit=limit, text=text),
    }


def candidate_diff_payload(
    base: Path | None, candidate: Path, *, candidate_commit_oid: str,
    base_commit_oid: str | None, offset: int, limit: int,
) -> dict[str, object]:
    raw = _source_diff(base, candidate).encode("utf-8")
    return {
        "candidate_commit_oid": candidate_commit_oid,
        "base_commit_oid": base_commit_oid,
        "total_bytes": len(raw),
        **_content_page(raw, offset=offset, limit=limit, text=True),
    }


def _file_summary(root: Path, relative_path: str) -> dict[str, object]:
    metadata = (root / relative_path).stat()
    return {
        "path": relative_path,
        "size": metadata.st_size,
        "executable": bool(metadata.st_mode & 0o111),
    }


def _content_page(data: bytes, *, offset: int, limit: int, text: bool) -> dict[str, object]:
    _page_bounds(offset, limit, total=len(data), maximum=MAX_CONTENT_PAGE_BYTES, minimum=4)
    end = min(len(data), offset + limit)
    if text:
        if offset < len(data) and data[offset] & 0b1100_0000 == 0b1000_0000:
            raise ValueError("offset splits a UTF-8 code point")
        while end < len(data) and data[end] & 0b1100_0000 == 0b1000_0000:
            end -= 1  # end before a continuation byte, never inside a code point
        content, encoding = data[offset:end].decode("utf-8"), "utf-8"
    else:
        if end < len(data):
            end -= (end - offset) % 3  # whole base64 quanta per page
        content, encoding = base64.b64encode(data[offset:end]).decode("ascii"), "base64"
    return {
        "content": content,
        "encoding": encoding,
        "offset": offset,
        "content_bytes": end - offset,
        "has_more": end < len(data),
        "next_offset": end if end < len(data) else None,
    }


def _page_bounds(offset: int, limit: int, *, total: int, maximum: int, minimum: int = 1) -> None:
    if offset > total:
        raise ValueError("offset exceeds the content length")
    if not minimum <= limit <= maximum:
        raise ValueError(f"limit must be between {minimum} and {maximum}")


def _source_files(root: Path) -> list[str]:
    return sorted(
        (path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()),
        key=lambda value: value.encode("utf-8"),
    )


def _is_text(data: bytes) -> bool:
    if b"\0" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _source_diff(before: Path | None, after: Path) -> str:
    old = set() if before is None else set(_source_files(before))
    new = set(_source_files(after))
    chunks: list[str] = []
    for path in sorted(old | new, key=lambda value: value.encode("utf-8")):
        left = (before / path).read_bytes() if path in old else b""
        right = (after / path).read_bytes() if path in new else b""
        left_mode = _mode(before, path) if path in old else "absent"
        right_mode = _mode(after, path) if path in new else "absent"
        if path in old and path in new and left == right and left_mode == right_mode:
            continue
        left_label = _quoted_path(f"a/{path}") if path in old else "/dev/null"
        right_label = _quoted_path(f"b/{path}") if path in new else "/dev/null"
        if _is_text(left) and _is_text(right):
            lines = list(difflib.unified_diff(
                left.decode().splitlines(keepends=True), right.decode().splitlines(keepends=True),
                fromfile=left_label, tofile=right_label,
            )) or ([f"--- {left_label}\n", f"+++ {right_label}\n"] if (path in old) != (path in new) else [])
            for line in lines:
                chunks.append(line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n")
        else:
            chunks.extend((
                f"--- {left_label} (binary; size={len(left)})\n",
                f"+++ {right_label} (binary; size={len(right)})\n",
                "@@ binary base64 @@\n",
                f"-{base64.b64encode(left).decode('ascii')}\n",
                f"+{base64.b64encode(right).decode('ascii')}\n",
            ))
        if left_mode != right_mode:
            chunks.append(f"mode {_quoted_path(path)}: {left_mode} -> {right_mode}\n")
    return "".join(chunks)


def _mode(root: Path, path: str) -> str:
    return "100755" if (root / path).stat().st_mode & 0o111 else "100644"


def _quoted_path(path: str) -> str:
    if all(" " <= character <= "~" and character not in {'"', "\\"} for character in path):
        return path
    return json.dumps(path, ensure_ascii=True)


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
