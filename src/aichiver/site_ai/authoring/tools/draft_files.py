"""CAS-guarded, package-relative text-file tools for candidate authoring.

The model never receives the physical candidate root. Every lookup is anchored
to an already-open directory descriptor, nested directories are opened with
``O_NOFOLLOW``, and writes replace complete files only after a SHA-256 compare
and swap. No filename carries a crawler, codec, plan, or review identity.
"""

from __future__ import annotations

import ast
import errno
import hashlib
import os
import re
import secrets
import stat
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from aichiver.site_ai.package.path_safety import PathSafetyError


DRAFT_FILE_LIST_DEFAULT_LIMIT = 40
DRAFT_FILE_LIST_MAX_LIMIT = 200
DRAFT_FILE_LIST_MAX_FILES = 4096
DRAFT_FILE_LIST_MAX_TOTAL_BYTES = 16 * 1024 * 1024
DRAFT_FILE_READ_DEFAULT_CHARS = 16_000
DRAFT_FILE_READ_MAX_CHARS = 24_000
DRAFT_FILE_READ_MAX_ITEMS = 8
DRAFT_FILE_READ_MAX_TOTAL_CHARS = 24_000
DRAFT_FILE_READ_DEFAULT_CONTEXT_LINES = 20
DRAFT_FILE_READ_MAX_CONTEXT_LINES = 200
DRAFT_FILE_MAX_BYTES = 2 * 1024 * 1024
DRAFT_FILE_SYMBOL_MAX_BYTES = 256 * 1024
DRAFT_FILE_SYMBOL_MAX_AST_NODES = 50_000
DRAFT_FILE_WRITE_MAX_ITEMS = 8
DRAFT_FILE_WRITE_MAX_BYTES = 128 * 1024
DRAFT_FILE_WRITE_MAX_TOTAL_BYTES = 512 * 1024
DRAFT_FILE_PATCH_MAX_REPLACEMENTS = 32
DRAFT_FILE_PATCH_MAX_TOTAL_CHARS = 256 * 1024
# Every preceding replacement applies once, so evolving text cannot exceed the
# initial byte ceiling plus all request text.
DRAFT_FILE_PATCH_MAX_MATCH_COUNT = (
    DRAFT_FILE_MAX_BYTES + DRAFT_FILE_PATCH_MAX_TOTAL_CHARS
)
DRAFT_FILE_DELETE_MAX_ITEMS = 8
DRAFT_FILE_PATH_MAX_CHARS = 240
ABSENT_SHA256 = "absent"
DRAFT_PATCH_CARDINALITY_RECOVERY = (
    "Read the reported path with read_draft_files line or Python-symbol context, "
    "then correct and expand old until it matches exactly once; use the returned "
    "digest and do not retry the unchanged call."
)
DRAFT_PATCH_CONFLICT_REASON_CODES = frozenset(
    {
        "digest_mismatch",
        "replacement_cardinality_mismatch",
    }
)

_FORBIDDEN_PARTS = frozenset({".git", "__pycache__"})
_FORBIDDEN_SUFFIXES = (".pyc", ".pyo")
_SHA256_CHARS = frozenset("0123456789abcdef")
_LINE_ENDINGS = (
    "\r\n",
    "\n",
    "\r",
    "\v",
    "\f",
    "\x1c",
    "\x1d",
    "\x1e",
    "\x85",
    "\u2028",
    "\u2029",
)


