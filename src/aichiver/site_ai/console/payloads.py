"""Pagination, diff, and response encoding for the Site-AI console."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import difflib
import json
import os
from pathlib import Path, PurePosixPath
import stat
from typing import TYPE_CHECKING

from aichiver.site_ai.console.contracts import (
    MAX_CONTENT_PAGE_BYTES,
    MAX_FILE_LIST_PAGE,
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
        "current_commit_oid": row.current_commit_oid,
        "current_binding_count": int(current_count),
        "pending_binding_count": int(pending_count),
    }


def job_payload(
    row: LlmJob,
) -> dict[str, object]:
    snapshot = job_snapshot(row)
    actions = set(snapshot.allowed_review_actions)
    if snapshot.state in _CANCELABLE_STATES:
        actions.add("cancel")
    return {
        "job_id": snapshot.job_id,
        "apex_domain_id": snapshot.apex_domain_id,
        "target_package_id": snapshot.target_package_id,
        "operation": snapshot.operation,
        "state": snapshot.state,
        "review_instruction": snapshot.review_instruction,
        "candidate_commit_oid": snapshot.candidate_commit_oid,
        "claim_epoch": snapshot.claim_epoch,
        "allowed_actions": sorted(actions),
    }


def receipt(job_id: int, state: str) -> dict[str, object]:
    return {"job_id": int(job_id), "state": str(state)}


def normalize_relative_path(value: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise ValueError("package file path is invalid")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or path.as_posix() != value
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise ValueError("package file path is invalid")
    return value


@dataclass(frozen=True, slots=True)
class _SourceFile:
    path: str
    size: int
    executable: bool


def candidate_file_list_payload(
    source: str | Path,
    candidate_commit_oid: str,
    *,
    offset: int,
    limit: int,
) -> dict[str, object]:
    return _file_list_payload(
        source,
        identity={"candidate_commit_oid": candidate_commit_oid},
        offset=offset,
        limit=limit,
    )


def package_file_list_payload(
    source: str | Path,
    current_commit_oid: str | None,
    *,
    offset: int,
    limit: int,
) -> dict[str, object]:
    return _file_list_payload(
        source,
        identity={"current_commit_oid": current_commit_oid},
        offset=offset,
        limit=limit,
    )


def _file_list_payload(
    source: str | Path,
    *,
    identity: dict[str, object],
    offset: int,
    limit: int,
) -> dict[str, object]:
    files = _source_files(source)
    _page_bounds(
        offset,
        limit,
        total=len(files),
        maximum=MAX_FILE_LIST_PAGE,
    )
    end = min(len(files), offset + limit)
    return {
        **identity,
        "items": [_file_summary(entry) for entry in files[offset:end]],
        "offset": offset,
        "total": len(files),
        "has_more": end < len(files),
        "next_offset": end if end < len(files) else None,
    }


def candidate_file_payload(
    source: str | Path,
    candidate_commit_oid: str,
    relative_path: str,
    *,
    offset: int,
    limit: int,
) -> dict[str, object]:
    return _file_payload(
        source,
        relative_path,
        identity={"candidate_commit_oid": candidate_commit_oid},
        offset=offset,
        limit=limit,
    )


def package_file_payload(
    source: str | Path,
    current_commit_oid: str | None,
    relative_path: str,
    *,
    offset: int,
    limit: int,
) -> dict[str, object]:
    return _file_payload(
        source,
        relative_path,
        identity={"current_commit_oid": current_commit_oid},
        offset=offset,
        limit=limit,
    )


def _file_payload(
    source: str | Path,
    relative_path: str,
    *,
    identity: dict[str, object],
    offset: int,
    limit: int,
) -> dict[str, object]:
    entry, data = _read_source_file(source, relative_path)
    text = _is_text(data)
    return {
        **identity,
        **_file_summary(entry),
        "type": "text" if text else "bytes",
        **_content_page(
            data,
            offset=offset,
            limit=limit,
            text=text,
        ),
    }


def candidate_diff_payload(
    base: str | Path | None,
    candidate: str | Path,
    *,
    candidate_commit_oid: str,
    base_commit_oid: str | None,
    offset: int,
    limit: int,
) -> dict[str, object]:
    raw = _source_diff(base, candidate).encode("utf-8")
    return {
        "candidate_commit_oid": candidate_commit_oid,
        "base_commit_oid": base_commit_oid,
        "total_bytes": len(raw),
        **_content_page(raw, offset=offset, limit=limit, text=True),
    }


def _file_summary(entry: _SourceFile) -> dict[str, object]:
    return {
        "path": entry.path,
        "size": entry.size,
        "executable": entry.executable,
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


def _source_root(value: str | Path) -> Path:
    path = Path(value)
    if path.is_symlink():
        raise ValueError("package source root must not be a symlink")
    try:
        root = path.resolve(strict=True)
    except OSError as exc:
        raise ValueError("package source root is unavailable") from exc
    if not root.is_dir():
        raise ValueError("package source root is not a directory")
    return root


def _source_files(value: str | Path) -> tuple[_SourceFile, ...]:
    root = _source_root(value)
    files: list[_SourceFile] = []
    def fail(error: OSError) -> None:
        raise ValueError("package source could not be listed") from error

    for directory, names, filenames in os.walk(
        root,
        followlinks=False,
        onerror=fail,
    ):
        current = Path(directory)
        names.sort()
        filenames.sort()
        for name in names:
            if (current / name).is_symlink():
                raise ValueError("package source contains a symlink")
        for name in filenames:
            source = current / name
            try:
                metadata = source.stat(follow_symlinks=False)
            except OSError as exc:
                raise ValueError("package source file is unavailable") from exc
            if not stat.S_ISREG(metadata.st_mode):
                raise ValueError("package source contains a non-plain file")
            files.append(
                _SourceFile(
                    path=source.relative_to(root).as_posix(),
                    size=metadata.st_size,
                    executable=bool(metadata.st_mode & 0o111),
                )
            )
    files.sort(key=lambda entry: entry.path.encode("utf-8"))
    return tuple(files)


def _read_source_file(
    value: str | Path,
    relative_path: str,
) -> tuple[_SourceFile, bytes]:
    normalized = normalize_relative_path(relative_path)
    root = _source_root(value)
    source = root
    try:
        for part in PurePosixPath(normalized).parts:
            source = source / part
            if source.is_symlink():
                raise ValueError("package file path traverses a symlink")
    except OSError as exc:
        raise ValueError("package file path is unavailable") from exc
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(source, flags)
    except FileNotFoundError as exc:
        raise LookupError(f"package file does not exist: {normalized}") from exc
    except OSError as exc:
        raise ValueError("package file is unavailable") from exc
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("package file is not a plain file")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            data = stream.read()
        after = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    if _stat_identity(before) != _stat_identity(after) or len(data) != before.st_size:
        raise ValueError("package file changed while being read")
    return (
        _SourceFile(
            path=normalized,
            size=before.st_size,
            executable=bool(before.st_mode & 0o111),
        ),
        data,
    )


def _stat_identity(value: os.stat_result) -> tuple[int, ...]:
    return (
        value.st_dev,
        value.st_ino,
        value.st_mode,
        value.st_size,
        value.st_mtime_ns,
        value.st_ctime_ns,
    )


def _source_diff(before: str | Path | None, after: str | Path) -> str:
    old = {} if before is None else {entry.path: entry for entry in _source_files(before)}
    new = {entry.path: entry for entry in _source_files(after)}
    chunks: list[str] = []
    for path in sorted(set(old) | set(new), key=lambda value: value.encode("utf-8")):
        left = old.get(path)
        right = new.get(path)
        left_data = b"" if left is None else _read_source_file(before, path)[1]  # type: ignore[arg-type]
        right_data = b"" if right is None else _read_source_file(after, path)[1]
        if (
            left is not None
            and right is not None
            and left_data == right_data
            and left.executable == right.executable
        ):
            continue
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
                    f"--- {left_label} (binary; size={len(left_data)})\n",
                    f"+++ {right_label} (binary; size={len(right_data)})\n",
                    "@@ binary base64 @@\n",
                    f"-{base64.b64encode(left_data).decode('ascii')}\n",
                    f"+{base64.b64encode(right_data).decode('ascii')}\n",
                )
            )
        left_mode = (
            "100755" if left is not None and left.executable else "100644"
        ) if left is not None else "absent"
        right_mode = (
            "100755" if right is not None and right.executable else "100644"
        ) if right is not None else "absent"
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
    "candidate_file_list_payload",
    "candidate_file_payload",
    "job_payload",
    "normalize_relative_path",
    "package_file_list_payload",
    "package_file_payload",
    "package_payload",
    "receipt",
]
