"""CAS-guarded, package-relative text-file tools for candidate authoring.

The model never receives the physical candidate root. Every lookup is anchored
to an already-open directory descriptor, nested directories are opened with
``O_NOFOLLOW``, and writes replace complete files only after a SHA-256 compare
and swap. No filename carries a crawler, codec, plan, or review identity.
"""

from __future__ import annotations

import errno
import hashlib
import os
import secrets
import stat
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from webarchiver.site_ai.path_safety import PathSafetyError


DRAFT_FILE_LIST_DEFAULT_LIMIT = 40
DRAFT_FILE_LIST_MAX_LIMIT = 200
DRAFT_FILE_LIST_MAX_FILES = 4096
DRAFT_FILE_LIST_MAX_TOTAL_BYTES = 16 * 1024 * 1024
DRAFT_FILE_READ_DEFAULT_CHARS = 16_000
DRAFT_FILE_READ_MAX_CHARS = 24_000
DRAFT_FILE_READ_MAX_ITEMS = 8
DRAFT_FILE_READ_MAX_TOTAL_CHARS = 24_000
DRAFT_FILE_MAX_BYTES = 2 * 1024 * 1024
DRAFT_FILE_WRITE_MAX_ITEMS = 8
DRAFT_FILE_WRITE_MAX_BYTES = 128 * 1024
DRAFT_FILE_WRITE_MAX_TOTAL_BYTES = 512 * 1024
DRAFT_FILE_PATCH_MAX_REPLACEMENTS = 32
DRAFT_FILE_PATCH_MAX_TOTAL_CHARS = 256 * 1024
DRAFT_FILE_DELETE_MAX_ITEMS = 8
DRAFT_FILE_PATH_MAX_CHARS = 240
ABSENT_SHA256 = "absent"

_FORBIDDEN_PARTS = frozenset({".git", "__pycache__"})
_FORBIDDEN_SUFFIXES = (".pyc", ".pyo")
_SHA256_CHARS = frozenset("0123456789abcdef")


class DraftFileConflictError(RuntimeError):
    """A candidate changed after the caller observed its digest."""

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


@dataclass(frozen=True, slots=True)
class _TextReplacement:
    old: str
    new: str


@dataclass(frozen=True, slots=True)
class _PatchRequest:
    path: str
    expected_sha256: str
    replacements: tuple[_TextReplacement, ...]


@dataclass(slots=True)
class _StagedWrite:
    request: _WriteRequest
    parent_fd: int
    name: str
    temporary: str


