"""Pagination, source pages and diffs for the Site-AI console."""

from __future__ import annotations

import codecs
import difflib
import json
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from aichiver.authoring.state import (
    STATE_AWAITING_REVIEW,
    STATE_DRAINING,
    STATE_GENERATING,
    STATE_QUEUED,
    STATE_VALIDATING,
    STATE_WAITING_DEPENDENCY,
    allowed_review_actions,
)
from aichiver.packages.layout import is_canonical_relative_path
from aichiver.packages.source.repository import PackageRepository

if TYPE_CHECKING:
    from aichiver.db.models.console import AuthoringWorkflow
    from aichiver.packages.console.queries import PackageRecord

_CANCELABLE_STATES = frozenset({STATE_GENERATING, STATE_DRAINING, STATE_QUEUED, STATE_VALIDATING, STATE_AWAITING_REVIEW, STATE_WAITING_DEPENDENCY})


def package_payload(record: PackageRecord) -> dict[str, object]:
    return {
        "id": record.row.id,
        "frontend_name": record.row.frontend_registered_name,
        "status": record.state,
        "runtime_paused": record.row.runtime_paused,
        "has_writer": record.has_writer,
        "current_commit_oid": record.row.current_commit_oid,
        "current_binding_count": record.current_count,
        "pending_binding_count": record.pending_count,
    }


def job_payload(
    row: AuthoringWorkflow, *, automatic_review: bool, resumable: bool,
    apex_names: Mapping[int, str],
) -> dict[str, object]:
    actions = set() if automatic_review else set(allowed_review_actions(row.operation, row.state, row.candidate_commit_oid))
    if row.state in _CANCELABLE_STATES:
        actions.add("cancel")
    if resumable:
        actions.add("resume")
    return {
        "job_id": row.id,
        "llm_job_id": row.llm_job_id,
        "conversation_id": row.conversation_id,
        "apex_domain_id": row.apex_domain_id,
        "apex_hostname": apex_names.get(row.apex_domain_id),
        "target_package_id": row.target_package_id,
        "wait_for_apex_id": row.wait_for_apex_id,
        "operation": row.operation,
        "state": row.state,
        "review_instruction": row.review_instruction,
        "resolution": row.resolution,
        "candidate_commit_oid": row.candidate_commit_oid,
        "base_commit_oid": row.base_commit_oid,
        "claim_epoch": row.claim_epoch,
        "generation_scene": row.generation_scene,
        "review_rounds": row.review_rounds,
        "manual_review_required": row.manual_review_required,
        "review_owner": ("automatic" if automatic_review else "human") if row.state == STATE_AWAITING_REVIEW else None,
        "resumable": resumable,
        "apex_bindings": [
            {**entry, "apex_hostname": apex_names[entry["apex_domain_id"]]}
            for entry in row.apex_bindings or ()
        ],
        "allowed_actions": sorted(actions),
    }


def job_detail_payload(
    row: AuthoringWorkflow, *, automatic_review: bool, resumable: bool,
    apex_names: Mapping[int, str],
) -> dict[str, object]:
    return {
        **job_payload(row, automatic_review=automatic_review, resumable=resumable, apex_names=apex_names),
        "runtime_error": None if row.runtime_error is None else json.loads(row.runtime_error),
    }


def receipt(job_id: int, state: str) -> dict[str, object]:
    return {"job_id": job_id, "state": str(state)}


def file_list_payload(
    source: Path, *, identity_key: str, commit_oid: str | None, offset: int, limit: int,
) -> dict[str, object]:
    files = _source_files(source) if commit_oid is None else _commit_files(source, commit_oid)
    _page_bounds(offset, total=len(files))
    end = min(len(files), offset + limit)
    return {
        identity_key: commit_oid,
        "items": [_file_summary(source, path) for path in files[offset:end]],
        "offset": offset,
        "total": len(files),
    }


def file_payload(
    source: Path, relative_path: str, *, identity_key: str, commit_oid: str | None,
    offset: int, limit: int,
) -> dict[str, object]:
    if not is_canonical_relative_path(relative_path):
        raise ValueError("package file path is invalid")
    path = source / relative_path
    if not path.is_file():
        raise LookupError(f"package file does not exist: {relative_path}")
    metadata = _file_summary(source, relative_path)
    total = metadata["size"]
    text = _file_is_text(path) if commit_oid is None else _commit_file_is_text(path, commit_oid)
    if not text:
        return {identity_key: commit_oid, **metadata, "type": "bytes"}
    _page_bounds(offset, total=total)
    with path.open("rb") as stream:
        stream.seek(offset)
        data = stream.read(limit + 1)
    return {
        identity_key: commit_oid,
        **metadata,
        "type": "text",
        **_content_page(data, offset=offset, limit=limit),
    }


def candidate_diff_payload(
    repository: PackageRepository, *, candidate_commit_oid: str,
    base_commit_oid: str | None, offset: int, limit: int,
) -> dict[str, object]:
    raw = _commit_diff(repository, base_commit_oid, candidate_commit_oid)
    _page_bounds(offset, total=len(raw))
    return {
        "candidate_commit_oid": candidate_commit_oid,
        "base_commit_oid": base_commit_oid,
        "total_bytes": len(raw),
        **_content_page(raw[offset:offset + limit + 1], offset=offset, limit=limit),
    }


def _file_summary(root: Path, relative_path: str) -> dict[str, object]:
    metadata = (root / relative_path).stat()
    return {
        "path": relative_path,
        "size": metadata.st_size,
        "executable": bool(metadata.st_mode & 0o111),
    }


def _content_page(data: bytes, *, offset: int, limit: int) -> dict[str, object]:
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
    }


def _page_bounds(offset: int, *, total: int) -> None:
    if offset > total:
        raise ValueError("offset exceeds the content length")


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
    "candidate_diff_payload",
    "file_list_payload",
    "file_payload",
    "job_detail_payload",
    "job_payload",
    "package_payload",
    "receipt",
]