class DraftFileConflictError(RuntimeError):
    """A draft CAS or exact-replacement precondition failed."""

    failure_kind = "conflict"

    def __init__(
        self,
        message: str,
        *,
        reason_code: str | None = None,
        path: str | None = None,
        replacement_index: int | None = None,
        match_count: int | None = None,
    ) -> None:
        if reason_code is not None:
            if reason_code not in DRAFT_PATCH_CONFLICT_REASON_CODES:
                raise ValueError("unsupported draft patch conflict reason")
            path = _canonical_relative_path(path)
        elif path is not None:
            raise ValueError("draft conflict path requires a reason code")
        if reason_code == "replacement_cardinality_mismatch":
            if (
                type(replacement_index) is not int
                or not 0 <= replacement_index < DRAFT_FILE_PATCH_MAX_REPLACEMENTS
                or type(match_count) is not int
                or not 0 <= match_count <= DRAFT_FILE_PATCH_MAX_MATCH_COUNT
            ):
                raise ValueError(
                    "replacement cardinality conflict requires bounded integer details"
                )
        elif replacement_index is not None or match_count is not None:
            raise ValueError(
                "replacement details require a cardinality conflict reason"
            )
        super().__init__(message)
        self.reason_code = reason_code
        self.path = path
        self.replacement_index = replacement_index
        self.match_count = match_count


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
class _ReadRequest:
    path: str
    offset: int | None
    line: int | None
    symbol: str | None
    context_lines: int
    max_chars: int | None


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
    """Read bounded UTF-8 ranges or line/symbol-centered candidate excerpts."""

    requests = arguments.get("files")
    if not isinstance(requests, list) or not requests:
        raise ValueError("files must be a non-empty list")
    if len(requests) > DRAFT_FILE_READ_MAX_ITEMS:
        raise ValueError(f"files exceeds the {DRAFT_FILE_READ_MAX_ITEMS}-item read limit")

    pending: list[_ReadRequest] = []
    seen: set[str] = set()
    for item in requests:
        if not isinstance(item, dict):
            raise ValueError("each files item must be an object")
        if not {"path"} <= set(item) <= {
            "path",
            "offset",
            "max_chars",
            "line",
            "symbol",
            "context_lines",
        }:
            raise ValueError("read files item contains unsupported properties")
        path = _canonical_relative_path(item.get("path"))
        if path in seen:
            raise ValueError(f"duplicate draft path: {path}")
        seen.add(path)
        has_line = "line" in item
        has_symbol = "symbol" in item
        has_offset = "offset" in item
        if sum((has_offset, has_line, has_symbol)) > 1:
            raise ValueError("offset, line, and symbol are mutually exclusive")
        if "context_lines" in item and not (has_line or has_symbol):
            raise ValueError("context_lines requires line or symbol")
        line = (
            _item_integer(item, "line", default=1, minimum=1)
            if has_line
            else None
        )
        symbol = _draft_python_symbol(item.get("symbol")) if has_symbol else None
        context_lines = (
            _item_integer(
                item,
                "context_lines",
                default=DRAFT_FILE_READ_DEFAULT_CONTEXT_LINES,
                minimum=1,
                maximum=DRAFT_FILE_READ_MAX_CONTEXT_LINES,
            )
            if has_line or has_symbol
            else DRAFT_FILE_READ_DEFAULT_CONTEXT_LINES
        )
        offset = (
            None
            if has_line or has_symbol
            else _item_integer(item, "offset", default=0, minimum=0)
        )
        max_chars = (
            _item_integer(
                item,
                "max_chars",
                default=DRAFT_FILE_READ_DEFAULT_CHARS,
                minimum=1,
                maximum=DRAFT_FILE_READ_MAX_CHARS,
            )
            if "max_chars" in item
            else None
        )
        pending.append(
            _ReadRequest(
                path=path,
                offset=offset,
                line=line,
                symbol=symbol,
                context_lines=context_lines,
                max_chars=max_chars,
            )
        )

    normalized = _allocate_read_limits(pending)

    root_fd = _open_draft_root(context)
    try:
        items: list[dict[str, object]] = []
        returned_chars = 0
        for request in normalized:
            assert request.max_chars is not None
            payload = _read_regular_file(root_fd, request.path)
            if request.symbol is not None:
                _require_python_symbol_source(request.path, payload)
            content = _decode_utf8(payload, request.path)
            line_spans = _logical_line_spans(content)
            target_line = request.line
            if request.symbol is not None:
                target_line = _python_symbol_line(
                    content,
                    path=request.path,
                    symbol=request.symbol,
                )
            if target_line is None:
                assert request.offset is not None
                offset = request.offset
                end = min(len(content), offset + request.max_chars)
            else:
                if target_line > len(line_spans):
                    raise ValueError(
                        f"line is outside the draft file range: {request.path}"
                    )
                offset, end = _line_centered_range(
                    line_spans,
                    line=target_line,
                    context_lines=request.context_lines,
                    max_chars=request.max_chars,
                )
            truncated = end < len(content)
            chunk = content[offset:end] if offset < len(content) else ""
            returned_chars += len(chunk)
            if returned_chars > DRAFT_FILE_READ_MAX_TOTAL_CHARS:
                raise ValueError(
                    "draft content exceeds the aggregate character limit"
                )
            items.append(
                {
                    "path": request.path,
                    "type": _draft_file_kind(request.path),
                    "bytes": len(payload),
                    "chars": len(content),
                    "sha256": _sha256(payload),
                    "offset": offset,
                    "start_line": _line_at_offset(line_spans, offset),
                    "end_line": _line_at_offset(
                        line_spans,
                        end - 1 if chunk else offset,
                    ),
                    "content": chunk,
                    "truncated": truncated,
                    "next_offset": end if truncated else None,
                }
            )
        return {"status": "ok", "items": items}
    finally:
        os.close(root_fd)


