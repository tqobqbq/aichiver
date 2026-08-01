"""Bounded, draft-relative file tools for autonomous package authoring.

The model never receives the physical draft root.  Every filesystem operation
is anchored to a directory descriptor, refuses symlinks, and returns only
canonical package-relative names.  Python authoring uses complete-file UTF-8
replacements guarded by a SHA-256 compare-and-swap token; codec writes remain
owned by the structured codec tools.
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import secrets
import stat
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from webarchiver.site_ai.path_safety import PathSafetyError


DRAFT_FILE_LIST_DEFAULT_LIMIT = 20
DRAFT_FILE_LIST_MAX_LIMIT = 64
DRAFT_FILE_READ_DEFAULT_CHARS = 24_000
DRAFT_FILE_READ_MAX_CHARS = 48_000
DRAFT_FILE_READ_MAX_ITEMS = 8
DRAFT_FILE_READ_MAX_TOTAL_CHARS = 96_000
DRAFT_FILE_MAX_BYTES = 2 * 1024 * 1024
DRAFT_FILE_LIST_MAX_TOTAL_BYTES = 16 * 1024 * 1024
DRAFT_FILE_WRITE_MAX_ITEMS = 8
DRAFT_FILE_WRITE_MAX_BYTES = 128 * 1024
DRAFT_FILE_WRITE_MAX_TOTAL_BYTES = 512 * 1024
DRAFT_FILE_DELETE_MAX_ITEMS = 8
DRAFT_FILE_PATH_MAX_CHARS = 64
ABSENT_SHA256 = "absent"

_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_NUMBERED_PYTHON_RE = re.compile(r"(?:0|[1-9][0-9]{0,3})[.]py")
_NUMBERED_CODEC_RE = re.compile(r"(?:0|[1-9][0-9]{0,3})[.]codec[.]html")
_SPECIAL_PYTHON_FILES = frozenset({"router.py", "plans.py"})


class DraftFileConflictError(RuntimeError):
    """A draft changed after the caller observed its content digest."""

    failure_kind = "conflict"


@dataclass(frozen=True, slots=True)
class _WriteRequest:
    path: str
    payload: bytes
    expected_sha256: str


@dataclass(frozen=True, slots=True)
class _DeleteRequest:
    path: str
    expected_sha256: str


@dataclass(slots=True)
class _StagedWrite:
    request: _WriteRequest
    temporary: str


def list_draft_files(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    offset = _bounded_integer(arguments.get("offset"), default=0, minimum=0)
    limit = _bounded_integer(
        arguments.get("limit"),
        default=DRAFT_FILE_LIST_DEFAULT_LIMIT,
        minimum=1,
        maximum=DRAFT_FILE_LIST_MAX_LIMIT,
    )
    root_fd = _open_draft_root(context)
    try:
        names = sorted(
            name
            for name in os.listdir(root_fd)
            if _draft_file_kind(name) is not None
        )
        selected = names[offset : offset + limit]
        items: list[dict[str, object]] = []
        total_bytes = 0
        for name in selected:
            payload = _read_regular_file(root_fd, name)
            total_bytes += len(payload)
            if total_bytes > DRAFT_FILE_LIST_MAX_TOTAL_BYTES:
                raise ValueError("listed draft files exceed the aggregate byte limit")
            _decode_utf8(payload, name)
            items.append(
                {
                    "path": name,
                    "type": _draft_file_kind(name),
                    "bytes": len(payload),
                    "sha256": _sha256(payload),
                }
            )
        next_offset = offset + len(items)
        return {
            "status": "ok",
            "items": items,
            "offset": offset,
            "limit": limit,
            "total": len(names),
            "next_offset": next_offset if next_offset < len(names) else None,
        }
    finally:
        os.close(root_fd)


def read_draft_files(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    requests = arguments.get("files")
    if not isinstance(requests, list) or not requests:
        raise ValueError("files must be a non-empty list")
    if len(requests) > DRAFT_FILE_READ_MAX_ITEMS:
        raise ValueError(
            f"files exceeds the {DRAFT_FILE_READ_MAX_ITEMS}-item read limit"
        )

    normalized: list[tuple[str, int, int]] = []
    seen: set[str] = set()
    requested_chars = 0
    for item in requests:
        if not isinstance(item, dict):
            raise ValueError("each files item must be an object")
        unknown = sorted(set(item) - {"path", "offset", "max_chars"})
        if unknown:
            raise ValueError("read files item contains unsupported properties")
        path = _readable_path(item.get("path"))
        if path in seen:
            raise ValueError(f"duplicate draft path: {path}")
        seen.add(path)
        offset = _bounded_integer(item.get("offset"), default=0, minimum=0)
        max_chars = _bounded_integer(
            item.get("max_chars"),
            default=DRAFT_FILE_READ_DEFAULT_CHARS,
            minimum=1,
            maximum=DRAFT_FILE_READ_MAX_CHARS,
        )
        requested_chars += max_chars
        if requested_chars > DRAFT_FILE_READ_MAX_TOTAL_CHARS:
            raise ValueError("requested draft content exceeds the aggregate character limit")
        normalized.append((path, offset, max_chars))

    root_fd = _open_draft_root(context)
    try:
        items: list[dict[str, object]] = []
        for path, offset, max_chars in normalized:
            payload = _read_regular_file(root_fd, path)
            content = _decode_utf8(payload, path)
            end = min(len(content), offset + max_chars)
            truncated = end < len(content)
            items.append(
                {
                    "path": path,
                    "type": _draft_file_kind(path),
                    "bytes": len(payload),
                    "chars": len(content),
                    "sha256": _sha256(payload),
                    "offset": offset,
                    "content": content[offset:end] if offset < len(content) else "",
                    "truncated": truncated,
                    "next_offset": end if truncated else None,
                }
            )
        return {"status": "ok", "items": items}
    finally:
        os.close(root_fd)


def write_draft_files(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    requests = _write_requests(arguments.get("files"))
    root_fd = _open_draft_root(context)
    staged: list[_StagedWrite] = []
    try:
        # A rejected batch performs no staging and therefore leaves no temp files.
        for request in requests:
            _check_expected_digest(root_fd, request)
        for request in requests:
            temporary = _stage_payload(root_fd, request.path, request.payload)
            staged.append(_StagedWrite(request=request, temporary=temporary))

        _validate_staged_python(root_fd, staged)

        # Detect changes that occurred while payloads were being staged. MCP
        # calls are serialized, but this keeps the CAS contract explicit.
        for request in requests:
            _check_expected_digest(root_fd, request)

        results: list[dict[str, object]] = []
        for item in staged:
            request = item.request
            if request.expected_sha256 == ABSENT_SHA256:
                try:
                    os.link(
                        item.temporary,
                        request.path,
                        src_dir_fd=root_fd,
                        dst_dir_fd=root_fd,
                        follow_symlinks=False,
                    )
                except FileExistsError as exc:
                    raise DraftFileConflictError(
                        f"draft file changed; reread before writing: {request.path}"
                    ) from exc
                os.unlink(item.temporary, dir_fd=root_fd)
                action = "created"
            else:
                _check_expected_digest(root_fd, request)
                os.replace(
                    item.temporary,
                    request.path,
                    src_dir_fd=root_fd,
                    dst_dir_fd=root_fd,
                )
                action = "replaced"
            item.temporary = ""
            results.append(
                {
                    "path": request.path,
                    "action": action,
                    "bytes": len(request.payload),
                    "sha256": _sha256(request.payload),
                }
            )
        os.fsync(root_fd)
        return {
            "status": "ok",
            "atomicity": "per_file",
            "items": results,
        }
    finally:
        for item in staged:
            if not item.temporary:
                continue
            try:
                os.unlink(item.temporary, dir_fd=root_fd)
            except FileNotFoundError:
                pass
        os.close(root_fd)


def delete_draft_files(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    """Delete one CAS-guarded batch without exposing the physical draft root."""

    requests = _delete_requests(arguments.get("files"))
    root_fd = _open_draft_root(context)
    try:
        for request in requests:
            _check_delete_digest(root_fd, request)
        _check_numbered_pairs(root_fd, {request.path for request in requests})

        # Recheck the whole batch immediately before the first unlink. Calls
        # are serialized, but the second pass keeps the CAS boundary explicit.
        for request in requests:
            _check_delete_digest(root_fd, request)

        for request in requests:
            os.unlink(request.path, dir_fd=root_fd)
        os.fsync(root_fd)
        return {
            "status": "ok",
            "atomicity": "batch_preflight",
            "deleted_count": len(requests),
            "items": [
                {
                    "path": request.path,
                    "sha256": request.expected_sha256,
                }
                for request in requests
            ],
        }
    finally:
        os.close(root_fd)


def _write_requests(value: object) -> list[_WriteRequest]:
    if not isinstance(value, list) or not value:
        raise ValueError("files must be a non-empty list")
    if len(value) > DRAFT_FILE_WRITE_MAX_ITEMS:
        raise ValueError(
            f"files exceeds the {DRAFT_FILE_WRITE_MAX_ITEMS}-item write limit"
        )
    requests: list[_WriteRequest] = []
    seen: set[str] = set()
    total_bytes = 0
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("each files item must be an object")
        item_keys = set(item)
        if not {"path", "content"} <= item_keys <= {
            "path",
            "content",
            "expected_sha256",
        }:
            raise ValueError(
                "write files item requires path and content, with only optional expected_sha256"
            )
        path = _writable_path(item.get("path"))
        if path in seen:
            raise ValueError(f"duplicate draft path: {path}")
        seen.add(path)
        content = item.get("content")
        if not isinstance(content, str):
            raise ValueError("content must be a UTF-8 string")
        payload = content.encode("utf-8")
        if len(payload) > DRAFT_FILE_WRITE_MAX_BYTES:
            raise ValueError(
                f"draft file exceeds the {DRAFT_FILE_WRITE_MAX_BYTES}-byte write limit: {path}"
            )
        total_bytes += len(payload)
        if total_bytes > DRAFT_FILE_WRITE_MAX_TOTAL_BYTES:
            raise ValueError("draft write batch exceeds the aggregate byte limit")
        # An omitted digest is a create-only assertion. It can never replace an
        # existing file, so replacements still require an explicit CAS hash.
        expected = item.get("expected_sha256", ABSENT_SHA256)
        if not isinstance(expected, str) or not (
            expected == ABSENT_SHA256 or _SHA256_RE.fullmatch(expected)
        ):
            raise ValueError(
                "expected_sha256 must be 'absent' or an exact lowercase SHA-256 digest"
            )
        requests.append(
            _WriteRequest(path=path, payload=payload, expected_sha256=expected)
        )
    return requests


def _delete_requests(value: object) -> list[_DeleteRequest]:
    if not isinstance(value, list) or not value:
        raise ValueError("files must be a non-empty list")
    if len(value) > DRAFT_FILE_DELETE_MAX_ITEMS:
        raise ValueError(
            f"files exceeds the {DRAFT_FILE_DELETE_MAX_ITEMS}-item delete limit"
        )
    requests: list[_DeleteRequest] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("each files item must be an object")
        if set(item) != {"path", "expected_sha256"}:
            raise ValueError(
                "delete files item requires exactly path and expected_sha256"
            )
        path = _readable_path(item.get("path"))
        if path in seen:
            raise ValueError(f"duplicate draft path: {path}")
        seen.add(path)
        expected = item.get("expected_sha256")
        if not isinstance(expected, str) or not _SHA256_RE.fullmatch(expected):
            raise ValueError(
                "expected_sha256 must be an exact lowercase SHA-256 digest"
            )
        requests.append(_DeleteRequest(path=path, expected_sha256=expected))
    return requests


def _readable_path(value: object) -> str:
    path = _canonical_root_path(value)
    if _draft_file_kind(path) is None:
        raise ValueError(f"unsupported draft file: {path}")
    return path


def _writable_path(value: object) -> str:
    path = _canonical_root_path(value)
    if not (_NUMBERED_PYTHON_RE.fullmatch(path) or path in _SPECIAL_PYTHON_FILES):
        raise ValueError(f"draft writes are limited to generated Python files: {path}")
    return path


def _canonical_root_path(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("draft path must be a non-empty relative POSIX path")
    if "\x00" in value or len(value) > DRAFT_FILE_PATH_MAX_CHARS:
        raise ValueError("draft path is invalid")
    if "\\" in value:
        raise ValueError("draft path must use canonical POSIX spelling")
    path = PurePosixPath(value)
    if path.is_absolute() or len(path.parts) != 1:
        raise ValueError("draft path must name one file in the package root")
    if path.parts[0] in {"", ".", ".."} or path.as_posix() != value:
        raise ValueError("draft path must use canonical relative POSIX spelling")
    return value


def _draft_file_kind(path: str) -> str | None:
    if _NUMBERED_PYTHON_RE.fullmatch(path):
        return "crawler"
    if _NUMBERED_CODEC_RE.fullmatch(path):
        return "codec"
    if path == "router.py":
        return "router"
    if path == "plans.py":
        return "plans"
    return None


def _open_draft_root(context: Any) -> int:
    if str(getattr(context, "phase", "") or "").strip().lower() != "build":
        raise ValueError("draft files require an active build draft")
    root = getattr(context, "package_path", None)
    if not isinstance(root, str) or not root.strip():
        raise ValueError("draft files require an active build draft")
    try:
        return os.open(
            root,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
        )
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            raise FileNotFoundError("active build draft is unavailable") from None
        raise PathSafetyError("active build draft changed or is not safe") from None


def _read_regular_file(root_fd: int, path: str) -> bytes:
    try:
        fd = os.open(
            path,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
            dir_fd=root_fd,
        )
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise PathSafetyError(f"draft file must not be a symlink: {path}") from exc
        if exc.errno == errno.ENOENT:
            raise FileNotFoundError(f"draft file does not exist: {path}") from exc
        raise
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise PathSafetyError(f"draft file must be regular: {path}")
        if info.st_size > DRAFT_FILE_MAX_BYTES:
            raise ValueError(
                f"draft file exceeds the {DRAFT_FILE_MAX_BYTES}-byte read limit: {path}"
            )
        chunks: list[bytes] = []
        remaining = DRAFT_FILE_MAX_BYTES + 1
        while remaining > 0:
            chunk = os.read(fd, min(64 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        payload = b"".join(chunks)
        if len(payload) > DRAFT_FILE_MAX_BYTES:
            raise ValueError(
                f"draft file exceeds the {DRAFT_FILE_MAX_BYTES}-byte read limit: {path}"
            )
        return payload
    finally:
        os.close(fd)


def _check_expected_digest(root_fd: int, request: _WriteRequest) -> None:
    try:
        payload = _read_regular_file(root_fd, request.path)
    except FileNotFoundError:
        if request.expected_sha256 == ABSENT_SHA256:
            return
        raise DraftFileConflictError(
            f"draft file changed; reread before writing: {request.path}"
        ) from None
    if request.expected_sha256 == ABSENT_SHA256:
        raise DraftFileConflictError(
            f"draft file already exists; reread before writing: {request.path}"
        )
    if _sha256(payload) != request.expected_sha256:
        raise DraftFileConflictError(
            f"draft file changed; reread before writing: {request.path}"
        )


def _check_delete_digest(root_fd: int, request: _DeleteRequest) -> None:
    try:
        payload = _read_regular_file(root_fd, request.path)
    except FileNotFoundError:
        raise DraftFileConflictError(
            f"draft file changed; reread before deleting: {request.path}"
        ) from None
    if _sha256(payload) != request.expected_sha256:
        raise DraftFileConflictError(
            f"draft file changed; reread before deleting: {request.path}"
        )


def _check_numbered_pairs(root_fd: int, requested_paths: set[str]) -> None:
    for path in sorted(requested_paths):
        crawler_match = _NUMBERED_PYTHON_RE.fullmatch(path)
        codec_match = _NUMBERED_CODEC_RE.fullmatch(path)
        if crawler_match:
            counterpart = f"{path[:-3]}.codec.html"
        elif codec_match:
            counterpart = f"{path[:-11]}.py"
        else:
            continue
        if counterpart in requested_paths or not _draft_entry_exists(
            root_fd, counterpart
        ):
            continue
        raise ValueError(
            "numbered crawler and codec must be deleted together when both exist: "
            f"{path}, {counterpart}"
        )


def _draft_entry_exists(root_fd: int, path: str) -> bool:
    try:
        os.stat(path, dir_fd=root_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _validate_staged_python(root_fd: int, staged: list[_StagedWrite]) -> None:
    # Import lazily because draft validation imports tool-side contracts.
    from pathlib import Path

    from webarchiver.site_ai.agent_draft_validation import (
        validate_generated_code_capabilities,
    )

    # Address the staged payloads through the already-open no-follow directory
    # descriptor. Re-resolving context.package_path here would permit a path
    # replacement to validate different bytes from those later committed.
    draft_root = Path("/proc/self/fd") / str(root_fd)
    issues: list[str] = []
    for item in staged:
        temporary_path = draft_root / item.temporary
        role = _draft_file_kind(item.request.path)
        item_issues = validate_generated_code_capabilities(
            temporary_path,
            role=role,
        )
        temporary_prefix = f"{temporary_path.name}:"
        for issue in item_issues:
            if issue.startswith(temporary_prefix):
                issue = f"{item.request.path}:{issue[len(temporary_prefix):]}"
            issues.append(issue)
    if not issues:
        return
    shown = issues[:6]
    suffix = (
        f" | {len(issues) - len(shown)} more"
        if len(issues) > len(shown)
        else ""
    )
    raise ValueError(
        "generated Python capability preflight failed: "
        + " | ".join(shown)
        + suffix
    )


def _stage_payload(root_fd: int, path: str, payload: bytes) -> str:
    temporary = ""
    fd = -1
    created = False
    try:
        for _attempt in range(32):
            temporary = f".{path}.{secrets.token_hex(8)}"
            try:
                fd = os.open(
                    temporary,
                    os.O_WRONLY
                    | os.O_CREAT
                    | os.O_EXCL
                    | os.O_NOFOLLOW
                    | os.O_CLOEXEC,
                    0o600,
                    dir_fd=root_fd,
                )
            except FileExistsError:
                continue
            created = True
            break
        else:
            raise FileExistsError("could not allocate a temporary draft file")
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(payload)
            handle.flush()
            os.fchmod(handle.fileno(), 0o644)
            os.fsync(handle.fileno())
        return temporary
    except Exception:
        if fd >= 0:
            os.close(fd)
        if created and temporary:
            try:
                os.unlink(temporary, dir_fd=root_fd)
            except FileNotFoundError:
                pass
        raise


def _decode_utf8(payload: bytes, path: str) -> str:
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"draft file is not valid UTF-8: {path}") from exc


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _bounded_integer(
    value: object,
    *,
    default: int,
    minimum: int,
    maximum: int | None = None,
) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("integer argument has the wrong type")
    if value < minimum or (maximum is not None and value > maximum):
        raise ValueError("integer argument is outside the allowed range")
    return value


__all__ = [
    "ABSENT_SHA256",
    "DRAFT_FILE_DELETE_MAX_ITEMS",
    "DRAFT_FILE_LIST_DEFAULT_LIMIT",
    "DRAFT_FILE_LIST_MAX_LIMIT",
    "DRAFT_FILE_MAX_BYTES",
    "DRAFT_FILE_PATH_MAX_CHARS",
    "DRAFT_FILE_READ_DEFAULT_CHARS",
    "DRAFT_FILE_READ_MAX_CHARS",
    "DRAFT_FILE_READ_MAX_ITEMS",
    "DRAFT_FILE_WRITE_MAX_BYTES",
    "DRAFT_FILE_WRITE_MAX_ITEMS",
    "DraftFileConflictError",
    "delete_draft_files",
    "list_draft_files",
    "read_draft_files",
    "write_draft_files",
]