def list_draft_files(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    """List every regular candidate file by canonical relative path."""

    offset = _bounded_integer(arguments.get("offset"), default=0, minimum=0)
    limit = _bounded_integer(
        arguments.get("limit"),
        default=DRAFT_FILE_LIST_DEFAULT_LIMIT,
        minimum=1,
        maximum=DRAFT_FILE_LIST_MAX_LIMIT,
    )
    root_fd = _open_draft_root(context)
    try:
        names = _candidate_files(root_fd)
        selected = names[offset : offset + limit]
        items: list[dict[str, object]] = []
        total_bytes = 0
        for path in selected:
            payload = _read_regular_file(root_fd, path)
            total_bytes += len(payload)
            if total_bytes > DRAFT_FILE_LIST_MAX_TOTAL_BYTES:
                raise ValueError("listed draft files exceed the aggregate byte limit")
            items.append(
                {
                    "path": path,
                    "type": _draft_file_kind(path),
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
    """Read bounded UTF-8 ranges from arbitrary regular candidate files."""

    requests = arguments.get("files")
    if not isinstance(requests, list) or not requests:
        raise ValueError("files must be a non-empty list")
    if len(requests) > DRAFT_FILE_READ_MAX_ITEMS:
        raise ValueError(f"files exceeds the {DRAFT_FILE_READ_MAX_ITEMS}-item read limit")

    normalized: list[tuple[str, int, int]] = []
    seen: set[str] = set()
    for item in requests:
        if not isinstance(item, dict):
            raise ValueError("each files item must be an object")
        if not {"path"} <= set(item) <= {"path", "offset", "max_chars"}:
            raise ValueError("read files item contains unsupported properties")
        path = _canonical_relative_path(item.get("path"))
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
        normalized.append((path, offset, max_chars))

    root_fd = _open_draft_root(context)
    try:
        items: list[dict[str, object]] = []
        returned_chars = 0
        for path, offset, max_chars in normalized:
            payload = _read_regular_file(root_fd, path)
            content = _decode_utf8(payload, path)
            end = min(len(content), offset + max_chars)
            truncated = end < len(content)
            chunk = content[offset:end] if offset < len(content) else ""
            returned_chars += len(chunk)
            if returned_chars > DRAFT_FILE_READ_MAX_TOTAL_CHARS:
                raise ValueError(
                    "draft content exceeds the aggregate character limit"
                )
            items.append(
                {
                    "path": path,
                    "type": _draft_file_kind(path),
                    "bytes": len(payload),
                    "chars": len(content),
                    "sha256": _sha256(payload),
                    "offset": offset,
                    "content": chunk,
                    "truncated": truncated,
                    "next_offset": end if truncated else None,
                }
            )
        return {"status": "ok", "items": items}
    finally:
        os.close(root_fd)


def write_draft_files(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    """Create or replace complete UTF-8 files with per-file atomic writes."""

    requests = _write_requests(arguments.get("files"))
    root_fd = _open_draft_root(context)
    staged: list[_StagedWrite] = []
    try:
        # Reject the whole batch before creating directories or temporary files.
        for request in requests:
            _check_expected_digest(root_fd, request)
        for request in requests:
            parent_fd, name = _open_parent(root_fd, request.path, create=True)
            try:
                temporary = _stage_payload(parent_fd, request.payload)
            except Exception:
                os.close(parent_fd)
                raise
            staged.append(
                _StagedWrite(
                    request=request,
                    parent_fd=parent_fd,
                    name=name,
                    temporary=temporary,
                )
            )

        # Keep the CAS boundary explicit even though MCP calls are serialized.
        for request in requests:
            _check_expected_digest(root_fd, request)

        results: list[dict[str, object]] = []
        for item in staged:
            request = item.request
            if request.expected_sha256 == ABSENT_SHA256:
                try:
                    os.link(
                        item.temporary,
                        item.name,
                        src_dir_fd=item.parent_fd,
                        dst_dir_fd=item.parent_fd,
                        follow_symlinks=False,
                    )
                except FileExistsError as exc:
                    raise DraftFileConflictError(
                        f"draft file changed; reread before writing: {request.path}"
                    ) from exc
                os.unlink(item.temporary, dir_fd=item.parent_fd)
                action = "created"
            else:
                _check_expected_digest(root_fd, request)
                os.replace(
                    item.temporary,
                    item.name,
                    src_dir_fd=item.parent_fd,
                    dst_dir_fd=item.parent_fd,
                )
                action = "replaced"
            item.temporary = ""
            os.fsync(item.parent_fd)
            results.append(
                {
                    "path": request.path,
                    "action": action,
                    "bytes": len(request.payload),
                    "sha256": _sha256(request.payload),
                }
            )
        os.fsync(root_fd)
        return {"status": "ok", "atomicity": "per_file", "items": results}
    finally:
        for item in staged:
            if item.temporary:
                try:
                    os.unlink(item.temporary, dir_fd=item.parent_fd)
                except FileNotFoundError:
                    pass
            os.close(item.parent_fd)
        os.close(root_fd)


def patch_draft_files(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    """Apply ordered, exact text replacements behind the existing write CAS."""

    requests = _patch_requests(arguments.get("files"))
    root_fd = _open_draft_root(context)
    writes: list[dict[str, object]] = []
    try:
        for request in requests:
            payload = _read_regular_file(root_fd, request.path)
            if _sha256(payload) != request.expected_sha256:
                raise DraftFileConflictError(
                    f"draft file changed; reread before patching: {request.path}"
                )
            content = _decode_utf8(payload, request.path)
            for replacement in request.replacements:
                matches = content.count(replacement.old)
                if matches != 1:
                    raise DraftFileConflictError(
                        "draft replacement is no longer unique; "
                        f"reread before patching: {request.path}"
                    )
                content = content.replace(
                    replacement.old,
                    replacement.new,
                    1,
                )
            writes.append(
                {
                    "path": request.path,
                    "content": content,
                    "expected_sha256": request.expected_sha256,
                }
            )
    finally:
        os.close(root_fd)

    result = write_draft_files(context, {"files": writes})
    return {
        **result,
        "mode": "ordered_exact_replacements",
        "items": [
            {**item, "action": "patched"}
            for item in result["items"]
        ],
    }


def delete_draft_files(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    """Delete an independently named CAS-guarded batch."""

    requests = _delete_requests(arguments.get("files"))
    root_fd = _open_draft_root(context)
    try:
        for request in requests:
            _check_delete_digest(root_fd, request)
        for request in requests:
            _check_delete_digest(root_fd, request)
        for request in requests:
            parent_fd, name = _open_parent(root_fd, request.path, create=False)
            try:
                os.unlink(name, dir_fd=parent_fd)
                os.fsync(parent_fd)
            finally:
                os.close(parent_fd)
        os.fsync(root_fd)
        return {
            "status": "ok",
            "atomicity": "batch_preflight",
            "deleted_count": len(requests),
            "items": [
                {"path": request.path, "sha256": request.expected_sha256}
                for request in requests
            ],
        }
    finally:
        os.close(root_fd)


def _write_requests(value: object) -> list[_WriteRequest]:
    if not isinstance(value, list) or not value:
        raise ValueError("files must be a non-empty list")
    if len(value) > DRAFT_FILE_WRITE_MAX_ITEMS:
        raise ValueError(f"files exceeds the {DRAFT_FILE_WRITE_MAX_ITEMS}-item write limit")
    requests: list[_WriteRequest] = []
    seen: set[str] = set()
    total_bytes = 0
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("each files item must be an object")
        if not {"path", "content"} <= set(item) <= {
            "path",
            "content",
            "expected_sha256",
        }:
            raise ValueError(
                "write files item requires path and content, with only optional expected_sha256"
            )
        path = _canonical_relative_path(item.get("path"))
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
        expected = item.get("expected_sha256", ABSENT_SHA256)
        if not isinstance(expected, str) or not (
            expected == ABSENT_SHA256 or _is_sha256(expected)
        ):
            raise ValueError(
                "expected_sha256 must be 'absent' or an exact lowercase SHA-256 digest"
            )
        requests.append(
            _WriteRequest(path=path, payload=payload, expected_sha256=expected)
        )
    return requests


def _patch_requests(value: object) -> list[_PatchRequest]:
    if not isinstance(value, list) or not value:
        raise ValueError("files must be a non-empty list")
    if len(value) > DRAFT_FILE_WRITE_MAX_ITEMS:
        raise ValueError(
            f"files exceeds the {DRAFT_FILE_WRITE_MAX_ITEMS}-item patch limit"
        )
    requests: list[_PatchRequest] = []
    seen: set[str] = set()
    total_chars = 0
    for item in value:
        if not isinstance(item, dict) or set(item) != {
            "path",
            "expected_sha256",
            "replacements",
        }:
            raise ValueError(
                "patch files item requires exactly path, expected_sha256, and replacements"
            )
        path = _canonical_relative_path(item.get("path"))
        if path in seen:
            raise ValueError(f"duplicate draft path: {path}")
        seen.add(path)
        expected = item.get("expected_sha256")
        if not isinstance(expected, str) or not _is_sha256(expected):
            raise ValueError(
                "expected_sha256 must be an exact lowercase SHA-256 digest"
            )
        raw_replacements = item.get("replacements")
        if not isinstance(raw_replacements, list) or not raw_replacements:
            raise ValueError("replacements must be a non-empty list")
        if len(raw_replacements) > DRAFT_FILE_PATCH_MAX_REPLACEMENTS:
            raise ValueError(
                "replacements exceeds the per-file patch limit"
            )
        replacements: list[_TextReplacement] = []
        for raw_replacement in raw_replacements:
            if not isinstance(raw_replacement, dict) or set(raw_replacement) != {
                "old",
                "new",
            }:
                raise ValueError(
                    "each replacement requires exactly old and new"
                )
            old = raw_replacement.get("old")
            new = raw_replacement.get("new")
            if not isinstance(old, str) or not old:
                raise ValueError("replacement old must be non-empty text")
            if not isinstance(new, str):
                raise ValueError("replacement new must be text")
            if old == new:
                raise ValueError("replacement must change the text")
            total_chars += len(old) + len(new)
            if total_chars > DRAFT_FILE_PATCH_MAX_TOTAL_CHARS:
                raise ValueError("draft patch exceeds the aggregate character limit")
            replacements.append(_TextReplacement(old=old, new=new))
        requests.append(
            _PatchRequest(
                path=path,
                expected_sha256=expected,
                replacements=tuple(replacements),
            )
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
        if not isinstance(item, dict) or set(item) != {"path", "expected_sha256"}:
            raise ValueError(
                "delete files item requires exactly path and expected_sha256"
            )
        path = _canonical_relative_path(item.get("path"))
        if path in seen:
            raise ValueError(f"duplicate draft path: {path}")
        seen.add(path)
        expected = item.get("expected_sha256")
        if not isinstance(expected, str) or not _is_sha256(expected):
            raise ValueError("expected_sha256 must be an exact lowercase SHA-256 digest")
        requests.append(_DeleteRequest(path=path, expected_sha256=expected))
    return requests


def _canonical_relative_path(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("draft path must be a non-empty relative POSIX path")
    if "\x00" in value or len(value) > DRAFT_FILE_PATH_MAX_CHARS or "\\" in value:
        raise ValueError("draft path is invalid")
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value:
        raise ValueError("draft path must use canonical relative POSIX spelling")
    parts = path.parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise ValueError("draft path must stay inside the package")
    if any(part.casefold() in _FORBIDDEN_PARTS for part in parts):
        raise ValueError("draft path names an embedded repository or cache directory")
    if parts[-1].casefold().endswith(_FORBIDDEN_SUFFIXES):
        raise ValueError("compiled cache files are not publishable candidate files")
    return value


def _draft_file_kind(path: str) -> str:
    if path == "router.py":
        return "router"
    if path == "lifecycle.py":
        return "lifecycle"
    if path.endswith(".py"):
        return "python"
    return "file"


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


def _candidate_files(root_fd: int) -> list[str]:
    files: list[str] = []

    def visit(directory_fd: int, prefix: str) -> None:
        try:
            entries = sorted(os.scandir(directory_fd), key=lambda item: item.name)
        except OSError as exc:
            raise PathSafetyError("candidate directory could not be scanned safely") from exc
        for entry in entries:
            if entry.name in {".", ".."}:
                continue
            relative = f"{prefix}/{entry.name}" if prefix else entry.name
            _canonical_relative_path(relative)
            try:
                if entry.is_symlink():
                    raise PathSafetyError(
                        f"candidate tree must not contain a symlink: {relative}"
                    )
                if entry.is_dir(follow_symlinks=False):
                    child_fd = os.open(
                        entry.name,
                        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                        dir_fd=directory_fd,
                    )
                    try:
                        visit(child_fd, relative)
                    finally:
                        os.close(child_fd)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    raise PathSafetyError(
                        f"candidate tree entries must be regular files: {relative}"
                    )
            except OSError as exc:
                raise PathSafetyError(
                    f"candidate tree changed while being scanned: {relative}"
                ) from exc
            files.append(relative)
            if len(files) > DRAFT_FILE_LIST_MAX_FILES:
                raise ValueError("candidate contains too many files to list")

    visit(root_fd, "")
    return files


def _open_parent(root_fd: int, path: str, *, create: bool) -> tuple[int, str]:
    parts = PurePosixPath(path).parts
    current_fd = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            if create:
                try:
                    os.mkdir(part, mode=0o755, dir_fd=current_fd)
                except FileExistsError:
                    pass
            try:
                next_fd = os.open(
                    part,
                    os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                    dir_fd=current_fd,
                )
            except FileNotFoundError:
                raise
            except OSError as exc:
                raise PathSafetyError(
                    f"draft path parent is not a safe directory: {path}"
                ) from exc
            os.close(current_fd)
            current_fd = next_fd
        return current_fd, parts[-1]
    except Exception:
        os.close(current_fd)
        raise


def _read_regular_file(root_fd: int, path: str) -> bytes:
    try:
        parent_fd, name = _open_parent(root_fd, path, create=False)
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"draft file does not exist: {path}") from exc
    try:
        try:
            fd = os.open(
                name,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
                dir_fd=parent_fd,
            )
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise PathSafetyError(f"draft file must not be a symlink: {path}") from exc
            if exc.errno == errno.ENOENT:
                raise FileNotFoundError(f"draft file does not exist: {path}") from exc
            raise
    finally:
        os.close(parent_fd)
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


def _stage_payload(parent_fd: int, payload: bytes) -> str:
    temporary = ""
    fd = -1
    created = False
    try:
        for _attempt in range(32):
            temporary = f".draft-{secrets.token_hex(8)}.tmp"
            try:
                fd = os.open(
                    temporary,
                    os.O_WRONLY
                    | os.O_CREAT
                    | os.O_EXCL
                    | os.O_NOFOLLOW
                    | os.O_CLOEXEC,
                    0o600,
                    dir_fd=parent_fd,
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
                os.unlink(temporary, dir_fd=parent_fd)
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


def _is_sha256(value: str) -> bool:
    return len(value) == 64 and set(value) <= _SHA256_CHARS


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
    "DRAFT_FILE_PATCH_MAX_REPLACEMENTS",
    "DRAFT_FILE_PATCH_MAX_TOTAL_CHARS",
    "DRAFT_FILE_READ_DEFAULT_CHARS",
    "DRAFT_FILE_READ_MAX_CHARS",
    "DRAFT_FILE_READ_MAX_ITEMS",
    "DRAFT_FILE_WRITE_MAX_BYTES",
    "DRAFT_FILE_WRITE_MAX_ITEMS",
    "DraftFileConflictError",
    "delete_draft_files",
    "list_draft_files",
    "patch_draft_files",
    "read_draft_files",
    "write_draft_files",
]