def _allocate_read_limits(
    requests: list[_ReadRequest],
) -> list[_ReadRequest]:
    """Charge explicit ranges first, then fairly bound omitted ranges."""

    explicit_chars = sum(
        max_chars
        for request in requests
        if (max_chars := request.max_chars) is not None
    )
    default_count = sum(request.max_chars is None for request in requests)
    remaining = DRAFT_FILE_READ_MAX_TOTAL_CHARS - explicit_chars
    if remaining < 0 or (default_count and remaining < default_count):
        raise ValueError("draft content exceeds the aggregate character limit")

    default_chars = 0
    default_remainder = 0
    if default_count:
        default_chars, default_remainder = divmod(remaining, default_count)

    allocated: list[_ReadRequest] = []
    default_index = 0
    for request in requests:
        max_chars = request.max_chars
        if max_chars is None:
            max_chars = min(
                DRAFT_FILE_READ_DEFAULT_CHARS,
                default_chars + (default_index < default_remainder),
            )
            default_index += 1
        allocated.append(
            _ReadRequest(
                path=request.path,
                offset=request.offset,
                line=request.line,
                symbol=request.symbol,
                context_lines=request.context_lines,
                max_chars=max_chars,
            )
        )
    return allocated


def _draft_python_symbol(value: object) -> str:
    if (
        type(value) is not str
        or len(value) > 128
        or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value) is None
    ):
        raise ValueError("symbol must be an ASCII Python identifier")
    return value


def _require_python_symbol_source(path: str, payload: bytes) -> None:
    """Reject expensive symbol analysis before decoding or parsing source."""

    if not path.endswith(".py"):
        raise ValueError("symbol-centered reads require a Python file")
    if len(payload) > DRAFT_FILE_SYMBOL_MAX_BYTES:
        raise ValueError(
            "draft Python file exceeds the symbol-analysis byte limit"
        )


