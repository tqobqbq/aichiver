"""Pagination, source pages and diffs for the Site-AI console."""

from __future__ import annotations

import codecs
from dataclasses import dataclass
import difflib
from functools import lru_cache
import json
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from aichiver.authoring.state import (
    OP_SELECT,
    STATE_AWAITING_REVIEW,
    STATE_FAILED,
    STATE_GENERATING,
    STATE_QUEUED,
    STATE_WAITING_DEPENDENCY,
    STATE_DRAINING,
    STATE_VALIDATING,
    allowed_review_actions,
)
from aichiver.packages.console.contracts import MAX_CONTENT_PAGE_BYTES, MAX_FILE_LIST_PAGE
from aichiver.packages.source.repository import PackageRepository

if TYPE_CHECKING:
    from aichiver.db.models.console import LlmJob
    from aichiver.db.models.site_ai import SiteAiPackage

_CANCELABLE_STATES = frozenset({STATE_GENERATING, STATE_DRAINING, STATE_QUEUED, STATE_VALIDATING, STATE_AWAITING_REVIEW, STATE_WAITING_DEPENDENCY})


@dataclass(frozen=True, slots=True)
class Page:
    items: list[dict[str, object]]
    has_more: bool
    next_id: int | None

    def payload(self) -> dict[str, object]:
        return {"items": self.items, "has_more": self.has_more}


def package_payload(row: SiteAiPackage, *, current_count: int, pending_count: int, state: str, has_writer: bool) -> dict[str, object]:
    return {
        "id": row.id,
        "status": state,
        "runtime_paused": row.runtime_paused,
        "has_writer": has_writer,
        "current_commit_oid": row.current_commit_oid,
        "current_binding_count": current_count,
        "pending_binding_count": pending_count,
    }


def job_payload(row: LlmJob) -> dict[str, object]:
    actions = set(allowed_review_actions(row.operation, row.state, row.candidate_commit_oid))
    if row.state in _CANCELABLE_STATES:
        actions.add("cancel")
    if row.state == STATE_FAILED and row.operation == OP_SELECT:
        actions.add("resume")
    return {
        "job_id": row.id,
        "apex_domain_id": row.apex_domain_id,
        "target_package_id": row.target_package_id,
        "wait_for_apex_id": row.wait_for_apex_id,
        "operation": row.operation,
        "state": row.state,
        "review_instruction": row.review_instruction,
        "runtime_error": None if row.runtime_error is None else json.loads(row.runtime_error),
        "resolution": row.resolution,
        "candidate_commit_oid": row.candidate_commit_oid,
        "claim_epoch": row.claim_epoch,
        "generation_scene": row.generation_scene,
        "review_rounds": row.review_rounds,
        "manual_review_required": row.manual_review_required,
        "apex_bindings": row.apex_bindings or [],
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
    files = _source_files(source) if commit_oid is None else _commit_files(source, commit_oid)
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
    metadata = _file_summary(source, relative_path)
    total = metadata["size"]
    text = _file_is_text(path) if commit_oid is None else _commit_file_is_text(path, commit_oid)
    if not text:
        return {
            identity_key: commit_oid, **metadata, "type": "bytes",
            "has_more": False, "next_offset": None,
        }
    _page_bounds(offset, limit, total=total, maximum=MAX_CONTENT_PAGE_BYTES, minimum=4)
    with path.open("rb") as stream:
        stream.seek(offset)
        data = stream.read(limit + 1)
    return {
        identity_key: commit_oid,
        **metadata,
        "type": "text",
        **_content_page(data, offset=offset, total=total, limit=limit),
    }


def candidate_diff_payload(
    repository: PackageRepository, *, candidate_commit_oid: str,
    base_commit_oid: str | None, offset: int, limit: int,
) -> dict[str, object]:
    raw = _commit_diff(repository, base_commit_oid, candidate_commit_oid)
    _page_bounds(offset, limit, total=len(raw), maximum=MAX_CONTENT_PAGE_BYTES, minimum=4)
    return {
        "candidate_commit_oid": candidate_commit_oid,
        "base_commit_oid": base_commit_oid,
        "total_bytes": len(raw),
        **_content_page(raw[offset:offset + limit + 1], offset=offset, total=len(raw), limit=limit),
    }


def _file_summary(root: Path, relative_path: str) -> dict[str, object]:
    metadata = (root / relative_path).stat()
    return {
        "path": relative_path,
        "size": metadata.st_size,
        "executable": bool(metadata.st_mode & 0o111),
    }


def _content_page(data: bytes, *, offset: int, total: int, limit: int) -> dict[str, object]:
    end = min(len(data), limit)
    if data and data[0] & 0b1100_0000 == 0b1000_0000:
        raise ValueError("offset splits a UTF-8 code point")
    while end < len(data) and data[end] & 0b1100_0000 == 0b1000_0000:
        end -= 1  # end before a continuation byte, never inside a code point
    return {
        "content": data[:end].decode("utf-8"),
        "encoding": "utf-8",
        "offset": offset,
        "content_bytes": end,
        "has_more": offset + end < total,
        "next_offset": offset + end if offset + end < total else None,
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


@lru_cache(maxsize=32)
def _commit_files(root: Path, commit_oid: str) -> list[str]:
    return _source_files(root)


@lru_cache(maxsize=256)
def _commit_file_is_text(path: Path, commit_oid: str) -> bool:
    return _file_is_text(path)


def _file_is_text(path: Path) -> bool:
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        with path.open("rb") as stream:
            while chunk := stream.read(64 * 1024):
                if b"\0" in chunk:
                    return False
                decoder.decode(chunk)
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        return False
    return True


@lru_cache(maxsize=8)
def _commit_diff(repository: PackageRepository, base_commit_oid: str | None, candidate_commit_oid: str) -> bytes:
    return _source_diff(repository, base_commit_oid, candidate_commit_oid).encode("utf-8")


def _is_text(data: bytes) -> bool:
    if b"\0" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _source_diff(repository: PackageRepository, base_commit_oid: str | None, candidate_commit_oid: str) -> str:
    chunks: list[str] = []
    for change in repository.changed_files(base_commit_oid, candidate_commit_oid):
        path, left, right = change.path, change.old, change.new
        left_mode, right_mode = change.old_mode, change.new_mode
        old, new = left_mode != "absent", right_mode != "absent"
        left_label = _quoted_path(f"a/{path}") if old else "/dev/null"
        right_label = _quoted_path(f"b/{path}") if new else "/dev/null"
        if _is_text(left) and _is_text(right):
            lines = list(difflib.unified_diff(
                left.decode().splitlines(keepends=True), right.decode().splitlines(keepends=True),
                fromfile=left_label, tofile=right_label,
            )) or ([f"--- {left_label}\n", f"+++ {right_label}\n"] if old != new else [])
            for line in lines:
                chunks.append(line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n")
        else:
            change_kind = "added" if not old else "deleted" if not new else "modified"
            chunks.extend((
                f"--- {left_label} (binary; size={len(left)})\n",
                f"+++ {right_label} (binary; size={len(right)})\n",
                f"Binary file {change_kind}.\n",
            ))
        if left_mode != right_mode:
            chunks.append(f"mode {_quoted_path(path)}: {left_mode} -> {right_mode}\n")
    return "".join(chunks)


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