def _python_symbol_line(content: str, *, path: str, symbol: str) -> int:
    """Locate one uniquely named Python definition without exposing source."""

    if not path.endswith(".py"):
        raise ValueError("symbol-centered reads require a Python file")
    module: ast.Module | None = None
    try:
        module = ast.parse(content)
    except SyntaxError:
        # Raise only after the parser exception has left the active exception
        # context. SyntaxError.text may contain candidate source and must not
        # remain reachable through __context__ or __cause__.
        pass
    if module is None:
        raise ValueError("draft Python file could not be parsed")
    matches: list[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef] = []
    for node_count, node in enumerate(ast.walk(module), start=1):
        if node_count > DRAFT_FILE_SYMBOL_MAX_AST_NODES:
            raise ValueError(
                "draft Python file exceeds the symbol-analysis node limit"
            )
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and node.name == symbol
        ):
            matches.append(node)
    if not matches:
        raise FileNotFoundError("draft symbol does not exist in the file")
    if len(matches) != 1:
        raise ValueError("draft symbol is ambiguous in the file")
    return int(matches[0].lineno)


def _logical_line_spans(content: str) -> tuple[tuple[int, int], ...]:
    """Return logical line character spans, preserving universal newlines."""

    segments = content.splitlines(keepends=True)
    if not segments:
        return ((0, 0),)
    spans: list[tuple[int, int]] = []
    offset = 0
    for segment in segments:
        end = offset + len(segment)
        spans.append((offset, end))
        offset = end
    if segments[-1].endswith(_LINE_ENDINGS):
        spans.append((offset, offset))
    return tuple(spans)


def _line_centered_range(
    line_spans: tuple[tuple[int, int], ...],
    *,
    line: int,
    context_lines: int,
    max_chars: int,
) -> tuple[int, int]:
    """Select a bounded window that keeps the requested line in the result."""

    target_index = line - 1
    first_index = max(0, target_index - context_lines)
    last_index = min(len(line_spans) - 1, target_index + context_lines)
    window_start = line_spans[first_index][0]
    window_end = line_spans[last_index][1]
    if window_end - window_start <= max_chars:
        return window_start, window_end

    target_start, target_end = line_spans[target_index]
    target_chars = target_end - target_start
    if target_chars >= max_chars:
        return target_start, target_start + max_chars

    surrounding_chars = max_chars - target_chars
    start = max(window_start, target_start - surrounding_chars // 2)
    end = min(window_end, target_end + surrounding_chars - (target_start - start))
    if end - start < max_chars:
        start = max(window_start, end - max_chars)
    return start, end


def _line_at_offset(
    line_spans: tuple[tuple[int, int], ...],
    offset: int,
) -> int:
    """Map an arbitrary character offset to a stable 1-based logical line."""

    starts = tuple(start for start, _end in line_spans)
    bounded = min(max(offset, 0), line_spans[-1][1])
    return max(1, bisect_right(starts, bounded))


def write_draft_files(
    context: Any,
    arguments: dict[str, object],
    *,
    max_file_bytes: int = DRAFT_FILE_WRITE_MAX_BYTES,
    max_total_bytes: int = DRAFT_FILE_WRITE_MAX_TOTAL_BYTES,
) -> dict[str, object]:
    """Create or replace complete UTF-8 files with per-file atomic writes."""

    requests = _write_requests(
        arguments.get("files"),
        max_file_bytes=max_file_bytes,
        max_total_bytes=max_total_bytes,
    )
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
                    "draft file changed; reread before patching",
                    reason_code="digest_mismatch",
                    path=request.path,
                )
            content = _decode_utf8(payload, request.path)
            for replacement_index, replacement in enumerate(request.replacements):
                matches = content.count(replacement.old)
                if matches != 1:
                    raise DraftFileConflictError(
                        "draft replacement must match exactly once; read context before patching",
                        reason_code="replacement_cardinality_mismatch",
                        path=request.path,
                        replacement_index=replacement_index,
                        match_count=matches,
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


def read_complete_draft_file(
    context: Any,
    path: object,
    *,
    expected_sha256: object | None = None,
) -> dict[str, object]:
    """Read one complete UTF-8 draft file for another host-side tool."""

    normalized = _canonical_relative_path(path)
    if expected_sha256 is not None and (
        not isinstance(expected_sha256, str) or not _is_sha256(expected_sha256)
    ):
        raise ValueError("expected_sha256 must be an exact lowercase SHA-256 digest")
    root_fd = _open_draft_root(context)
    try:
        payload = _read_regular_file(root_fd, normalized)
    finally:
        os.close(root_fd)
    digest = _sha256(payload)
    if expected_sha256 is not None and digest != expected_sha256:
        raise DraftFileConflictError(
            f"draft file changed; reread before using: {normalized}"
        )
    return {
        "path": normalized,
        "bytes": len(payload),
        "sha256": digest,
        "content": _decode_utf8(payload, normalized),
    }


def _write_requests(
    value: object,
    *,
    max_file_bytes: int = DRAFT_FILE_WRITE_MAX_BYTES,
    max_total_bytes: int = DRAFT_FILE_WRITE_MAX_TOTAL_BYTES,
) -> list[_WriteRequest]:
    if (
        isinstance(max_file_bytes, bool)
        or not isinstance(max_file_bytes, int)
        or max_file_bytes < 1
        or max_file_bytes > DRAFT_FILE_MAX_BYTES
        or isinstance(max_total_bytes, bool)
        or not isinstance(max_total_bytes, int)
        or max_total_bytes < max_file_bytes
        or max_total_bytes > DRAFT_FILE_LIST_MAX_TOTAL_BYTES
    ):
        raise ValueError("draft write limits are invalid")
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
        if len(payload) > max_file_bytes:
            raise ValueError(
                f"draft file exceeds the {max_file_bytes}-byte write limit: {path}"
            )
        total_bytes += len(payload)
        if total_bytes > max_total_bytes:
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
        for replacement_index, raw_replacement in enumerate(raw_replacements):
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
                raise ValueError(
                    f"replacement[{replacement_index}] old and new must differ; "
                    "change new or remove that replacement"
                )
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


def _item_integer(
    item: dict[str, object],
    name: str,
    *,
    default: int,
    minimum: int,
    maximum: int | None = None,
) -> int:
    """Parse an item integer without treating an explicit null as omitted."""

    if name not in item:
        return default
    value = item[name]
    if value is None:
        raise ValueError(f"{name} has the wrong type")
    return _bounded_integer(
        value,
        default=default,
        minimum=minimum,
        maximum=maximum,
    )


__all__ = [
    "ABSENT_SHA256",
    "DRAFT_FILE_DELETE_MAX_ITEMS",
    "DRAFT_FILE_LIST_DEFAULT_LIMIT",
    "DRAFT_FILE_LIST_MAX_LIMIT",
    "DRAFT_FILE_MAX_BYTES",
    "DRAFT_FILE_PATH_MAX_CHARS",
    "DRAFT_FILE_PATCH_MAX_REPLACEMENTS",
    "DRAFT_FILE_PATCH_MAX_MATCH_COUNT",
    "DRAFT_FILE_PATCH_MAX_TOTAL_CHARS",
    "DRAFT_PATCH_CARDINALITY_RECOVERY",
    "DRAFT_PATCH_CONFLICT_REASON_CODES",
    "DRAFT_FILE_READ_DEFAULT_CONTEXT_LINES",
    "DRAFT_FILE_READ_DEFAULT_CHARS",
    "DRAFT_FILE_READ_MAX_CONTEXT_LINES",
    "DRAFT_FILE_READ_MAX_CHARS",
    "DRAFT_FILE_READ_MAX_ITEMS",
    "DRAFT_FILE_SYMBOL_MAX_AST_NODES",
    "DRAFT_FILE_SYMBOL_MAX_BYTES",
    "DRAFT_FILE_WRITE_MAX_BYTES",
    "DRAFT_FILE_WRITE_MAX_ITEMS",
    "DraftFileConflictError",
    "delete_draft_files",
    "list_draft_files",
    "patch_draft_files",
    "read_complete_draft_file",
    "read_draft_files",
    "write_draft_files",
]
