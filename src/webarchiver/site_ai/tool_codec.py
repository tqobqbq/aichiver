from __future__ import annotations

import copy
import errno
import hashlib
import json
import os
import re
import secrets
import stat
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from webarchiver.db.models import (
    Artifact,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    GetUrl,
)
from webarchiver.replay.render_interpretation import _decode_with_charset_detection
from webarchiver.site_ai.codec_governance import prepare_codec_template
from webarchiver.site_ai.codec_governance_meta import (
    _codec_record_fields,
    _contract_record_fields,
    _form_record_fields,
    _json_volatile_fields,
    _leading_oneof,
)
from webarchiver.site_ai.drift_hints import drift_hint
from webarchiver.site_ai.induction_groups import (
    _capture_instance_url,
    induction_capture_groups,
)
from webarchiver.site_ai.induction_state import (
    INDUCTION_STATE_PROFILE,
    evidence_sha256,
    write_induction_state,
)
from webarchiver.site_ai.path_safety import PathSafetyError, resolve_under
from webarchiver.site_ai.round_trip_evidence import round_trip_difference
from webarchiver.site_ai.round_trip_samples import is_html_content_type
from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.lex import tokenize
from webarchiver.site_ai.template_tree.markup_audit import (
    SHARED_MARKUP_PAGE_SIZE,
    audit_shared_markup_rows,
    row_markup_profile,
    shared_markup_candidate,
    shared_markup_candidate_page,
)
from webarchiver.site_ai.template_tree.plan import compile_codec_html
from webarchiver.site_ai.template_tree.record_addresses import (
    MAX_DUPLICATE_STORED_ADDRESS_TARGETS,
    MAX_REPORTED_DUPLICATE_ADDRESSES,
    StoredAddressCollisionError,
    validate_stored_record_addresses,
)
from webarchiver.site_ai.template_tree.relations import (
    resolve_identity_relation_scope,
    verify_exact_identity_relation,
)
from webarchiver.site_ai.template_tree.render import render
from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal
from webarchiver.site_ai.template_tree.tool import (
    assert_codec,
    induce_page_codec,
    merge_page_codecs,
    profile_codec_holes,
    render_codec_preview,
    scan_codec_relations,
)
from webarchiver.site_ai.tool_draft_files import (
    ABSENT_SHA256,
    DRAFT_FILE_MAX_BYTES,
    DRAFT_FILE_PATH_MAX_CHARS,
    DraftFileConflictError,
)
from webarchiver.site_ai.tool_queries_support import (
    _bounded_int,
    _required_int,
    _required_text,
)

_MAX_CAPTURE_IDS = 30
_MAX_PROFILE_FIELDS = 12
_COMPACT_PROFILE_PAGE_SIZE = min(6, SHARED_MARKUP_PAGE_SIZE)
_COMPACT_PROFILE_ALERT_LIMIT = 6
_COMPACT_EDIT_TARGET_LIMIT = 128
_COMPACT_EMBEDDED_PREFIX_LIMIT = 48
_COMPACT_RELATION_PAGE_SIZE = 12
_COMPACT_RELATION_MAX_PAGE_SIZE = 40
_COMPACT_VALIDATION_FIELD_LIMIT = 16
_FOCUSED_SEMANTIC_REPAIR_TARGET_LIMIT = 32
_COMPACT_LIVE_CONTRACT_FIELD_LIMIT = 64
_COMPACT_LIVE_CONTRACT_FIELD_BYTES = 4_096
_COMPACT_INDUCTION_CANDIDATE_LIMIT = 8
_COMPACT_INDUCTION_DECISION_LIMIT = 4
_COMPACT_INDUCTION_FORM_LIMIT = 12
_COMPACT_INDUCTION_VARIANT_LIMIT = 3
_FOCUSED_SAMPLE_TEXT_LIMIT = 280
_FOCUSED_MARKUP_SAMPLE_LIMIT = 360
_TEXT_LIMIT = 160
_EDIT_CODEC_ACTION_LIMIT = 64
_EDIT_EMBEDDED_PREFIX_LIMIT = 16
_EDIT_EMBEDDED_PREFIX_CHARS = 256
_MERGE_CODEC_FORM_LIMIT = 8
_MERGE_CODEC_ARGUMENT_KEYS = frozenset(
    {"forms", "output_path", "expected_sha256"}
)
_LOWER_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_SAFE_FORM_NAME_RE = re.compile(r"[A-Za-z0-9_.-]+")
_NUMBERED_CODEC_PATH_RE = re.compile(
    r"(?:0|[1-9][0-9]{0,3})[.]codec[.]html"
)
_HOLDOUT_UUID_PATH_SEGMENT_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)
_EDIT_CODEC_CONTRACT_KEYS = frozenset(
    {
        "record_schema",
        "record_identity",
        "semantic_policy",
        "record_asserts",
        "runtime_enrichment",
        "runtime_asserts",
        "failure_policy",
        "defaults",
        "volatiles",
    }
)
_EDIT_CODEC_ARGUMENT_KEYS = frozenset(
    {
        "codec_path",
        "page_type",
        "url_patterns",
        "contract",
        "field_actions",
        "equal_relations",
        "capture_ids",
    }
)


def _induce_page_codec(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    detail = _detail(arguments)
    output = _induction_output(context, arguments)
    phase = str(getattr(context, "phase", "") or "").strip().lower()
    if output is None and phase == "build":
        raise ValueError(
            "output_path is required during autonomous authoring; write the "
            "complete codec atomically and use the bounded returned summary"
        )
    if output is None and "detail" not in arguments:
        detail = "full"
    if detail == "compact" and output is None:
        raise ValueError(
            "compact induction requires output_path; use detail=full for inline codec"
        )
    try:
        capture_ids = _capture_ids(arguments.get("capture_ids"), minimum=2)
        limit = _bounded_int(
            arguments.get("limit"),
            default=len(capture_ids) if capture_ids is not None else 10,
            minimum=2,
            maximum=_MAX_CAPTURE_IDS,
        )
        samples = _selected_html_samples(context, limit, capture_ids)
        if len(samples) < 2:
            return {
                "status": "insufficient_samples",
                "sample_count": len(samples),
                "capture_ids_used": _sample_capture_ids(samples),
                "reason": "need_at_least_two_html_captures",
                "next_action": (
                    "collect at least two different successful HTML captures from one same-structure "
                    "route/DOM group"
                ),
            }
        structure_groups = induction_capture_groups(samples)
        if (
            len(structure_groups) != 1
            or not bool(structure_groups[0].get("ready_for_induction"))
        ):
            return _mixed_induction_groups_result(
                capture_ids_requested=capture_ids,
                samples=samples,
                groups=structure_groups,
            )
        result = induce_page_codec(samples)
        result = {
            **result,
            "capture_ids_used": _sample_capture_ids(samples),
            "structure_group_id": structure_groups[0]["group_id"],
            "evidence_quality": structure_groups[0]["evidence_quality"],
            "distinct_url_count": structure_groups[0]["distinct_url_count"],
            "detail": detail,
        }
        if structure_groups[0].get("evidence_quality") == "temporal_only":
            result["evidence_warning"] = (
                "selected captures repeat one normalized URL; temporal duplicates can leave "
                "page-instance values frozen as literals"
            )
            result["next_action"] = (
                "before final validation, fetch and induce with a different URL instance from "
                "this same route/DOM group; prefer the returned recommended_capture_ids"
            )
        codec_html = result.get("codec_html")
        if isinstance(codec_html, str):
            result.update(_codec_reference(codec_html, source="induced"))
        if output is not None and result.get("status") == "ok":
            if not (isinstance(codec_html, str) and codec_html):
                raise RuntimeError("successful induction did not produce codec_html")
            root_fd, relative, relative_text, overwrite = output
            _atomic_write_codec(root_fd, relative, codec_html, overwrite=overwrite)
            _replace_codec_induction_evidence(
                context,
                relative_text,
                (_induction_evidence_group(samples, structure_groups[0]),),
            )
            result.pop("codec_html", None)
            result.update(
                {
                    "codec_source": "written",
                    "codec_path": relative_text,
                }
            )
        return (
            _compact_induction_result(result)
            if result["detail"] == "compact"
            else result
        )
    finally:
        if output is not None:
            os.close(output[0])


def _induction_output(
    context: Any, arguments: dict[str, object]
) -> tuple[int, Path, str, bool] | None:
    raw_output = arguments.get("output_path")
    if raw_output is None:
        if "overwrite" in arguments:
            raise ValueError("overwrite requires output_path")
        return None
    if str(getattr(context, "phase", "") or "").strip().lower() != "build":
        raise ValueError("output_path requires an active build draft")
    root_value = getattr(context, "package_path", None)
    if not isinstance(root_value, str) or not root_value.strip():
        raise ValueError("output_path requires an active build draft")

    relative = Path(_required_text(raw_output, "output_path"))
    if relative.is_absolute():
        raise ValueError("output_path must be relative to the active build draft")
    if ".." in relative.parts:
        raise ValueError("output_path must not contain '..'")
    if not relative.name.endswith(".codec.html"):
        raise ValueError("output_path must name a .codec.html file")
    overwrite = arguments.get("overwrite", False)
    if not isinstance(overwrite, bool):
        raise ValueError("overwrite must be a boolean")

    draft = Path(root_value).expanduser()
    if draft.is_symlink():
        raise PathSafetyError("active write draft must not be a symlink")
    if not draft.is_dir():
        raise FileNotFoundError("active write draft is not a directory")
    try:
        root_fd = os.open(
            draft,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
        )
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
            raise PathSafetyError("active write draft changed or is not safe") from exc
        raise
    try:
        parent_fd = _open_output_parent(root_fd, relative)
        try:
            _validate_output_target(
                parent_fd, relative.name, relative.as_posix(), overwrite=overwrite
            )
        finally:
            os.close(parent_fd)
    except Exception:
        os.close(root_fd)
        raise
    return root_fd, relative, relative.as_posix(), overwrite


def _atomic_write_codec(
    root_fd: int,
    relative: Path,
    codec_html: str,
    *,
    overwrite: bool,
    expected_sha256: str | None = None,
    source_digests: tuple[tuple[Path, str], ...] = (),
) -> None:
    payload = codec_html.encode("utf-8")
    if expected_sha256 is not None:
        _validate_expected_codec_digest(expected_sha256)
        if (expected_sha256 == ABSENT_SHA256) == overwrite:
            raise ValueError("codec overwrite mode does not match expected_sha256")
    parent_fd = _open_output_parent(root_fd, relative)
    temporary = ""
    try:
        if expected_sha256 is None:
            _validate_output_target(
                parent_fd, relative.name, relative.as_posix(), overwrite=overwrite
            )
        else:
            _check_expected_codec_digest(
                parent_fd,
                relative.name,
                relative.as_posix(),
                expected_sha256,
            )
        fd, temporary = _create_codec_temp(parent_fd, relative.name)
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fchmod(handle.fileno(), 0o644)
            os.fsync(handle.fileno())
        for source_path, source_digest in source_digests:
            current = _read_draft_codec_bytes(root_fd, source_path)
            if hashlib.sha256(current).hexdigest() != source_digest:
                raise DraftFileConflictError(
                    "draft codec changed; reread before merging: "
                    f"{source_path.as_posix()}"
                )
        if expected_sha256 is not None:
            _check_expected_codec_digest(
                parent_fd,
                relative.name,
                relative.as_posix(),
                expected_sha256,
            )
        if overwrite:
            os.replace(
                temporary,
                relative.name,
                src_dir_fd=parent_fd,
                dst_dir_fd=parent_fd,
            )
        else:
            try:
                os.link(
                    temporary,
                    relative.name,
                    src_dir_fd=parent_fd,
                    dst_dir_fd=parent_fd,
                    follow_symlinks=False,
                )
            except FileExistsError as exc:
                if expected_sha256 is not None:
                    raise DraftFileConflictError(
                        "draft codec changed; reread before writing: "
                        f"{relative.as_posix()}"
                    ) from exc
                raise FileExistsError(
                    f"refusing to overwrite existing codec: {relative.as_posix()}"
                ) from exc
            os.unlink(temporary, dir_fd=parent_fd)
        temporary = ""
        os.fsync(parent_fd)
    finally:
        if temporary:
            try:
                os.unlink(temporary, dir_fd=parent_fd)
            except FileNotFoundError:
                pass
        os.close(parent_fd)


def _validate_expected_codec_digest(value: object) -> str:
    if not isinstance(value, str) or not (
        value == ABSENT_SHA256 or _LOWER_SHA256_RE.fullmatch(value)
    ):
        raise ValueError(
            "expected_sha256 must be 'absent' or an exact lowercase SHA-256 digest"
        )
    return value


def _check_expected_codec_digest(
    parent_fd: int,
    name: str,
    relative: str,
    expected_sha256: str,
) -> None:
    try:
        payload = _read_codec_leaf_bytes(parent_fd, name, relative)
    except FileNotFoundError:
        if expected_sha256 == ABSENT_SHA256:
            return
        raise DraftFileConflictError(
            f"draft codec changed; reread before writing: {relative}"
        ) from None
    if expected_sha256 == ABSENT_SHA256:
        raise DraftFileConflictError(
            f"draft codec already exists; reread before writing: {relative}"
        )
    if hashlib.sha256(payload).hexdigest() != expected_sha256:
        raise DraftFileConflictError(
            f"draft codec changed; reread before writing: {relative}"
        )


def _open_output_parent(root_fd: int, relative: Path) -> int:
    current_fd = os.dup(root_fd)
    walked = Path()
    try:
        for part in relative.parent.parts:
            if part in {"", "."}:
                continue
            walked /= part
            try:
                info = os.stat(part, dir_fd=current_fd, follow_symlinks=False)
            except FileNotFoundError as exc:
                raise FileNotFoundError(
                    f"output_path parent does not exist: {walked.as_posix()}"
                ) from exc
            if stat.S_ISLNK(info.st_mode):
                raise PathSafetyError(
                    f"output_path parent contains a symlink: {walked.as_posix()}"
                )
            if not stat.S_ISDIR(info.st_mode):
                raise NotADirectoryError(
                    f"output_path parent is not a directory: {walked.as_posix()}"
                )
            try:
                next_fd = os.open(
                    part,
                    os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                    dir_fd=current_fd,
                )
            except OSError as exc:
                if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
                    raise PathSafetyError(
                        f"output_path parent changed or is not safe: {walked.as_posix()}"
                    ) from exc
                raise
            os.close(current_fd)
            current_fd = next_fd
        return current_fd
    except Exception:
        os.close(current_fd)
        raise


def _read_draft_codec_bytes(root_fd: int, relative: Path) -> bytes:
    parent_fd = _open_output_parent(root_fd, relative)
    try:
        return _read_codec_leaf_bytes(
            parent_fd,
            relative.name,
            relative.as_posix(),
        )
    finally:
        os.close(parent_fd)


def _read_codec_leaf_bytes(parent_fd: int, name: str, relative: str) -> bytes:
    try:
        fd = os.open(
            name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
            dir_fd=parent_fd,
        )
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise PathSafetyError(
                f"draft codec must not be a symlink: {relative}"
            ) from exc
        if exc.errno == errno.ENOENT:
            raise FileNotFoundError(
                f"draft codec does not exist: {relative}"
            ) from exc
        raise
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise PathSafetyError(
                f"draft codec must be a regular file: {relative}"
            )
        if info.st_size > DRAFT_FILE_MAX_BYTES:
            raise ValueError(
                f"draft codec exceeds the {DRAFT_FILE_MAX_BYTES}-byte limit: "
                f"{relative}"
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
                f"draft codec exceeds the {DRAFT_FILE_MAX_BYTES}-byte limit: "
                f"{relative}"
            )
        return payload
    finally:
        os.close(fd)


def _validate_output_target(
    parent_fd: int, name: str, relative: str, *, overwrite: bool
) -> None:
    try:
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode):
        raise PathSafetyError(f"output_path must not be a symlink: {relative}")
    if not stat.S_ISREG(info.st_mode):
        raise IsADirectoryError(f"output_path is not a file: {relative}")
    if not overwrite:
        raise FileExistsError(f"refusing to overwrite existing codec: {relative}")


def _create_codec_temp(parent_fd: int, target_name: str) -> tuple[int, str]:
    for _attempt in range(32):
        name = f".{target_name}.{secrets.token_hex(8)}"
        try:
            fd = os.open(
                name,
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
        return fd, name
    raise FileExistsError("could not allocate a temporary codec file")


def _assert_codec(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    capture_id = _required_int(arguments.get("capture_id"), "capture_id")
    codec_html = _required_text(arguments.get("codec_html"), "codec_html")
    target = _capture_html(context, capture_id)
    if target is None:
        return {"status": "not_found", "capture_id": capture_id}
    return assert_codec(codec_html, target)


def _canonicalize_codec(
    context: Any, arguments: dict[str, object]
) -> dict[str, object]:
    """Atomically replace one draft codec with its parser's canonical text.

    This is deliberately narrower than a generic file writer: it accepts only
    an existing regular ``.codec.html`` file inside the active write draft,
    parses before writing, and reuses the no-symlink descriptor walk used by
    induction.  The caller still runs ``validate_codec`` afterwards because
    canonical spelling alone says nothing about extraction quality.
    """

    raw_path = _required_text(arguments.get("codec_path"), "codec_path")
    output = _induction_output(
        context,
        {"output_path": raw_path, "overwrite": True},
    )
    if output is None:  # pragma: no cover - the required path makes this impossible
        raise RuntimeError("canonicalize_codec did not resolve an output")
    root_fd, relative, relative_text, _overwrite = output
    try:
        parent_fd = _open_output_parent(root_fd, relative)
        try:
            fd = os.open(
                relative.name,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
                dir_fd=parent_fd,
            )
            with os.fdopen(fd, "rb") as handle:
                before_bytes = handle.read()
        finally:
            os.close(parent_fd)
        before = before_bytes.decode("utf-8")
        after = to_codec_html(from_codec_html(before))
        fixed_point = to_codec_html(from_codec_html(after)) == after
        if not fixed_point:
            raise ValueError(
                "canonicalize_codec result is not a codec fixed point"
            )
        changed = after != before
        if changed:
            _atomic_write_codec(root_fd, relative, after, overwrite=True)
        return {
            "status": "ok",
            "codec_path": relative_text,
            "changed": changed,
            "before_sha256": hashlib.sha256(before_bytes).hexdigest(),
            "after_sha256": hashlib.sha256(after.encode("utf-8")).hexdigest(),
            "before_chars": len(before),
            "after_chars": len(after),
            "text_fixed_point": fixed_point,
            "next_tool": "validate_codec",
        }
    finally:
        os.close(root_fd)


def _edit_codec_contract(
    context: Any, arguments: dict[str, object]
) -> dict[str, object]:
    """Apply structured, verified edits to one draft codec atomically.

    This is intentionally narrower than a file editor.  It gives the agent a
    stable way to change semantic metadata and hole visibility without
    hand-editing the large serialized HTML/JSON artifact.
    """

    unknown_arguments = sorted(set(arguments) - _EDIT_CODEC_ARGUMENT_KEYS)
    if unknown_arguments:
        raise ValueError(
            f"edit_codec_contract contains unsupported arguments: {unknown_arguments}"
        )

    raw_path = _required_text(arguments.get("codec_path"), "codec_path")
    actions = arguments.get("field_actions", [])
    if not isinstance(actions, list):
        raise ValueError("field_actions must be a list")
    raw_relations = arguments.get("equal_relations", [])
    if not isinstance(raw_relations, list):
        raise ValueError("equal_relations must be a list")
    contract_patch = arguments.get("contract")
    if contract_patch is not None and not isinstance(contract_patch, dict):
        raise ValueError("contract must be an object")
    explicit_edit = (
        "page_type" in arguments
        or "url_patterns" in arguments
        or bool(actions)
        or bool(raw_relations)
        or bool(contract_patch)
    )
    if not explicit_edit:
        raise ValueError(
            "edit_codec_contract requires at least one explicit contract, field, page_type, or url_patterns edit"
        )
    if not raw_path.endswith(".codec.html"):
        raise ValueError("codec_path must name a .codec.html file")
    codec_html, reference = _codec_source(context, {"codec_path": raw_path})
    template = from_codec_html(codec_html)
    if len(actions) > _EDIT_CODEC_ACTION_LIMIT:
        raise ValueError(
            f"field_actions exceeds the {_EDIT_CODEC_ACTION_LIMIT}-action limit; group only verified edits"
        )

    applied: list[dict[str, object]] = []
    for raw_action in actions:
        if not isinstance(raw_action, dict):
            raise ValueError("each field_actions item must be an object")
        action = str(raw_action.get("action") or "").strip().lower()
        if action not in {
            "rename",
            "opaque",
            "unopaque",
            "noextract",
            "volatile",
            "derive_identity",
            "assert_scope",
            "project_embedded",
        }:
            raise ValueError(
                "field action must be one of rename, opaque, unopaque, noextract, "
                "volatile, derive_identity, assert_scope, project_embedded"
            )
        action_extras = {
            "rename": {"new_field"},
            "derive_identity": {"source_field"},
            "assert_scope": {"assert_depth"},
            "project_embedded": {"mode", "path_prefixes"},
        }.get(action, set())
        unknown_action_keys = sorted(
            set(raw_action) - {"action", "field", *action_extras}
        )
        if unknown_action_keys:
            raise ValueError(
                f"{action} contains unsupported properties: {unknown_action_keys}"
            )
        requested = _required_text(raw_action.get("field"), "field_actions.field")
        paths = _codec_hole_paths(template)
        path, hole = _resolve_codec_hole(paths, requested)
        old_field = hole.field
        if action == "rename" and hole.kind == "scope":
            raise ValueError(
                "rename cannot target a scope because codec scope fields are not encoded"
            )
        if action in {"opaque", "unopaque", "volatile"} and hole.kind != "var":
            raise ValueError(
                f"{action} requires an encodable leaf hole; use assert_scope/noextract for scopes"
            )
        if action == "rename":
            new_field = _required_text(
                raw_action.get("new_field"), "field_actions.new_field"
            )
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", new_field):
                raise ValueError("new_field must be a marker-safe [A-Za-z0-9_.-] token")
            if new_field == old_field:
                raise ValueError("new_field must differ from the existing field")
            if any(
                candidate is not hole and candidate.field == new_field
                for candidate in template.walk_holes()
            ):
                raise ValueError(
                    f"new_field {new_field!r} already names another codec hole"
                )
            matching_holes = [
                candidate
                for candidate in template.walk_holes()
                if candidate.field == old_field
            ]
            if len(matching_holes) == 1:
                _replace_codec_field_references(template, old_field, new_field)
            else:
                # An exact path deliberately selects one occurrence of a
                # repeated nested field.  Global metadata references cannot
                # distinguish those occurrences, so leave them on the still-
                # existing old field and rename only the selected hole.
                hole.field = new_field
            applied.append({"action": action, "path": path, "old_field": old_field, "new_field": new_field})
        elif action == "opaque":
            scoped_dependents: list[tuple[str, Any]] = []
            for dependent_path, dependent in _codec_hole_paths(template).items():
                if (
                    dependent is hole
                    or not isinstance(dependent.derive, list)
                    or len(dependent.derive) != 2
                    or dependent.derive[0] != "identity"
                    or not isinstance(dependent.derive[1], dict)
                    or dependent.derive[1].get("field") != old_field
                ):
                    continue
                try:
                    resolve_identity_relation_scope(
                        template,
                        hole,
                        dependent,
                        target_must_be_stored=False,
                    )
                except ValueError:
                    continue
                scoped_dependents.append((dependent_path, dependent))
            hole.opaque = True
            hole.default = False
            hole.volatile = False
            hole.derive = None
            applied.append({"action": action, "path": path, "field": old_field})
            # An identity-derived copy carries the same value as its source:
            # confirmed-boilerplate source means the copy is boilerplate too.
            # Cascade so opaque never strands a dangling derive reference.
            for dependent_path, dependent in scoped_dependents:
                dependent.opaque = True
                dependent.default = False
                dependent.volatile = False
                dependent.derive = None
                applied.append(
                    {
                        "action": "opaque",
                        "path": dependent_path,
                        "field": dependent.field,
                        "cascaded_from": old_field,
                    }
                )
        elif action == "unopaque":
            # Anti-overmask remedy: restore assertion/extraction on a hole
            # previously hidden behind opaque so validation sees real data.
            hole.opaque = False
            applied.append({"action": action, "path": path, "field": old_field})
        elif action == "assert_scope":
            depth = str(raw_action.get("assert_depth") or "").strip().lower()
            if depth not in {"deep", "structure", "self", "none"}:
                raise ValueError(
                    "field_actions.assert_depth must be one of deep, structure, self, none"
                )
            if hole.kind != "scope":
                raise ValueError(
                    f"field {requested!r} is not a scope (kind={hole.kind!r}); assert_scope requires a path from edit_target_summary.scope_paths"
                )
            old_depth = hole.assert_depth
            hole.assert_depth = depth
            if depth in {"deep", "structure"}:
                hole.extract = True
            applied.append(
                {
                    "action": action,
                    "path": path,
                    "field": old_field,
                    "old_assert_depth": old_depth,
                    "assert_depth": depth,
                }
            )
        elif action == "noextract":
            if hole.kind != "scope":
                raise ValueError(
                    f"field {requested!r} is not a scope (kind={hole.kind!r}); noextract requires a bounded path from edit_target_summary.scope_paths"
                )
            hole.extract = False
            applied.append({"action": action, "path": path, "field": old_field})
        elif action == "volatile":
            hole.volatile = True
            hole.default = False
            hole.opaque = False
            hole.derive = None
            applied.append({"action": action, "path": path, "field": old_field})
        elif action == "project_embedded":
            if any(
                candidate is not hole
                and candidate.embedded_align is hole.embedded_align
                and hole.embedded_align is not None
                for candidate in template.walk_holes()
            ):
                raise ValueError(
                    "project_embedded requires a unique encodable carrier path; "
                    "rename a repeated exact-path carrier first"
                )
            projection = _edit_embedded_projection(
                template,
                hole,
                mode=raw_action.get("mode"),
                raw_prefixes=raw_action.get("path_prefixes"),
            )
            applied.append(
                {
                    "action": action,
                    "path": path,
                    "field": old_field,
                    **projection,
                }
            )
        else:  # derive_identity
            source = _required_text(
                raw_action.get("source_field"),
                "field_actions.source_field",
            )
            _source_path, source_hole = _resolve_codec_hole(paths, source)
            source_field = source_hole.field
            if source_field == old_field:
                raise ValueError("derive_identity source_field must differ from field")
            resolve_identity_relation_scope(template, source_hole, hole)
            hole.derive = ["identity", {"field": source_field}]
            hole.opaque = False
            hole.default = False
            hole.volatile = False
            applied.append(
                {
                    "action": action,
                    "path": path,
                    "field": old_field,
                    "source_field": source_field,
                }
            )

    if raw_relations not in (None, []):
        if len(raw_relations) > _EDIT_CODEC_ACTION_LIMIT:
            raise ValueError(
                f"equal_relations exceeds the {_EDIT_CODEC_ACTION_LIMIT}-relation limit"
            )
        capture_ids = _capture_ids(arguments.get("capture_ids"), minimum=2)
        if capture_ids is None:
            raise ValueError("equal_relations requires capture_ids")
        samples = _selected_html_samples(
            context,
            len(capture_ids),
            capture_ids,
        )
        if len(samples) != len(capture_ids):
            raise ValueError("equal_relations requires every requested capture_id")
        sample_html = [str(sample.get("html") or "") for sample in samples]
        plan = compile_codec_html(to_codec_html(template), cache=False)
        extraction_results = [assert_extract(plan, html) for html in sample_html]
        for capture_id, result in zip(capture_ids, extraction_results):
            if result.status != "ok":
                raise ValueError(
                    f"equal_relations requires a clean extraction for capture {capture_id}"
                )
        extracted_rows = [result.extracted for result in extraction_results]
        for raw_relation in raw_relations:
            if not isinstance(raw_relation, dict):
                raise ValueError("each equal_relations item must be an object")
            source = _required_text(raw_relation.get("source_field"), "equal_relations.source_field")
            target = _required_text(raw_relation.get("target_field"), "equal_relations.target_field")
            paths = _codec_hole_paths(template)
            _source_path, source_hole = _resolve_codec_hole(paths, source)
            target_path, target_hole = _resolve_codec_hole(paths, target)
            source_field = source_hole.field
            target_field = target_hole.field
            if source_field == target_field:
                raise ValueError("equal relation fields must differ")
            relation = resolve_identity_relation_scope(
                template,
                source_hole,
                target_hole,
            )
            verify_exact_identity_relation(
                relation,
                extracted_rows,
                capture_ids,
            )
            target_hole.derive = ["identity", {"field": source_field}]
            target_hole.opaque = False
            target_hole.default = False
            target_hole.volatile = False
            applied.append(
                {
                    "action": "derive_identity",
                    "path": target_path,
                    "field": target_hole.field,
                    "source_field": source_field,
                    "verified_capture_ids": list(capture_ids),
                }
            )
        verified_plan = compile_codec_html(to_codec_html(template), cache=False)
        for capture_id, html in zip(capture_ids, sample_html):
            if assert_extract(verified_plan, html).status != "ok":
                raise ValueError(
                    "equal_relations produced a codec that does not cleanly "
                    f"extract capture {capture_id}"
                )

    if "page_type" in arguments:
        page_type = _required_text(arguments.get("page_type"), "page_type")
        template.page_type = page_type
    if "url_patterns" in arguments:
        raw_patterns = arguments.get("url_patterns")
        if not isinstance(raw_patterns, list) or not all(
            isinstance(item, str) and item.strip() for item in raw_patterns
        ):
            raise ValueError("url_patterns must be a list of non-empty strings")
        template.url_patterns = tuple(str(item) for item in raw_patterns)

    if contract_patch is not None:
        unknown = sorted(set(contract_patch) - _EDIT_CODEC_CONTRACT_KEYS)
        if unknown:
            raise ValueError(f"contract contains unsupported keys: {unknown}")
        for key, value in contract_patch.items():
            if not isinstance(value, (dict, list)):
                raise ValueError(f"contract.{key} must be an object or list")
            template.meta[key] = value

    _prune_dangling_derive_rules(template)
    after = to_codec_html(template)
    reparsed = from_codec_html(after)
    if to_codec_html(reparsed) != after:
        raise ValueError("edit_codec_contract result is not a codec fixed point")
    # Governance completion is a validation view, not authored codec state.
    # In particular, embedded JSON carriers can project thousands of fields;
    # materializing the derived record schema and semantic policy on every
    # small edit duplicates those paths in the draft.  Validate a detached
    # completed view while persisting only the explicit contract/hole edits.
    prepared = prepare_codec_template(
        copy.deepcopy(reparsed),
        apex_hostname=str(getattr(context, "apex_hostname", "") or "") or None,
    )
    output = _induction_output(
        context,
        {"output_path": raw_path, "overwrite": True},
    )
    if output is None:  # pragma: no cover
        raise RuntimeError("edit_codec_contract did not resolve an output")
    root_fd, relative, relative_text, _overwrite = output
    try:
        changed = after != codec_html
        if changed:
            _atomic_write_codec(root_fd, relative, after, overwrite=True)
    finally:
        os.close(root_fd)
    return {
        **reference,
        "status": "ok",
        "changed": changed,
        "codec_path": relative_text,
        "after_sha256": hashlib.sha256(after.encode("utf-8")).hexdigest(),
        "after_chars": len(after),
        "page_type": prepared.page_type,
        "applied": applied,
        "contract_fields": sorted(
            key
            for key in prepared.meta
            if key in _EDIT_CODEC_CONTRACT_KEYS
        ),
        "next_tool": "validate_codec",
    }


def _prune_dangling_derive_rules(template: Any) -> None:
    """Drop meta.derives rules whose hole no longer derives (opaque cascade)."""
    meta = template.meta if isinstance(template.meta, dict) else None
    rules = meta.get("derives") if meta else None
    if not isinstance(rules, dict):
        return
    derived_fields = {
        hole.field for hole in template.walk_holes() if hole.derive is not None
    }
    for target in [key for key in rules if key not in derived_fields]:
        rules.pop(target)
    if not rules:
        meta.pop("derives", None)


def _edit_embedded_projection(
    template: Any,
    hole: Any,
    *,
    mode: object,
    raw_prefixes: object,
) -> dict[str, object]:
    """Keep or ignore selected embedded-JSON branches as one atomic edit."""

    projection_mode = str(mode or "").strip().lower()
    if projection_mode not in {"retain", "ignore"}:
        raise ValueError(
            "project_embedded mode must be one of retain, ignore"
        )
    if not isinstance(raw_prefixes, list) or not raw_prefixes:
        raise ValueError(
            "project_embedded path_prefixes must be a non-empty list"
        )
    if len(raw_prefixes) > _EDIT_EMBEDDED_PREFIX_LIMIT:
        raise ValueError(
            "project_embedded path_prefixes exceeds the "
            f"{_EDIT_EMBEDDED_PREFIX_LIMIT}-prefix limit"
        )
    prefixes: list[str] = []
    for raw_prefix in raw_prefixes:
        if not isinstance(raw_prefix, str):
            raise ValueError(
                "project_embedded path_prefixes must contain strings"
            )
        prefix = raw_prefix.strip()
        if prefix.startswith("$."):
            prefix = prefix[2:]
        elif prefix.startswith("$"):
            prefix = prefix[1:].lstrip(".")
        if (
            not prefix
            or len(prefix) > _EDIT_EMBEDDED_PREFIX_CHARS
            or "\x00" in prefix
            or prefix.endswith((".", "[", "~"))
        ):
            raise ValueError(
                "project_embedded path_prefixes must contain bounded JSON path prefixes"
            )
        if prefix not in prefixes:
            prefixes.append(prefix)

    align = hole.embedded_align
    if (
        hole.kind != "var"
        or hole.content_kind != "rich_html"
        or not hole.embedded
        or not isinstance(align, dict)
    ):
        raise ValueError(
            "project_embedded requires a rich-html var embedded JSON carrier with an alignment plan"
        )
    data_paths = [str(path) for path in align.get("data_paths", ()) or ()]
    constants = (
        dict(align.get("constant"))
        if isinstance(align.get("constant"), dict)
        else {}
    )
    decode_paths = [str(path) for path in align.get("decode", ()) or ()]
    path_fields = (
        dict(align.get("path_fields"))
        if isinstance(align.get("path_fields"), dict)
        else {}
    )
    string_parts = (
        dict(align.get("string_parts"))
        if isinstance(align.get("string_parts"), dict)
        else {}
    )
    volatile_paths = (
        dict(align.get("volatile_paths"))
        if isinstance(align.get("volatile_paths"), dict)
        else {}
    )
    aligned_paths = {
        *data_paths,
        *constants,
        *decode_paths,
        *(str(path) for path in path_fields),
        *(str(path) for path in string_parts),
        *(str(path) for path in volatile_paths),
    }
    matched_paths = {
        path
        for path in aligned_paths
        if any(_embedded_path_has_prefix(path, prefix) for prefix in prefixes)
    }
    if not matched_paths:
        raise ValueError(
            "project_embedded path_prefixes did not match any aligned JSON path"
        )

    before_fields = _embedded_projection_record_fields(hole)
    before_volatile_fields = {
        str(field) for field in volatile_paths.values() if str(field).strip()
    }

    def keep(path: str) -> bool:
        matched = any(
            _embedded_path_has_prefix(path, prefix) for prefix in prefixes
        )
        return matched if projection_mode == "retain" else not matched

    kept_data_paths = [path for path in data_paths if keep(path)]
    kept_constants = {
        path: value for path, value in constants.items() if keep(str(path))
    }
    kept_volatile_paths = {
        path: field
        for path, field in volatile_paths.items()
        if keep(str(path))
    }
    kept_leaf_paths = {
        *kept_data_paths,
        *(str(path) for path in kept_constants),
        *(str(path) for path in kept_volatile_paths),
    }
    if not kept_leaf_paths:
        raise ValueError(
            "project_embedded would remove every aligned JSON leaf; use opaque "
            "for an intentionally ignored whole carrier"
        )
    kept_decode_paths = [
        path
        for path in decode_paths
        if any(
            leaf == path or leaf.startswith(path + "~")
            for leaf in kept_leaf_paths
        )
    ]
    kept_data_set = set(kept_data_paths)
    kept_path_fields = {
        path: field
        for path, field in path_fields.items()
        if str(path) in kept_data_set
    }
    kept_string_parts = {
        path: spec
        for path, spec in string_parts.items()
        if str(path) in kept_data_set
    }

    align["data_paths"] = kept_data_paths
    align["constant"] = kept_constants
    align["decode"] = kept_decode_paths
    if path_fields or "path_fields" in align:
        align["path_fields"] = kept_path_fields
    if string_parts or "string_parts" in align:
        align["string_parts"] = kept_string_parts
    if volatile_paths or "volatile_paths" in align:
        align["volatile_paths"] = kept_volatile_paths
    after_fields = _embedded_projection_record_fields(hole)
    removed_fields = before_fields - after_fields
    removed_volatile_fields = before_volatile_fields - {
        str(field)
        for field in kept_volatile_paths.values()
        if str(field).strip()
    }
    _prune_removed_projection_contract_fields(
        template,
        target_hole=hole,
        removed_fields=removed_fields,
        removed_volatile_fields=removed_volatile_fields,
    )
    return {
        "mode": projection_mode,
        "path_prefixes": prefixes,
        "before": {
            "data_paths": len(data_paths),
            "constant_paths": len(constants),
            "decode_paths": len(decode_paths),
            "volatile_paths": len(volatile_paths),
        },
        "after": {
            "data_paths": len(kept_data_paths),
            "constant_paths": len(kept_constants),
            "decode_paths": len(kept_decode_paths),
            "volatile_paths": len(kept_volatile_paths),
        },
        "removed_record_field_count": len(removed_fields),
    }


def _embedded_path_has_prefix(path: str, prefix: str) -> bool:
    if path == prefix:
        return True
    if not path.startswith(prefix):
        return False
    suffix = path[len(prefix) : len(prefix) + 1]
    return suffix in {".", "[", "~"}


def _embedded_projection_record_fields(hole: Any) -> set[str]:
    align = hole.embedded_align if isinstance(hole.embedded_align, dict) else {}
    path_fields = (
        align.get("path_fields")
        if isinstance(align.get("path_fields"), dict)
        else {}
    )
    string_parts = (
        align.get("string_parts")
        if isinstance(align.get("string_parts"), dict)
        else {}
    )
    fields: set[str] = set()
    for raw_path in align.get("data_paths", ()) or ():
        path = str(raw_path)
        spec = string_parts.get(path)
        if isinstance(spec, dict):
            for chunk in spec.get("chunks", ()) or ():
                if isinstance(chunk, dict) and chunk.get("field"):
                    fields.add(str(chunk["field"]))
        else:
            fields.add(str(path_fields.get(path) or f"{hole.field}.{path}"))
    return fields


def _prune_removed_projection_contract_fields(
    template: Any,
    *,
    target_hole: Any,
    removed_fields: set[str],
    removed_volatile_fields: set[str],
) -> None:
    meta = template.meta if isinstance(template.meta, dict) else {}
    schema = meta.get("record_schema")
    schema_scope = _projection_contract_scope(template, target_hole)

    def prune_schema(value: object, still_available: set[str]) -> None:
        if not isinstance(value, dict):
            return
        optional = value.get("optional_fields")
        if isinstance(optional, list):
            value["optional_fields"] = [
                field
                for field in optional
                if str(field) not in removed_fields
                or str(field) in still_available
            ]

    leading_oneof = _leading_oneof(template)
    forms = schema.get("oneof_forms") if isinstance(schema, dict) else None
    if schema_scope == ("root", None):
        if leading_oneof is not None and isinstance(forms, dict):
            arms = dict(leading_oneof.arms or ())
            for name, form_schema in forms.items():
                arm = arms.get(name)
                if arm is not None:
                    prune_schema(
                        form_schema,
                        _form_record_fields(template, leading_oneof, arm),
                    )
        else:
            prune_schema(schema, _codec_record_fields(template))
    elif (
        schema_scope is not None
        and schema_scope[0] == "form"
        and leading_oneof is not None
        and isinstance(forms, dict)
    ):
        form_name = schema_scope[1]
        arm = dict(leading_oneof.arms or ()).get(form_name)
        if arm is not None:
            prune_schema(
                forms.get(form_name),
                _form_record_fields(template, leading_oneof, arm),
            )

    remaining_contract_fields = _contract_record_fields(template)
    globally_removed_fields = removed_fields - remaining_contract_fields
    semantic_policy = meta.get("semantic_policy")
    if isinstance(semantic_policy, dict):
        useful_data = semantic_policy.get("useful_data")
        if isinstance(useful_data, list):
            remaining_useful = [
                item
                for item in useful_data
                if str(item) not in globally_removed_fields
            ]
            if remaining_useful:
                semantic_policy["useful_data"] = remaining_useful
            else:
                # Let governance derive the minimal valid policy instead of
                # persisting an authored declaration with no useful fields.
                meta.pop("semantic_policy", None)
        noise = semantic_policy.get("noise_even_if_variable")
        if isinstance(noise, list):
            semantic_policy["noise_even_if_variable"] = [
                item
                for item in noise
                if str(item) not in globally_removed_fields
            ]
    volatiles = meta.get("volatiles")
    if isinstance(volatiles, dict):
        remaining_volatile_fields = {
            hole.field for hole in template.walk_holes() if hole.volatile
        }
        remaining_volatile_fields.update(_json_volatile_fields(template))
        for field in removed_volatile_fields - remaining_volatile_fields:
            volatiles.pop(field, None)
        if not volatiles:
            meta.pop("volatiles", None)


def _projection_contract_scope(
    template: Any,
    target_hole: Any,
) -> tuple[str, str | None] | None:
    """Return the flat contract schema scope that directly owns a carrier.

    Root fields are declared by the root schema (or every root-oneof form),
    while direct fields in a leading record oneof belong to just that form.
    Values nested under iter/opt/regional-oneof containers belong to child
    records and must never prune a flat parent schema by bare field name.
    """

    leading_oneof = _leading_oneof(template)
    matches: list[tuple[str, str | None] | None] = []

    def visit(
        current: Any,
        scope: tuple[str, str | None] | None,
    ) -> None:
        for hole in current.holes():
            if hole is target_hole:
                matches.append(scope)
            if (
                hole.kind == "scope"
                and not hole.opaque
                and hole.body is not None
                and hole.extract
                and hole.assert_depth == "deep"
            ):
                visit(hole.body, scope)
            elif hole is leading_oneof:
                for form_name, arm in hole.arms or ():
                    visit(arm, ("form", str(form_name)))
            else:
                for child in (hole.item, hole.body):
                    if child is not None:
                        visit(child, None)
                for _form_name, arm in hole.arms or ():
                    visit(arm, None)

    visit(template, ("root", None))
    return matches[0] if len(matches) == 1 else None


def _codec_hole_paths(template: Any) -> dict[str, Any]:
    entries: list[tuple[str, Any]] = []

    def visit(current: Any, prefix: str) -> None:
        for hole in current.parts:
            if isinstance(hole, str):
                continue
            path = f"{prefix}/{hole.field}" if prefix else hole.field
            entries.append((path, hole))
            if hole.item is not None:
                visit(hole.item, path)
            if hole.separator is not None:
                visit(hole.separator, f"{path}/@separator")
            if hole.body is not None:
                visit(hole.body, path)
            for name, arm in hole.arms or ():
                visit(arm, f"{path}/{name}")

    visit(template, "")
    grouped: dict[str, list[Any]] = {}
    for path, hole in entries:
        grouped.setdefault(path, []).append(hole)
    paths: dict[str, Any] = {}
    for path, holes in grouped.items():
        if len(holes) == 1:
            paths[path] = holes[0]
            continue
        for index, hole in enumerate(holes, 1):
            paths[f"{path}#{index}"] = hole
    return paths


def _resolve_codec_hole(paths: dict[str, Any], requested: str) -> tuple[str, Any]:
    if requested in paths:
        return requested, paths[requested]
    matches = [(path, hole) for path, hole in paths.items() if hole.field == requested]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ValueError(
            f"codec hole not found: {requested}; profile missing_fields are record paths, not action targets; use edit_target_summary.exact_paths"
        )
    raise ValueError(
        f"codec hole {requested!r} is ambiguous; use one exact path: "
        + ", ".join(path for path, _hole in matches[:8])
    )


def _replace_codec_field_references(template: Any, old: str, new: str) -> None:
    _rewrite_codec_meta_field_references(template.meta, old, new)
    for hole in template.walk_holes():
        if hole.field == old:
            hole.field = new
        if hole.derive is not None:
            _rewrite_derive_field_references(hole.derive, old, new)
        if isinstance(hole.embedded_align, dict):
            _rewrite_embedded_field_references(hole.embedded_align, old, new)


def _rewrite_codec_meta_field_references(meta: Any, old: str, new: str) -> None:
    if not isinstance(meta, dict):
        return
    _rewrite_record_schema_field_references(meta.get("record_schema"), old, new)

    identity = meta.get("record_identity")
    if isinstance(identity, dict):
        for key in ("source_url_field", "render_key"):
            if identity.get(key) == old:
                identity[key] = new

    semantic_policy = meta.get("semantic_policy")
    if isinstance(semantic_policy, dict):
        for key in ("useful_data", "noise_even_if_variable"):
            _rewrite_field_list(semantic_policy, key, old, new)

    assertions = meta.get("record_asserts")
    if isinstance(assertions, list):
        for assertion in assertions:
            if isinstance(assertion, dict):
                _rewrite_field_list(assertion, "fields", old, new)

    runtime_enrichment = meta.get("runtime_enrichment")
    if isinstance(runtime_enrichment, dict):
        _rewrite_field_list(runtime_enrichment, "fields", old, new)

    runtime_asserts = meta.get("runtime_asserts")
    if isinstance(runtime_asserts, dict):
        _rewrite_field_list(runtime_asserts, "render_must_include", old, new)

    derives = meta.get("derives")
    if isinstance(derives, dict):
        _rewrite_mapping_key(derives, old, new, label="meta.derives")
        for rule in derives.values():
            if isinstance(rule, dict):
                _rewrite_derive_field_references(rule.get("fn"), old, new)

    for key in ("defaults", "volatiles"):
        mapping = meta.get(key)
        if isinstance(mapping, dict):
            _rewrite_mapping_key(mapping, old, new, label=f"meta.{key}")

    migration = meta.get("schema_migration")
    if isinstance(migration, dict):
        renamed = migration.get("renamed")
        if isinstance(renamed, dict):
            for source, target in list(renamed.items()):
                if target == old:
                    renamed[source] = new
        _rewrite_field_list(migration, "added", old, new)
        key_migration = migration.get("key_migration")
        if isinstance(key_migration, dict):
            _rewrite_mapping_key(
                key_migration,
                old,
                new,
                label="meta.schema_migration.key_migration",
            )

    decisions = meta.get("structural_decisions")
    if isinstance(decisions, list):
        for decision in decisions:
            if isinstance(decision, dict) and decision.get("field") == old:
                decision["field"] = new


def _rewrite_record_schema_field_references(
    schema: Any,
    old: str,
    new: str,
) -> None:
    if not isinstance(schema, dict):
        return
    forms = schema.get("oneof_forms")
    if isinstance(forms, dict):
        for form in forms.values():
            _rewrite_record_schema_field_references(form, old, new)
        return
    for key in ("required_fields", "optional_fields", "key_fields"):
        _rewrite_field_list(schema, key, old, new)


def _rewrite_derive_field_references(spec: Any, old: str, new: str) -> None:
    if isinstance(spec, list):
        for item in spec[1:]:
            _rewrite_derive_field_references(item, old, new)
    elif isinstance(spec, dict) and set(spec) == {"field"}:
        if spec.get("field") == old:
            spec["field"] = new


def _rewrite_embedded_field_references(
    align: dict[str, Any],
    old: str,
    new: str,
) -> None:
    for key in ("path_fields", "volatile_paths"):
        mapping = align.get(key)
        if isinstance(mapping, dict):
            for path, field in list(mapping.items()):
                if field == old:
                    mapping[path] = new

    string_parts = align.get("string_parts")
    if not isinstance(string_parts, dict):
        return
    for spec in string_parts.values():
        if not isinstance(spec, dict):
            continue
        chunks = spec.get("chunks")
        if not isinstance(chunks, list):
            continue
        for chunk in chunks:
            if (
                isinstance(chunk, dict)
                and set(chunk) == {"field"}
                and chunk.get("field") == old
            ):
                chunk["field"] = new


def _rewrite_field_list(
    container: dict[str, Any],
    key: str,
    old: str,
    new: str,
) -> None:
    values = container.get(key)
    if isinstance(values, list):
        container[key] = [new if value == old else value for value in values]


def _rewrite_mapping_key(
    mapping: dict[Any, Any],
    old: str,
    new: str,
    *,
    label: str,
) -> None:
    if old not in mapping:
        return
    if new in mapping:
        raise ValueError(f"{label} already contains field {new!r}")
    items = [
        (new if key == old else key, value)
        for key, value in mapping.items()
    ]
    mapping.clear()
    mapping.update(items)


def _validate_codec(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    codec_html, reference = _codec_source(context, arguments)
    detail = _detail(arguments)
    contract_offset = _bounded_int(
        arguments.get("contract_offset"),
        default=0,
        minimum=0,
        maximum=1_000_000,
    )
    contract_limit = _bounded_int(
        arguments.get("contract_limit"),
        default=_COMPACT_LIVE_CONTRACT_FIELD_LIMIT,
        minimum=1,
        maximum=_COMPACT_LIVE_CONTRACT_FIELD_LIMIT,
    )
    checks: dict[str, bool | None] = {
        "parse": False,
        "text_fixed_point": None,
        "stored_addresses": None,
        "governance": None,
        "compile": None,
        "shared_markup": None,
        "semantic_fields": None,
    }
    response: dict[str, object] = {**reference, "detail": detail, "checks": checks}

    try:
        parsed = from_codec_html(codec_html)
        checks["parse"] = True
        checks["text_fixed_point"] = to_codec_html(parsed) == codec_html
    except Exception as exc:
        return _invalid_codec_response(response, "parse", exc)

    try:
        validate_stored_record_addresses(parsed)
        checks["stored_addresses"] = True
    except StoredAddressCollisionError as exc:
        checks["stored_addresses"] = False
        response["duplicate_stored_addresses"] = [
            duplicate.to_json()
            for duplicate in exc.duplicates[:MAX_REPORTED_DUPLICATE_ADDRESSES]
        ]
        targets = [
            duplicate.address
            for duplicate in exc.duplicates[:MAX_DUPLICATE_STORED_ADDRESS_TARGETS]
        ]
        response["duplicate_stored_address_targets"] = targets
        response["duplicate_stored_address_target_summary"] = {
            "total": len(exc.duplicates),
            "returned": len(targets),
            "truncated": len(targets) < len(exc.duplicates),
        }
        return _invalid_codec_response(response, "stored_addresses", exc)

    try:
        prepared = prepare_codec_template(
            parsed,
            apex_hostname=str(getattr(context, "apex_hostname", "") or "") or None,
        )
        checks["governance"] = True
    except Exception as exc:
        return _invalid_codec_response(response, "governance", exc)

    try:
        plan = compile_codec_html(to_codec_html(prepared), cache=False)
        checks["compile"] = True
    except Exception as exc:
        return _invalid_codec_response(response, "compile", exc)

    capture_ids = _capture_ids(arguments.get("capture_ids"), minimum=1)
    limit = _bounded_int(
        arguments.get("limit"),
        default=len(capture_ids) if capture_ids is not None else 10,
        minimum=1,
        maximum=_MAX_CAPTURE_IDS,
    )
    requested = capture_ids[:limit] if capture_ids is not None else None
    samples = _selected_html_samples(context, limit, requested)
    induction_holdout = _induction_holdout_summary(
        context,
        reference,
        samples,
    )
    if induction_holdout is not None:
        response["induction_holdout"] = induction_holdout
        if induction_holdout["passed"] is not True:
            response.update(
                {
                    "status": "validation_failed",
                    "reason": "induction_holdout_required",
                    "capture_ids_requested": requested or [],
                    "capture_ids_used": _sample_capture_ids(samples),
                    "pages": [],
                    "next_action": (
                        "rerun validate_codec with capture_ids including an eligible_holdout_capture_id "
                        "for every missing group; each must be unused in induction, a different URL "
                        "entity, and the same route/DOM structure"
                    ),
                }
            )
            return response
    by_capture = {
        int(sample["capture_id"]): sample
        for sample in samples
        if isinstance(sample.get("capture_id"), int)
    }
    ordered: list[dict[str, object] | None]
    if requested is None:
        ordered = list(samples)
    else:
        ordered = [by_capture.get(capture_id) for capture_id in requested]

    pages: list[dict[str, object]] = []
    page_field_keys: list[list[str]] = []
    for index, sample in enumerate(ordered):
        if sample is None:
            page, field_keys = _missing_capture_result(requested[index], detail=detail)
        else:
            page, field_keys = _validate_page(plan, sample, detail=detail)
        pages.append(page)
        page_field_keys.append(field_keys)

    response.update(
        {
            "capture_ids_requested": requested or [],
            "capture_ids_used": _sample_capture_ids(samples),
            "pages": pages,
            "live_contract": _codec_live_contract_summary(
                prepared,
                detail=detail,
                offset=contract_offset,
                limit=contract_limit,
            ),
            "quality": _validation_quality(
                pages,
                page_field_keys,
                detail=detail,
            ),
        }
    )
    try:
        profile = profile_codec_holes(to_codec_html(prepared), samples)
        profile_rows = [
            row
            for row in profile.get("holes", [])
            if isinstance(row, dict)
        ]
        shared_markup = audit_shared_markup_rows(
            profile_rows,
            page_size=SHARED_MARKUP_PAGE_SIZE,
        )
        checks["shared_markup"] = int(shared_markup["must_lift_count"]) == 0
        response["shared_markup"] = _compact_shared_markup_audit(
            shared_markup,
            detail=detail,
        )
    except Exception as exc:
        checks["shared_markup"] = False
        return _invalid_codec_response(response, "shared_markup", exc)

    if pages and all(page.get("passed") is True for page in pages):
        try:
            from webarchiver.site_ai.agent_draft_validation import (
                generic_stored_field_repair_targets,
                review_generic_stored_fields,
            )

            must_lift_fields = {
                str(row.get("field") or "").rsplit(".", 1)[-1]
                for row in shared_markup.get("must_lift_shared_markup", [])
                if isinstance(row, dict)
            }
            codec_name = str(reference.get("codec_path") or "inline.codec.html")
            semantic_review = review_generic_stored_fields(
                codec_name,
                prepared,
                plan,
                samples,
                profile_rows=profile_rows,
                excluded_fields=must_lift_fields,
            )
            semantic_fields = list(semantic_review["target_fields"])
            checks["semantic_fields"] = not semantic_fields
            if semantic_fields:
                repair_targets = generic_stored_field_repair_targets(
                    codec_name,
                    semantic_fields,
                    semantic_review["evidence"],
                    codec_source=codec_html,
                )
                total_targets = len(repair_targets)
                repair_targets = repair_targets[
                    :_FOCUSED_SEMANTIC_REPAIR_TARGET_LIMIT
                ]
                response["semantic_review"] = {
                    "issue": semantic_review["issue"],
                    "target_fields": semantic_fields,
                    "target_count": len(semantic_fields),
                }
                response["repair_targets"] = repair_targets
                response["repair_target_page"] = {
                    "limit": _FOCUSED_SEMANTIC_REPAIR_TARGET_LIMIT,
                    "returned": len(repair_targets),
                    "total": total_targets,
                    "omitted": total_targets - len(repair_targets),
                    "has_more": total_targets > len(repair_targets),
                    "page_complete": True,
                }
        except Exception as exc:
            checks["semantic_fields"] = False
            return _invalid_codec_response(response, "semantic_fields", exc)
    checks_ok = all(value is True for value in checks.values())
    if not pages:
        response["status"] = "insufficient_samples"
        response["reason"] = "need_at_least_one_html_capture"
    elif checks_ok and all(page.get("passed") is True for page in pages):
        response["status"] = "ok"
    else:
        response["status"] = "validation_failed"
        if checks["text_fixed_point"] is False:
            response["reason"] = "codec_text_fixed_point_failed"
        elif checks["shared_markup"] is False:
            response["reason"] = "shared_markup_must_be_lifted"
        elif checks["semantic_fields"] is False:
            response["reason"] = "generic_stored_fields_require_semantic_resolution"
        elif any(
            isinstance(page.get("quality"), dict)
            and bool(page["quality"].get("has_unexplained_residual"))
            for page in pages
        ):
            response["reason"] = "unexplained_residual_must_be_declared"
    if response.get("status") == "ok" and induction_holdout is not None:
        _record_codec_induction_certification(
            context,
            reference,
        )
    return response if detail == "full" else _compact_validation_response(response)


def _induction_evidence_group(
    samples: list[dict[str, object]],
    structure_group: dict[str, object],
) -> dict[str, object]:
    """Return bounded provenance for one successful induction write."""

    return {
        "structure_group_id": str(structure_group.get("group_id") or ""),
        "capture_ids": tuple(_sample_capture_ids(samples)),
        "instance_urls": tuple(
            sorted(
                {
                    _holdout_entity_url(str(sample.get("url") or ""))
                    for sample in samples
                    if str(sample.get("url") or "").strip()
                }
            )
        ),
    }


def _codec_induction_registry(
    context: Any,
) -> dict[str, tuple[dict[str, object], ...]] | None:
    registry = getattr(context, "codec_induction_evidence", None)
    return registry if isinstance(registry, dict) else None


def _codec_induction_evidence(
    context: Any,
    codec_path: str,
) -> tuple[dict[str, object], ...]:
    registry = _codec_induction_registry(context)
    if registry is None:
        return ()
    raw = registry.get(codec_path, ())
    if not isinstance(raw, tuple):
        return ()
    return tuple(item for item in raw if isinstance(item, dict))


def _replace_codec_induction_evidence(
    context: Any,
    codec_path: str,
    groups: tuple[dict[str, object], ...],
) -> None:
    registry = _codec_induction_registry(context)
    if registry is None:
        registry = {}
        try:
            setattr(context, "codec_induction_evidence", registry)
        except (AttributeError, TypeError):
            return
    deduplicated: list[dict[str, object]] = []
    seen: set[tuple[object, ...]] = set()
    for group in groups:
        key = (
            str(group.get("structure_group_id") or ""),
            tuple(group.get("capture_ids") or ()),
            tuple(group.get("instance_urls") or ()),
        )
        if not key[0] or key in seen:
            continue
        seen.add(key)
        deduplicated.append(
            {
                "structure_group_id": key[0],
                "capture_ids": key[1],
                "instance_urls": key[2],
            }
        )
    if deduplicated:
        registry[codec_path] = tuple(deduplicated)
    else:
        registry.pop(codec_path, None)
    certifications = _codec_induction_certification_registry(context)
    if certifications is not None:
        certifications.pop(codec_path, None)
    _persist_codec_induction_state(context)


def _codec_induction_certification_registry(
    context: Any,
) -> dict[str, dict[str, str]] | None:
    registry = getattr(context, "codec_induction_certifications", None)
    if isinstance(registry, dict):
        return registry
    try:
        registry = {}
        setattr(context, "codec_induction_certifications", registry)
    except (AttributeError, TypeError):
        return None
    return registry


def _record_codec_induction_certification(
    context: Any,
    reference: dict[str, object],
) -> None:
    codec_path = reference.get("codec_path")
    codec_sha256 = reference.get("codec_sha256")
    if not isinstance(codec_path, str) or not isinstance(codec_sha256, str):
        return
    evidence = _codec_induction_evidence(context, codec_path)
    if not evidence:
        return
    certifications = _codec_induction_certification_registry(context)
    if certifications is None:
        return
    certifications[codec_path] = {
        "codec_sha256": codec_sha256,
        "evidence_sha256": evidence_sha256(evidence),
    }
    _persist_codec_induction_state(context)


def _persist_codec_induction_state(context: Any) -> None:
    evidence = _codec_induction_registry(context)
    certifications = _codec_induction_certification_registry(context)
    if evidence is None or certifications is None:
        return
    write_induction_state(
        getattr(context, "induction_state_path", None),
        {
            "profile": INDUCTION_STATE_PROFILE,
            "evidence": evidence,
            "certifications": certifications,
        },
    )


def _induction_holdout_summary(
    context: Any,
    reference: dict[str, object],
    samples: list[dict[str, object]],
) -> dict[str, object] | None:
    codec_path = reference.get("codec_path")
    if not isinstance(codec_path, str):
        return None
    evidence = _codec_induction_evidence(context, codec_path)
    if not evidence:
        return None

    selected_by_group = _holdout_candidates_by_group(samples, evidence)
    missing_indexes = [
        index for index in range(len(evidence)) if not selected_by_group[index]
    ]
    eligible_by_group: dict[int, list[int]] = {}
    if missing_indexes:
        available = _selected_html_samples(context, _MAX_CAPTURE_IDS, None)
        eligible_by_group = _holdout_candidates_by_group(available, evidence)

    groups: list[dict[str, object]] = []
    for index, group in enumerate(evidence):
        selected_ids = selected_by_group[index]
        row: dict[str, object] = {
            "structure_group_id": str(group.get("structure_group_id") or ""),
            "induction_capture_ids": [
                int(value) for value in group.get("capture_ids", ())
            ],
            "holdout_capture_ids": selected_ids,
            "passed": bool(selected_ids),
        }
        if not selected_ids:
            row["eligible_holdout_capture_ids"] = eligible_by_group.get(index, [])[:8]
        groups.append(row)
    return {
        "required_group_count": len(evidence),
        "passed_group_count": len(evidence) - len(missing_indexes),
        "passed": not missing_indexes,
        "groups": groups,
    }


def _holdout_candidates_by_group(
    samples: list[dict[str, object]],
    evidence: tuple[dict[str, object], ...],
) -> dict[int, list[int]]:
    sample_group_ids: dict[int, str] = {}
    for group in induction_capture_groups(samples):
        group_id = str(group.get("group_id") or "")
        for capture_id in group.get("capture_ids", []):
            if isinstance(capture_id, int) and not isinstance(capture_id, bool):
                sample_group_ids[capture_id] = group_id

    induction_capture_ids = {
        int(value)
        for group in evidence
        for value in group.get("capture_ids", ())
        if isinstance(value, int) and not isinstance(value, bool)
    }
    induction_instance_urls = {
        str(value)
        for group in evidence
        for value in group.get("instance_urls", ())
        if isinstance(value, str)
    }
    matches = {index: [] for index in range(len(evidence))}
    for sample in samples:
        capture_id = sample.get("capture_id")
        if not isinstance(capture_id, int) or isinstance(capture_id, bool):
            continue
        instance_url = _holdout_entity_url(str(sample.get("url") or ""))
        if (
            capture_id in induction_capture_ids
            or instance_url in induction_instance_urls
        ):
            continue
        eligible_indexes = [
            index
            for index, group in enumerate(evidence)
            if sample_group_ids.get(capture_id)
            == str(group.get("structure_group_id") or "")
            and _holdout_entity_is_distinct(
                instance_url,
                tuple(
                    str(value)
                    for value in group.get("instance_urls", ())
                    if isinstance(value, str)
                ),
            )
        ]
        if eligible_indexes:
            # One capture is one independent observation. In defensive duplicate-
            # group state, distribute captures instead of satisfying every group
            # with the same page.
            selected_index = min(
                eligible_indexes,
                key=lambda index: (len(matches[index]), index),
            )
            matches[selected_index].append(capture_id)
    return matches


def _holdout_entity_url(url: str) -> str:
    """Canonicalize representation-only URL differences for holdout identity."""

    normalized = _capture_instance_url(url)
    try:
        parsed = urlsplit(normalized)
        port = parsed.port
    except ValueError:
        return normalized
    if not parsed.hostname:
        return normalized
    if (parsed.scheme == "http" and port == 80) or (
        parsed.scheme == "https" and port == 443
    ):
        port = None
    hostname = parsed.hostname.casefold()
    authority = f"[{hostname}]" if ":" in hostname else hostname
    if port is not None:
        authority = f"{authority}:{port}"
    query = urlencode(
        sorted(parse_qsl(parsed.query, keep_blank_values=True)),
        doseq=True,
    )
    path = "/".join(
        _holdout_entity_path_segment(segment)
        for segment in (parsed.path or "/").split("/")
    )
    return urlunsplit((parsed.scheme.casefold(), authority, path, query, ""))


def _holdout_entity_path_segment(segment: str) -> str:
    decoded = unquote(segment)
    return _normalized_obvious_identifier(decoded) or segment


def _normalized_obvious_identifier(value: str) -> str | None:
    if re.fullmatch(r"[0-9]+", value):
        return value.lstrip("0") or "0"
    if _HOLDOUT_UUID_PATH_SEGMENT_RE.fullmatch(value):
        return value.casefold()
    return None


def _holdout_entity_is_distinct(
    candidate_url: str,
    induction_urls: tuple[str, ...],
) -> bool:
    """Reject query decoration unless induction proved that query dimension."""

    try:
        candidate = urlsplit(candidate_url)
        trained = [urlsplit(value) for value in induction_urls]
    except ValueError:
        return False
    candidate_location = (candidate.scheme, candidate.netloc, candidate.path)
    trained_locations = {
        (item.scheme, item.netloc, item.path) for item in trained
    }
    if candidate_location not in trained_locations:
        return True

    query_rows = [
        _query_value_map(item.query)
        for item in trained
        if (item.scheme, item.netloc, item.path) == candidate_location
    ]
    candidate_query = _query_value_map(candidate.query)
    query_keys = {key for row in query_rows for key in row}
    for key in query_keys:
        observed = {row.get(key, ()) for row in query_rows}
        candidate_values = candidate_query.get(key, ())
        observed_values = {value for row in observed for value in row}
        candidate_is_implicit_default = (
            () in observed
            and bool(candidate_values)
            and set(candidate_values) <= {"", "0", "1"}
        )
        if (
            len(observed) >= 2
            and candidate_values not in observed
            and bool(candidate_values)
            and not candidate_is_implicit_default
            and set(candidate_values).isdisjoint(observed_values)
        ):
            return True
    return False


def _query_value_map(query: str) -> dict[str, tuple[str, ...]]:
    values: dict[str, list[str]] = {}
    for key, value in parse_qsl(query, keep_blank_values=True):
        values.setdefault(key, []).append(
            _normalized_obvious_identifier(value) or value
        )
    return {key: tuple(sorted(items)) for key, items in values.items()}


def _codec_live_contract_summary(
    template: Any,
    *,
    detail: str = "compact",
    offset: int = 0,
    limit: int = _COMPACT_LIVE_CONTRACT_FIELD_LIMIT,
) -> dict[str, object]:
    """Expose the flat declaration namespace consumed by live-check gates."""
    meta = template.meta if isinstance(template.meta, dict) else {}
    schema = meta.get("record_schema")
    record_types: set[str] = set()
    fields: set[str] = {"source_url"}
    required_fields: set[str] = {"source_url"}
    key_fields: set[str] = set()

    def add_schema(value: object, *, fallback_type: str | None = None) -> None:
        if not isinstance(value, dict):
            return
        record_type = value.get("record_type") or fallback_type
        if record_type:
            record_types.add(str(record_type))
        for name in ("required_fields", "optional_fields", "key_fields"):
            raw = value.get(name)
            if isinstance(raw, list):
                values = {str(item) for item in raw if str(item).strip()}
                fields.update(values)
                if name == "required_fields":
                    required_fields.update(values)
                elif name == "key_fields":
                    key_fields.update(values)

    if isinstance(schema, dict) and isinstance(schema.get("oneof_forms"), dict):
        for name, form in schema["oneof_forms"].items():
            add_schema(form, fallback_type=str(name))
    else:
        add_schema(schema, fallback_type=str(meta.get("page_type") or "record"))
    runtime_enrichment = meta.get("runtime_enrichment")
    runtime_fields = set()
    if isinstance(runtime_enrichment, dict):
        raw = runtime_enrichment.get("fields")
        if isinstance(raw, list):
            runtime_fields = {str(item) for item in raw if str(item).strip()}
    fields.update(runtime_fields)
    ordered_fields = _prioritized_contract_fields(
        fields,
        required_fields=required_fields,
        key_fields=key_fields,
        runtime_fields=runtime_fields,
    )
    response: dict[str, object] = {
        "record_types": sorted(record_types),
        "field_namespace": "flat_record_schema",
        "extraction_paths_are_not_declaration_fields": True,
    }
    if detail == "full":
        response.update(
            {
                "fields": sorted(fields),
                "field_count": len(fields),
                "offset": 0,
                "returned": len(fields),
                "omitted": 0,
                "next_offset": None,
            }
        )
        if runtime_fields:
            response["runtime_enrichment_fields"] = sorted(runtime_fields)
        return response

    page, page_offset, next_offset = _compact_contract_field_page(
        ordered_fields,
        offset=offset,
        limit=limit,
    )
    response.update(
        {
            "fields": page,
            "field_count": len(ordered_fields),
            "offset": page_offset,
            "returned": len(page),
            "omitted": len(ordered_fields) - page_offset - len(page),
            "next_offset": next_offset,
        }
    )
    return response


def _prioritized_contract_fields(
    fields: set[str],
    *,
    required_fields: set[str],
    key_fields: set[str],
    runtime_fields: set[str],
) -> list[str]:
    """Put identity and operational declarations before optional bulk fields."""

    ordered: list[str] = []
    seen: set[str] = set()
    for group in (key_fields, required_fields, runtime_fields, fields):
        for field in sorted(group):
            if field in fields and field not in seen:
                seen.add(field)
                ordered.append(field)
    return ordered


def _compact_contract_field_page(
    fields: list[str],
    *,
    offset: int,
    limit: int,
) -> tuple[list[str], int, int | None]:
    start = min(max(offset, 0), len(fields))
    bounded_limit = min(
        max(limit, 1),
        _COMPACT_LIVE_CONTRACT_FIELD_LIMIT,
    )
    page: list[str] = []
    page_bytes = 2  # JSON list brackets.
    for field in fields[start : start + bounded_limit]:
        encoded_bytes = len(
            json.dumps(field, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
        )
        candidate_bytes = page_bytes + encoded_bytes + (1 if page else 0)
        if page and candidate_bytes > _COMPACT_LIVE_CONTRACT_FIELD_BYTES:
            break
        page.append(field)
        page_bytes = candidate_bytes
    end = start + len(page)
    return page, start, end if end < len(fields) else None


def _compact_shared_markup_audit(
    audit: dict[str, object],
    *,
    detail: str = "compact",
) -> dict[str, object]:
    raw = audit.get("must_lift_shared_markup")
    targets = [row for row in raw if isinstance(row, dict)] if isinstance(raw, list) else []
    compact_targets = [
        {
            key: row[key]
            for key in (
                "field",
                "present_on",
                "markup_values",
                "common_tags",
                "common_shape_total",
                "common_shape_truncated",
            )
            if key in row
        }
        for row in targets[:SHARED_MARKUP_PAGE_SIZE]
    ]
    all_fields = [str(row.get("field") or "") for row in targets]
    visible_fields = (
        all_fields
        if detail == "full"
        else all_fields[:SHARED_MARKUP_PAGE_SIZE]
    )
    return {
        "candidate_count": int(audit.get("candidate_count") or 0),
        "must_lift_count": int(audit.get("must_lift_count") or 0),
        "must_lift_fields": visible_fields,
        "must_lift_fields_omitted": len(all_fields) - len(visible_fields),
        "targets": compact_targets,
        "targets_omitted": max(0, len(targets) - len(compact_targets)),
        "instruction": "lift shared DOM tags/literals into codec structure; a whole-page rich var is not semantic coverage",
    }


def _render_codec_preview(arguments: dict[str, object]) -> dict[str, object]:
    codec_html = _required_text(arguments.get("codec_html"), "codec_html")
    record = arguments.get("record")
    return render_codec_preview(
        codec_html, record if isinstance(record, dict) else None
    )


def _merge_page_codecs(
    context: Any,
    arguments: dict[str, object],
) -> dict[str, object]:
    """Merge draft codecs into one validated root-oneof artifact.

    Codec bodies never cross the model boundary. The complete inputs are read
    through no-follow draft descriptors, normalized in memory, compiled, and
    only then installed with an explicit create-or-CAS assertion.
    """

    unknown_arguments = sorted(set(arguments) - _MERGE_CODEC_ARGUMENT_KEYS)
    if unknown_arguments:
        raise ValueError(
            f"merge_page_codecs contains unsupported arguments: {unknown_arguments}"
        )
    raw_forms = arguments.get("forms")
    if not isinstance(raw_forms, list) or not (
        2 <= len(raw_forms) <= _MERGE_CODEC_FORM_LIMIT
    ):
        raise ValueError(
            "forms must contain between 2 and "
            f"{_MERGE_CODEC_FORM_LIMIT} codec_path/form_name objects"
        )

    forms: list[tuple[Path, str]] = []
    seen_paths: set[str] = set()
    seen_names: set[str] = set()
    for index, raw_form in enumerate(raw_forms):
        if not isinstance(raw_form, dict) or set(raw_form) != {
            "codec_path",
            "form_name",
        }:
            raise ValueError(
                f"forms[{index}] must contain exactly codec_path and form_name"
            )
        relative = _draft_codec_path(
            raw_form.get("codec_path"),
            f"forms[{index}].codec_path",
        )
        form_name = _required_text(
            raw_form.get("form_name"),
            f"forms[{index}].form_name",
        )
        if len(form_name) > 64 or not _SAFE_FORM_NAME_RE.fullmatch(form_name):
            raise ValueError(
                f"forms[{index}].form_name must be a marker-safe "
                "[A-Za-z0-9_.-] token"
            )
        relative_text = relative.as_posix()
        if relative_text in seen_paths:
            raise ValueError("forms codec_path values must be unique")
        if form_name in seen_names:
            raise ValueError("forms form_name values must be unique")
        seen_paths.add(relative_text)
        seen_names.add(form_name)
        forms.append((relative, form_name))

    output_relative = _draft_codec_path(
        arguments.get("output_path"),
        "output_path",
    )
    expected_sha256 = _validate_expected_codec_digest(
        arguments.get("expected_sha256", ABSENT_SHA256)
    )
    overwrite = expected_sha256 != ABSENT_SHA256
    try:
        output = _induction_output(
            context,
            {
                "output_path": output_relative.as_posix(),
                "overwrite": overwrite,
            },
        )
    except FileExistsError as exc:
        raise DraftFileConflictError(
            "draft codec already exists; reread before writing: "
            f"{output_relative.as_posix()}"
        ) from exc
    if output is None:  # pragma: no cover - output_path is required above
        raise RuntimeError("merge_page_codecs did not resolve an output")

    root_fd, output_relative, output_text, _overwrite = output
    try:
        codecs: list[str] = []
        form_names: list[str] = []
        input_summaries: list[dict[str, object]] = []
        source_digests: list[tuple[Path, str]] = []
        page_types: set[str] = set()
        inherited_induction_evidence: list[dict[str, object]] = []
        induction_group_sources: dict[str, str] = {}
        for relative, form_name in forms:
            payload = _read_draft_codec_bytes(root_fd, relative)
            try:
                codec_html = payload.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError(
                    f"draft codec is not valid UTF-8: {relative.as_posix()}"
                ) from exc
            digest = hashlib.sha256(payload).hexdigest()
            input_template = from_codec_html(codec_html)
            canonical_input = to_codec_html(input_template)
            codecs.append(canonical_input)
            form_names.append(form_name)
            page_types.add(input_template.page_type)
            source_digests.append((relative, digest))
            input_summaries.append(
                {
                    "form_name": form_name,
                    "codec_path": relative.as_posix(),
                    "codec_sha256": digest,
                    "codec_bytes": len(payload),
                    "codec_chars": len(codec_html),
                }
            )
            input_induction_evidence = _codec_induction_evidence(
                context, relative.as_posix()
            )
            for group in input_induction_evidence:
                group_id = str(group.get("structure_group_id") or "")
                prior_source = induction_group_sources.get(group_id)
                if group_id and prior_source is not None:
                    raise ValueError(
                        "input codecs share one induction structure group; "
                        "strengthen or overwrite one codec instead of merging "
                        "same-structure forms"
                    )
                if group_id:
                    induction_group_sources[group_id] = relative.as_posix()
            inherited_induction_evidence.extend(input_induction_evidence)
        if len(page_types) != 1:
            raise ValueError(
                "input codecs must use one shared page_type before merging"
            )

        merged = merge_page_codecs(codecs, form_names)
        merged_html = merged.get("codec_html")
        if merged.get("status") != "ok" or not isinstance(merged_html, str):
            raise ValueError("merge_page_codecs core did not produce a codec")
        canonical = to_codec_html(from_codec_html(merged_html))
        fixed_point = to_codec_html(from_codec_html(canonical)) == canonical
        if not fixed_point:
            raise ValueError("merge_page_codecs result is not a codec fixed point")
        plan = compile_codec_html(canonical)
        leading = _leading_oneof(plan.template)
        actual_form_names = (
            [name for name, _arm in leading.arms or ()]
            if leading is not None
            else []
        )
        nested_oneofs = [
            hole
            for hole in plan.walk_holes()
            if hole.kind == "oneof" and hole is not leading
        ]
        if (
            leading is None
            or leading.field != "page"
            or actual_form_names != form_names
            or nested_oneofs
        ):
            raise ValueError(
                "merge_page_codecs result is not the requested root-oneof structure"
            )

        output_bytes = canonical.encode("utf-8")
        if len(output_bytes) > DRAFT_FILE_MAX_BYTES:
            raise ValueError(
                f"merged codec exceeds the {DRAFT_FILE_MAX_BYTES}-byte limit"
            )
        _atomic_write_codec(
            root_fd,
            output_relative,
            canonical,
            overwrite=overwrite,
            expected_sha256=expected_sha256,
            source_digests=tuple(source_digests),
        )
        _replace_codec_induction_evidence(
            context,
            output_text,
            tuple(inherited_induction_evidence),
        )
        return {
            "status": "ok",
            "unified": True,
            "form_count": len(form_names),
            "form_names": form_names,
            "input_codecs": input_summaries,
            "codec_source": "written",
            "codec_path": output_text,
            "action": "replaced" if overwrite else "created",
            "codec_sha256": hashlib.sha256(output_bytes).hexdigest(),
            "codec_bytes": len(output_bytes),
            "codec_chars": len(canonical),
            "hole_count": len(list(plan.walk_holes())),
            "text_fixed_point": fixed_point,
            "compiled": True,
            "next_tool": "validate_codec",
        }
    finally:
        os.close(root_fd)


def _draft_codec_path(value: object, name: str) -> Path:
    raw = _required_text(value, name)
    if (
        len(raw) > DRAFT_FILE_PATH_MAX_CHARS
        or "\x00" in raw
        or "\\" in raw
    ):
        raise ValueError(f"{name} is not a canonical draft-relative path")
    if not _NUMBERED_CODEC_PATH_RE.fullmatch(raw):
        raise ValueError(
            f"{name} must name a root-level numbered N.codec.html draft file"
        )
    return Path(raw)


def _profile_codec_holes(
    context: Any, arguments: dict[str, object]
) -> dict[str, object]:
    codec_html, samples, reference = _codec_and_samples(context, arguments, minimum=1)
    fields = _profile_fields(arguments.get("fields"))
    markup_offset = _bounded_int(
        arguments.get("markup_offset"),
        default=0,
        minimum=0,
        maximum=100_000,
    )
    if fields is not None and markup_offset:
        raise ValueError("markup_offset cannot be combined with fields")
    if not samples:
        return {"status": "insufficient_samples", "sample_count": 0, **reference}
    result = profile_codec_holes(codec_html, samples)
    if fields is not None:
        available = {
            str(row.get("field"))
            for row in result.get("holes", [])
            if isinstance(row, dict) and isinstance(row.get("field"), str)
        }
        result["holes"] = [
            row
            for row in result.get("holes", [])
            if isinstance(row, dict) and row.get("field") in fields
        ]
        result["requested_fields"] = fields
        result["missing_fields"] = [field for field in fields if field not in available]
    result["edit_target_summary"] = _codec_edit_target_summary(codec_html)
    result.update(reference)
    result["capture_ids_used"] = _sample_capture_ids(samples)
    result["detail"] = _detail(arguments)
    return (
        result
        if result["detail"] == "full"
        else _compact_profile(
            result,
            samples,
            codec_html=codec_html,
            focused=fields is not None,
            markup_offset=markup_offset,
        )
    )


def _scan_codec_relations(
    context: Any, arguments: dict[str, object]
) -> dict[str, object]:
    codec_html, samples, reference = _codec_and_samples(context, arguments, minimum=2)
    if len(samples) < 2:
        return {
            "status": "insufficient_samples",
            "sample_count": len(samples),
            "capture_ids_used": _sample_capture_ids(samples),
            "reason": "relations_need_at_least_two_samples",
            **reference,
        }
    fields = _profile_fields(arguments.get("fields"))
    result = scan_codec_relations(codec_html, samples, fields=fields)
    if fields is not None:
        selected = set(fields)
        for key in ("equal_pairs", "derive_candidates"):
            result[key] = [
                row
                for row in result.get(key, [])
                if isinstance(row, dict) and _relation_mentions_any(row, selected)
            ]
        result["requested_fields"] = fields
    result.update(reference)
    result["capture_ids_used"] = _sample_capture_ids(samples)
    result["detail"] = _detail(arguments)
    return (
        result
        if result["detail"] == "full"
        else _compact_relations(
            result,
            samples,
            offset=_bounded_int(
                arguments.get("relation_offset"),
                default=0,
                minimum=0,
                maximum=1_000_000,
            ),
            limit=_bounded_int(
                arguments.get("relation_limit"),
                default=_COMPACT_RELATION_PAGE_SIZE,
                minimum=1,
                maximum=_COMPACT_RELATION_MAX_PAGE_SIZE,
            ),
        )
    )


def _codec_and_samples(
    context: Any,
    arguments: dict[str, object],
    *,
    minimum: int,
) -> tuple[str, list[dict[str, object]], dict[str, object]]:
    codec_html, reference = _codec_source(context, arguments)
    capture_ids = _capture_ids(arguments.get("capture_ids"), minimum=minimum)
    limit = _bounded_int(
        arguments.get("limit"),
        default=len(capture_ids) if capture_ids is not None else 10,
        minimum=minimum,
        maximum=_MAX_CAPTURE_IDS,
    )
    return codec_html, _selected_html_samples(context, limit, capture_ids), reference


def _codec_source(
    context: Any, arguments: dict[str, object]
) -> tuple[str, dict[str, object]]:
    inline = arguments.get("codec_html")
    relative = arguments.get("codec_path")
    has_inline = isinstance(inline, str) and bool(inline.strip())
    has_path = isinstance(relative, str) and bool(relative.strip())
    if has_inline == has_path:
        raise ValueError("pass exactly one of codec_path or codec_html")
    if has_inline:
        codec_html = str(inline)
        return codec_html, _codec_reference(codec_html, source="inline")

    root_value = getattr(context, "package_path", None)
    if not isinstance(root_value, str) or not root_value.strip():
        raise ValueError("codec_path requires an active draft package path")
    requested_path = Path(_required_text(relative, "codec_path"))
    if requested_path.is_absolute():
        raise ValueError("codec_path must be relative to the active draft")
    path = resolve_under(root_value, requested_path, label="codec_path")
    if not path.is_file():
        raise FileNotFoundError(f"codec_path is not a file: {path.name}")
    if not path.name.endswith(".codec.html"):
        raise ValueError("codec_path must name a .codec.html file")
    codec_html = path.read_text(encoding="utf-8")
    root = Path(root_value).expanduser().resolve(strict=False)
    return codec_html, {
        **_codec_reference(codec_html, source="path"),
        "codec_path": str(path.relative_to(root)),
    }


def _codec_reference(codec_html: str, *, source: str) -> dict[str, object]:
    return {
        "codec_source": source,
        "codec_sha256": hashlib.sha256(codec_html.encode("utf-8")).hexdigest(),
        "codec_chars": len(codec_html),
    }


def _invalid_codec_response(
    response: dict[str, object], stage: str, exc: Exception
) -> dict[str, object]:
    return {
        **response,
        "status": "invalid_codec",
        "error": {
            "stage": stage,
            "type": type(exc).__name__,
            "message": str(exc)[:300],
        },
        "pages": [],
    }


def _validate_page(
    plan: Any, sample: dict[str, object], *, detail: str
) -> tuple[dict[str, object], list[str]]:
    html = str(sample.get("html") or "")
    result = assert_extract(plan, html)
    round_trip: bool | None = None
    round_trip_difference_evidence: dict[str, object] | None = None
    if result.status == "ok":
        try:
            rendered = render(plan, result.extracted)
            round_trip = residual_round_trip_equal(
                rendered,
                html,
                result.residual,
                result.masks,
            )
            if not round_trip:
                round_trip_difference_evidence = round_trip_difference(
                    rendered,
                    html,
                    result.residual,
                    result.masks,
                )
        except (KeyError, TypeError, ValueError) as exc:
            round_trip = False
            round_trip_difference_evidence = {
                "reason": "round_trip_evidence_error",
                "error": {
                    "type": type(exc).__name__,
                    "message": str(exc)[:160],
                },
            }
    drift = [item.to_json() for item in result.drift]
    field_keys = _field_keys(result.extracted)
    has_unexplained_residual = bool(
        result.quality.get("has_unexplained_residual", False)
    )
    page: dict[str, object] = {
        "capture_id": sample.get("capture_id"),
        "status": result.status,
        "round_trip": round_trip,
        "passed": (
            result.status == "ok"
            and round_trip is True
            and not has_unexplained_residual
        ),
        "drift_count": len(drift),
        "drift": [
            {key: item.get(key) for key in ("field", "kind", "reason")}
            for item in drift[:3]
        ],
        "drift_hint": drift_hint(drift),
        "field_key_count": len(field_keys),
        "quality": {
            "residual_bytes": result.quality.get("residual_bytes", 0),
            "residual_ratio": result.quality.get("residual_ratio", 0.0),
            "has_unexplained_residual": result.quality.get(
                "has_unexplained_residual", False
            ),
            "unexplained_bytes": result.residual_breakdown.get("unexplained_bytes", 0),
        },
    }
    if has_unexplained_residual:
        page["failure_reason"] = "unexplained_residual"
    if round_trip_difference_evidence is not None:
        page["round_trip_difference"] = round_trip_difference_evidence
    if detail == "full":
        page["field_keys"] = field_keys[:80]
        page["assertion"] = result.to_json()
    return page, field_keys


def _missing_capture_result(
    capture_id: int, *, detail: str
) -> tuple[dict[str, object], list[str]]:
    page: dict[str, object] = {
        "capture_id": capture_id,
        "status": "not_found",
        "round_trip": None,
        "passed": False,
        "drift_count": 0,
        "drift": [],
        "drift_hint": "",
        "field_key_count": 0,
        "quality": {},
    }
    if detail == "full":
        page["field_keys"] = []
    return page, []


def _validation_quality(
    pages: list[dict[str, object]],
    page_field_keys: list[list[str]],
    *,
    detail: str,
) -> dict[str, object]:
    statuses = Counter(str(page.get("status") or "unknown") for page in pages)
    checked = sum(page.get("round_trip") is not None for page in pages)
    passed = sum(page.get("round_trip") is True for page in pages)
    residual_ratios = [
        float(quality.get("residual_ratio") or 0.0)
        for page in pages
        if isinstance((quality := page.get("quality")), dict)
    ]
    fields = sorted({field for field_keys in page_field_keys for field in field_keys})
    field_limit = 80 if detail == "full" else _COMPACT_VALIDATION_FIELD_LIMIT
    return {
        "capture_count": len(pages),
        "passed_count": sum(page.get("passed") is True for page in pages),
        "status_counts": dict(sorted(statuses.items())),
        "round_trip_checked": checked,
        "round_trip_passed": passed,
        "round_trip_rate": passed / checked if checked else None,
        "max_residual_ratio": max(residual_ratios, default=0.0),
        "unexplained_page_count": sum(
            isinstance(page.get("quality"), dict)
            and bool(page["quality"].get("has_unexplained_residual"))
            for page in pages
        ),
        "field_key_count": len(fields),
        "field_keys": fields[:field_limit],
        "field_keys_omitted": max(0, len(fields) - field_limit),
    }


def _compact_validation_response(
    response: dict[str, object],
) -> dict[str, object]:
    compact_pages: list[dict[str, object]] = []
    for raw in response.get("pages", []):
        if not isinstance(raw, dict):
            continue
        page = {
            key: raw[key]
            for key in (
                "capture_id",
                "status",
                "round_trip",
                "passed",
                "drift_count",
                "field_key_count",
            )
            if key in raw
        }
        if raw.get("passed") is not True:
            for key in (
                "drift",
                "drift_hint",
                "quality",
                "round_trip_difference",
                "failure_reason",
            ):
                value = raw.get(key)
                if value not in (None, "", [], {}):
                    page[key] = value
        compact_pages.append(page)
    return {**response, "pages": compact_pages}


def _field_keys(record: object) -> list[str]:
    keys: set[str] = set()

    def visit(value: object, path: str) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                child_path = f"{path}.{key}" if path else str(key)
                keys.add(child_path)
                visit(child, child_path)
        elif isinstance(value, list):
            for child in value:
                visit(child, f"{path}[]")

    visit(record, "")
    return sorted(keys)


def _compact_profile(
    result: dict[str, object],
    samples: list[dict[str, object]],
    *,
    codec_html: str,
    focused: bool,
    markup_offset: int = 0,
) -> dict[str, object]:
    source_rows = [
        row for row in result.get("holes", []) if isinstance(row, dict)
    ]
    if focused:
        contexts = _codec_field_contexts(codec_html)
        holes = [
            _focused_profile_row(row, contexts=contexts)
            for row in source_rows
        ]
        summary: dict[str, object] | None = None
    else:
        contexts = _codec_field_contexts(codec_html)
        holes, summary = _compact_profile_overview(
            source_rows,
            sample_count=int(result.get("sample_count") or 0),
            markup_offset=markup_offset,
            contexts=contexts,
        )
    compact = {
        **_compact_evidence(result, samples),
        "holes": holes,
    }
    if summary is not None:
        compact["hole_summary"] = summary
    for key in ("requested_fields", "missing_fields", "edit_target_summary"):
        if key in result:
            compact[key] = result[key]
    return compact


def _codec_edit_target_summary(codec_html: str) -> dict[str, object]:
    """Separate editable codec holes from flattened extracted record paths."""

    paths = _codec_hole_paths(from_codec_html(codec_html))
    exact_paths = sorted(paths)
    returned_paths = exact_paths[:_COMPACT_EDIT_TARGET_LIMIT]
    scope_paths = [
        path for path in returned_paths if paths[path].kind == "scope"
    ]
    embedded_paths = [
        path for path in returned_paths if bool(paths[path].embedded)
    ]
    project_embedded_paths = [
        path
        for path in embedded_paths
        if paths[path].kind == "var"
        and paths[path].content_kind == "rich_html"
        and isinstance(paths[path].embedded_align, dict)
    ]
    embedded_prefixes = {
        path: _embedded_prefix_summary(paths[path]) for path in embedded_paths
    }
    field_counts = Counter(hole.field for hole in paths.values())
    ambiguous = sorted(
        field for field, count in field_counts.items() if count > 1
    )[:_COMPACT_PROFILE_ALERT_LIMIT]
    return {
        "target_count": len(exact_paths),
        "exact_paths": returned_paths,
        "exact_paths_omitted": max(0, len(exact_paths) - len(returned_paths)),
        "path_kinds": {
            "default": "var",
            "overrides": {
                path: paths[path].kind
                for path in returned_paths
                if paths[path].kind != "var"
            },
        },
        "scope_paths": scope_paths,
        "embedded_paths": embedded_paths,
        "project_embedded_paths": project_embedded_paths,
        "embedded_prefixes": embedded_prefixes,
        "action_requirements": {
            "rename": "not scope; pass new_field",
            "opaque|unopaque|volatile": "var only",
            "derive_identity": "atomic var pair in one record scope",
            "assert_scope|noextract": "scope_paths only",
            "project_embedded": "project_embedded_paths + listed prefix",
        },
        "ambiguous_bare_fields": ambiguous,
        "profile_fields_are_record_paths": True,
        "missing_fields_are_action_targets": False,
    }


def _embedded_prefix_summary(hole: Any) -> dict[str, object]:
    align = hole.embedded_align if isinstance(hole.embedded_align, dict) else {}
    constants = align.get("constant") if isinstance(align.get("constant"), dict) else {}
    volatile = (
        align.get("volatile_paths")
        if isinstance(align.get("volatile_paths"), dict)
        else {}
    )
    aligned_paths = {
        *(str(path) for path in align.get("data_paths", ()) or ()),
        *(str(path) for path in constants),
        *(str(path) for path in volatile),
    }
    counts: Counter[str] = Counter()
    for path in aligned_paths:
        counts.update(_embedded_path_prefixes(path, depth=2))
    ordered = sorted(counts, key=lambda prefix: (-counts[prefix], prefix))
    returned = ordered[:_COMPACT_EMBEDDED_PREFIX_LIMIT]
    return {
        "aligned_path_count": len(aligned_paths),
        "prefixes": [
            {"prefix": prefix, "aligned_paths": counts[prefix]}
            for prefix in returned
        ],
        "prefixes_omitted": max(0, len(ordered) - len(returned)),
    }


def _embedded_path_prefixes(path: str, *, depth: int) -> list[str]:
    boundaries = [
        index for index, char in enumerate(str(path)) if char in {".", "[", "~"}
    ]
    ends = [*boundaries, len(str(path))]
    return [str(path)[:end] for end in ends[:depth] if end > 0]


def _focused_profile_row(
    row: dict[str, object], *, contexts: dict[str, dict[str, str]]
) -> dict[str, object]:
    values = row.get("values", [])
    values = values if isinstance(values, list) else []
    field = str(row.get("field") or "")
    markup = row_markup_profile(row)
    extra: dict[str, object] = {}
    if markup["tagged_values"]:
        extra["markup"] = markup
        extra["markup_samples"] = [
            _markup_centered_sample(
                value,
                common_tags=markup["common_tags"],
                limit=_FOCUSED_MARKUP_SAMPLE_LIMIT,
            )
            for value in values[:3]
        ]
    if field in contexts:
        extra["literal_context"] = contexts[field]
    return {
        key: value
        for key, value in {
            "field": field,
            "present_on": row.get("present_on"),
            "occurrences": row.get("occurrences"),
            "distinct": row.get("distinct"),
            "value_origin": row.get("value_origin"),
            "values": [
                _bounded_excerpt(value, limit=_FOCUSED_SAMPLE_TEXT_LIMIT)
                for value in values[:3]
            ],
            "profile": row.get("profile"),
            **extra,
        }.items()
        if value is not None
    }


def _compact_profile_overview(
    rows: list[dict[str, object]],
    *,
    sample_count: int,
    markup_offset: int,
    contexts: dict[str, dict[str, str]],
) -> tuple[list[dict[str, object]], dict[str, object]]:
    presence_counts: Counter[int] = Counter()
    partial_presence: list[dict[str, object]] = []
    repeated: list[dict[str, object]] = []
    volatile_fields: list[str] = []
    plain_candidates: list[dict[str, object]] = []
    markup_candidates: list[dict[str, object]] = []

    for row in rows:
        field = str(row.get("field") or "")
        present_on = int(row.get("present_on") or 0)
        occurrences = int(row.get("occurrences") or 0)
        presence_counts[present_on] += 1
        if present_on < sample_count:
            partial_presence.append(
                {
                    "field": field,
                    "present_on": present_on,
                    "occurrences": occurrences,
                }
            )
        if occurrences > present_on:
            repeated.append(
                {
                    "field": field,
                    "present_on": present_on,
                    "occurrences": occurrences,
                }
            )

        profile = row.get("profile")
        if isinstance(profile, dict) and profile.get("volatile_shaped") is True:
            volatile_fields.append(field)

        if (candidate := shared_markup_candidate(row)) is not None:
            markup_candidates.append(candidate)
        elif (
            not int(row_markup_profile(row)["tagged_values"])
            and _is_generic_profile_field(field)
        ):
            candidate = {
                "field": field,
                "present_on": present_on,
                "distinct": row.get("distinct"),
            }
            if field in contexts:
                candidate["literal_context"] = contexts[field]
            plain_candidates.append(candidate)

    page, next_offset = shared_markup_candidate_page(
        markup_candidates,
        offset=markup_offset,
        limit=_COMPACT_PROFILE_PAGE_SIZE,
    )
    page_end = markup_offset + len(page)
    summary: dict[str, object] = {
        "hole_count": len(rows),
        "presence_counts": {
            str(present_on): count
            for present_on, count in sorted(presence_counts.items())
        },
        "partial_presence_count": len(partial_presence),
        "partial_presence": partial_presence[:_COMPACT_PROFILE_ALERT_LIMIT],
        "partial_presence_omitted": max(
            0, len(partial_presence) - _COMPACT_PROFILE_ALERT_LIMIT
        ),
        "repeated_field_count": len(repeated),
        "repeated_fields": repeated[:_COMPACT_PROFILE_ALERT_LIMIT],
        "repeated_fields_omitted": max(
            0, len(repeated) - _COMPACT_PROFILE_ALERT_LIMIT
        ),
        "volatile_candidate_count": len(volatile_fields),
        "volatile_fields": volatile_fields[:_COMPACT_PROFILE_ALERT_LIMIT],
        "volatile_fields_omitted": max(
            0, len(volatile_fields) - _COMPACT_PROFILE_ALERT_LIMIT
        ),
        "plain_candidate_count": len(plain_candidates),
        "plain_candidates": sorted(
            plain_candidates,
            key=lambda row: ("literal_context" not in row, str(row["field"])),
        )[:_COMPACT_PROFILE_ALERT_LIMIT],
        "plain_candidates_omitted": max(
            0, len(plain_candidates) - _COMPACT_PROFILE_ALERT_LIMIT
        ),
        "markup_candidate_count": len(markup_candidates),
        "markup_offset": markup_offset,
        "markup_returned": len(page),
        "markup_omitted_before": min(markup_offset, len(markup_candidates)),
        "markup_omitted_after": max(0, len(markup_candidates) - page_end),
    }
    if next_offset is not None:
        summary["next_markup_offset"] = next_offset
    return page, summary


def _is_generic_profile_field(field: str) -> bool:
    leaf = field.rsplit(".", 1)[-1]
    if leaf == "region":
        return True
    prefix = "region_"
    return leaf.startswith(prefix) and leaf[len(prefix):].isdigit()


def _codec_field_contexts(codec_html: str) -> dict[str, dict[str, str]]:
    body = codec_html.split("</script>\n", 1)[-1]
    contexts: dict[str, dict[str, str]] = {}
    parsed = from_codec_html(codec_html)

    def visit(template: Any, prefix: str = "") -> None:
        for part in template.parts:
            if isinstance(part, str):
                continue
            field = f"{prefix}.{part.field}" if prefix else part.field
            context = _marker_context(body, part.field)
            if context:
                contexts.setdefault(field, context)
                contexts.setdefault(part.field, context)
            if part.item is not None:
                visit(part.item, field)
            if part.body is not None:
                visit(part.body, field)
            for _name, arm in part.arms or ():
                visit(arm, field)

    visit(parsed)
    return contexts


def _marker_context(body: str, field: str) -> dict[str, str]:
    markers = (
        "{{{" + field + "}}}",
        "{{" + field + "}}",
        "{{@opaque:" + field + "}}",
        "{{@default:" + field + "}}",
        "{{@volatile:" + field + "}}",
    )
    positions = [body.find(marker) for marker in markers]
    position = next((value for value in positions if value >= 0), -1)
    if position < 0:
        return {}
    marker = next(marker for marker in markers if body.find(marker) == position)
    before = _edge_visible_text(body[max(0, position - 1000):position], last=True)
    after = _edge_visible_text(body[position + len(marker):position + len(marker) + 1000], last=False)
    return {
        key: value
        for key, value in {"before": before, "after": after}.items()
        if value
    }


def _edge_visible_text(fragment: str, *, last: bool) -> str:
    values = [
        " ".join(token.raw.split())
        for token in tokenize(fragment)
        if token.kind == "text" and token.raw.strip() and "{{" not in token.raw
    ]
    if not values:
        return ""
    return _short_text(values[-1] if last else values[0], limit=96)


def _bounded_excerpt(value: object, *, limit: int) -> str:
    text = " ".join(str(value).split())
    if len(text) <= limit:
        return text
    head = (limit - 5) // 2
    return f"{text[:head]} ... {text[-(limit - head - 5):]}"


def _markup_centered_sample(
    value: object,
    *,
    common_tags: object,
    limit: int,
) -> dict[str, object]:
    """Return a bounded excerpt around real shared markup, including mid-value tags."""
    raw = str(value)
    text = " ".join(raw.split())
    tags = [
        str(tag).strip().lower()
        for tag in (common_tags if isinstance(common_tags, list) else [])
        if str(tag).strip()
    ]
    occurrences: list[tuple[int, str]] = []
    for tag in dict.fromkeys(tags):
        occurrences.extend(
            (match.start(), tag)
            for match in re.finditer(
                rf"<\s*/?\s*{re.escape(tag)}\b",
                text,
                flags=re.IGNORECASE,
            )
        )
    occurrences.sort()
    start = 0
    if len(text) > limit:
        if occurrences:
            radius = limit // 2
            candidates = []
            for position, _tag in occurrences:
                candidate_start = min(
                    max(0, position - radius),
                    len(text) - limit,
                )
                candidate_end = candidate_start + limit
                window = [
                    (offset, tag)
                    for offset, tag in occurrences
                    if candidate_start <= offset < candidate_end
                ]
                candidates.append(
                    (
                        len({tag for _offset, tag in window}),
                        len(window),
                        -candidate_start,
                        candidate_start,
                    )
                )
            start = max(candidates)[-1]
        end = start + limit
        excerpt = text[start:end]
        if start:
            excerpt = "..." + excerpt[3:]
        if end < len(text):
            excerpt = excerpt[:-3] + "..."
    else:
        end = len(text)
        excerpt = text
    anchored = list(
        dict.fromkeys(
            tag for offset, tag in occurrences if start <= offset < end
        )
    )
    return {
        "chars": len(raw),
        "sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        "truncated": len(text) > limit,
        "range": [start, end],
        "anchor_tags": anchored,
        "excerpt": excerpt,
    }


def _relation_mentions_any(row: dict[str, object], fields: set[str]) -> bool:
    names = {
        str(value)
        for value in row.get("fields", [])
        if isinstance(value, str)
    }
    if isinstance(row.get("field"), str):
        names.add(str(row["field"]))
    return bool(names & fields)


def _compact_relations(
    result: dict[str, object],
    samples: list[dict[str, object]],
    *,
    offset: int,
    limit: int,
) -> dict[str, object]:
    equal_pairs = [
        row for row in result.get("equal_pairs", []) if isinstance(row, dict)
    ]
    derive_candidates = [
        row
        for row in result.get("derive_candidates", [])
        if isinstance(row, dict)
    ]
    tagged = [
        ("equal", row) for row in equal_pairs
    ] + [
        ("derive", row) for row in derive_candidates
    ]
    page = tagged[offset : offset + limit]
    end = offset + len(page)
    compact = {
        **_compact_evidence(result, samples),
        "equal_pairs": [row for kind, row in page if kind == "equal"],
        "derive_candidates": [row for kind, row in page if kind == "derive"],
        "relation_summary": {
            "equal_pair_count": len(equal_pairs),
            "derive_candidate_count": len(derive_candidates),
            "relation_count": len(tagged),
            "offset": offset,
            "returned": len(page),
            "omitted_before": min(offset, len(tagged)),
            "omitted_after": max(0, len(tagged) - end),
        },
    }
    if end < len(tagged):
        compact["relation_summary"]["next_relation_offset"] = end
    if "requested_fields" in result:
        compact["requested_fields"] = result["requested_fields"]
    return compact


def _compact_evidence(
    result: dict[str, object], samples: list[dict[str, object]]
) -> dict[str, object]:
    keys = (
        "status",
        "detail",
        "codec_source",
        "codec_path",
        "codec_sha256",
        "codec_chars",
        "capture_ids_used",
        "sample_count",
        "input_sample_count",
        "complete_sample_count",
        "partial_sample_count",
        "skipped_sample_count",
        "status_counts",
        "field_count",
        "unfocused_field_limit",
        "instruction",
    )
    compact = {key: result[key] for key in keys if key in result}
    for name in ("partial_samples", "skipped_samples"):
        reports = []
        for raw in result.get(name, [])[:3]:
            if not isinstance(raw, dict):
                continue
            index = raw.get("index")
            sample = (
                samples[index]
                if isinstance(index, int) and 0 <= index < len(samples)
                else {}
            )
            drift = raw.get("drift") if isinstance(raw.get("drift"), list) else []
            reports.append(
                {
                    "capture_id": sample.get("capture_id"),
                    "status": raw.get("status"),
                    "field_count": raw.get("field_count", 0),
                    "drift_hint": drift_hint(drift),
                }
            )
        if reports:
            compact[name] = reports
    return compact


def _compact_induction_result(result: dict[str, object]) -> dict[str, object]:
    keys = (
        "status",
        "reason",
        "detail",
        "unified",
        "template_count",
        "sample_count",
        "samples_used",
        "capture_ids_used",
        "structure_group_id",
        "codec_source",
        "codec_path",
        "codec_sha256",
        "codec_chars",
    )
    compact = {key: result[key] for key in keys if key in result}
    compact["form_summary"] = _compact_form_summary(result)
    compact["structural_summary"] = _compact_structural_summary(
        result.get("structural_decisions")
    )
    compact["hole_summary"] = _compact_induction_holes(result.get("region_digest"))
    return compact


def _compact_form_summary(result: dict[str, object]) -> dict[str, object]:
    raw_names = result.get("form_names")
    names = (
        [str(name) for name in raw_names if str(name)]
        if isinstance(raw_names, list)
        else []
    )
    count = int(result.get("form_count") or len(names))
    returned = [
        _short_text(name, limit=64) for name in names[:_COMPACT_INDUCTION_FORM_LIMIT]
    ]
    return {
        "count": count,
        "names": returned,
        "names_omitted": max(0, count - len(returned)),
    }


def _compact_structural_summary(value: object) -> dict[str, object]:
    if isinstance(value, list):
        decisions = [item for item in value if isinstance(item, dict)]
    elif isinstance(value, dict):
        decisions = [value]
    else:
        decisions = []
    by_decision = Counter(str(item.get("decision") or "unknown") for item in decisions)
    candidates = [
        _compact_structural_decision(item)
        for item in decisions[:_COMPACT_INDUCTION_DECISION_LIMIT]
    ]
    return {
        "decision_count": len(decisions),
        "decision_counts": dict(sorted(by_decision.items())),
        "candidates": candidates,
        "candidates_omitted": max(0, len(decisions) - len(candidates)),
    }


def _compact_structural_decision(decision: dict[str, object]) -> dict[str, object]:
    variants = decision.get("variants")
    variants = (
        [item for item in variants if isinstance(item, dict)]
        if isinstance(variants, list)
        else []
    )
    returned = [
        {
            key: value
            for key, value in {
                "form": (
                    _short_text(variant.get("form"), limit=64)
                    if variant.get("form") is not None
                    else None
                ),
                "samples": variant.get("samples"),
                "digest": (
                    _short_text(variant.get("digest"), limit=32)
                    if variant.get("digest") is not None
                    else None
                ),
                "dom": (
                    _short_json_value(variant.get("dom"), limit=128)
                    if variant.get("dom") is not None
                    else None
                ),
            }.items()
            if value is not None
        }
        for variant in variants[:_COMPACT_INDUCTION_VARIANT_LIMIT]
    ]
    field = str(decision.get("field") or "")
    return {
        key: value
        for key, value in {
            "cursor": _short_text(field, limit=128),
            "decision": (
                _short_text(decision["decision"], limit=32)
                if decision.get("decision") is not None
                else None
            ),
            "fallback": (
                _short_text(decision.get("fallback"), limit=32)
                if decision.get("fallback") is not None
                else None
            ),
            "reason": (
                _short_text(decision.get("reason"), limit=128)
                if decision.get("reason") is not None
                else None
            ),
            "prompt": (
                _short_text(decision.get("prompt"), limit=160)
                if decision.get("prompt") is not None
                else None
            ),
            "variant_count": len(variants),
            "variants": returned,
            "variants_omitted": max(0, len(variants) - len(returned)),
        }.items()
        if value not in (None, "")
    }


def _compact_induction_holes(value: object) -> dict[str, object]:
    roots = (
        [row for row in value if isinstance(row, dict)]
        if isinstance(value, list)
        else []
    )
    rows = list(_walk_region_rows(roots))
    kind_counts = Counter(str(row.get("kind") or "unknown") for row in rows)
    content_kind_counts = Counter(
        str(row.get("content_kind") or "none") for row in rows
    )
    role_counts = Counter(str(row.get("role") or "unknown") for row in rows)
    generic_rich = [
        row
        for row in rows
        if row.get("content_kind") == "rich_html"
        and _is_generic_profile_field(
            str(row.get("field_path") or row.get("field") or "")
        )
    ]
    optional = [row for row in rows if row.get("kind") == "opt"]
    return {
        "total": len(rows),
        "kind_counts": dict(sorted(kind_counts.items())),
        "content_kind_counts": dict(sorted(content_kind_counts.items())),
        "role_counts": dict(sorted(role_counts.items())),
        "generic_rich_review": _bounded_hole_candidates(generic_rich),
        "optional_review": _bounded_hole_candidates(optional),
    }


def _walk_region_rows(
    rows: list[dict[str, object]],
) -> Iterator[dict[str, object]]:
    for row in rows:
        yield row
        for key in ("item_fields", "body_fields"):
            children = row.get(key)
            if isinstance(children, list):
                yield from _walk_region_rows(
                    [child for child in children if isinstance(child, dict)]
                )
        forms = row.get("forms")
        if isinstance(forms, list):
            for form in forms:
                if not isinstance(form, dict) or not isinstance(
                    form.get("fields"), list
                ):
                    continue
                yield from _walk_region_rows(
                    [child for child in form["fields"] if isinstance(child, dict)]
                )


def _bounded_hole_candidates(rows: list[dict[str, object]]) -> dict[str, object]:
    candidates = [
        _compact_hole_candidate(row)
        for row in rows[:_COMPACT_INDUCTION_CANDIDATE_LIMIT]
    ]
    return {
        "count": len(rows),
        "candidates": candidates,
        "candidates_omitted": max(0, len(rows) - len(candidates)),
    }


def _compact_hole_candidate(row: dict[str, object]) -> dict[str, object]:
    cursor = str(row.get("field_path") or row.get("field") or "")
    return {
        key: value
        for key, value in {
            "cursor": _short_text(cursor, limit=128),
            "field": (
                _short_text(row["field"], limit=96)
                if row.get("field") is not None
                else None
            ),
            "kind": (
                _short_text(row["kind"], limit=24)
                if row.get("kind") is not None
                else None
            ),
            "content_kind": (
                _short_text(row.get("content_kind"), limit=24)
                if row.get("content_kind") is not None
                else None
            ),
            "role": (
                _short_text(row["role"], limit=48)
                if row.get("role") is not None
                else None
            ),
            "presence": row.get("presence"),
            "address": (
                _short_address(row.get("address"), limit=128)
                if row.get("address") is not None
                else None
            ),
        }.items()
        if value not in (None, "")
    }


def _short_json_value(value: object, *, limit: int) -> str:
    if isinstance(value, str):
        return _short_text(value, limit=limit)
    try:
        text = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError):
        text = str(value)
    return _short_text(text, limit=limit)


def _short_address(value: object, *, limit: int = 180) -> str:
    text = " ".join(str(value).split())
    if len(text) <= limit:
        return text
    head = (limit - 5) // 2
    return f"{text[:head]} ... {text[-(limit - head - 5):]}"


def _short_text(value: object, *, limit: int = _TEXT_LIMIT) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _detail(arguments: dict[str, object]) -> str:
    detail = str(arguments.get("detail") or "compact").strip().lower()
    if detail not in {"compact", "full"}:
        raise ValueError("detail must be compact or full")
    return detail


def _capture_ids(value: object, *, minimum: int) -> list[int] | None:
    if value is None:
        return None
    if not isinstance(value, list):
        raise ValueError("capture_ids must be a list of positive integers")
    if not minimum <= len(value) <= _MAX_CAPTURE_IDS:
        raise ValueError(
            f"capture_ids must contain {minimum}..{_MAX_CAPTURE_IDS} items"
        )
    capture_ids = [_required_int(item, "capture_ids item") for item in value]
    if len(set(capture_ids)) != len(capture_ids):
        raise ValueError("capture_ids must be unique")
    return capture_ids


def _profile_fields(value: object) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, list) or not 1 <= len(value) <= _MAX_PROFILE_FIELDS:
        raise ValueError(
            f"fields must contain 1..{_MAX_PROFILE_FIELDS} exact field paths"
        )
    fields: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("fields items must be non-empty strings")
        fields.append(item.strip())
    if len(set(fields)) != len(fields):
        raise ValueError("fields must be unique")
    return fields


def _selected_html_samples(
    context: Any,
    limit: int,
    capture_ids: list[int] | None,
) -> list[dict[str, object]]:
    if capture_ids is None:
        return _apex_html_samples(context, limit)
    return _apex_html_samples(context, limit, capture_ids=capture_ids[:limit])


def _sample_capture_ids(samples: list[dict[str, object]]) -> list[int]:
    return [
        int(sample["capture_id"])
        for sample in samples
        if isinstance(sample.get("capture_id"), int)
    ]


def _mixed_induction_groups_result(
    *,
    capture_ids_requested: list[int] | None,
    samples: list[dict[str, object]],
    groups: list[dict[str, object]],
) -> dict[str, object]:
    """Fail closed when selected captures do not prove one DOM/route structure."""

    compact_groups = [
        {
            key: group[key]
            for key in (
                "group_id",
                "route_pattern",
                "dom_shape_sha256",
                "capture_ids",
                "capture_count",
                "distinct_url_count",
                "recommended_capture_ids",
                "evidence_quality",
                "ready_for_induction",
            )
            if key in group
        }
        for group in groups
    ]
    mixed = len(compact_groups) > 1
    return {
        "status": "error",
        "error": (
            "mixed_structure_groups"
            if mixed
            else "insufficient_same_structure_samples"
        ),
        "reason": (
            "capture_ids_span_multiple_route_or_dom_structures"
            if mixed
            else "selected_captures_do_not_prove_one_route_and_dom_structure"
        ),
        "capture_ids_requested": list(capture_ids_requested or []),
        "capture_ids_used": _sample_capture_ids(samples),
        "induction_groups": compact_groups,
        "next_action": (
            "choose at least two different capture IDs from one same-structure group; if no group "
            "has two, fetch another successful HTML instance matching one route and DOM shape"
        ),
    }


def _apex_html_samples(
    context: Any,
    limit: int,
    *,
    capture_ids: list[int] | None = None,
) -> list[dict[str, object]]:
    if context.storage is None:
        return []
    query = (
        context.db.query(GetCapture, GetUrl, ContentTypeCode.name)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
        .filter(
            FullDomain.apex_domain_id == context.apex_domain_id,
            GetCapture.is_deleted.is_(False),
            GetCapture.http_status >= 200,
            GetCapture.http_status < 300,
            GetCapture.artifact_id.isnot(None),
        )
    )
    if capture_ids is not None:
        query = query.filter(GetCapture.id.in_(capture_ids))
    rows = (
        query.order_by(GetCapture.id.asc())
        .limit(len(capture_ids) if capture_ids is not None else max(limit * 3, limit))
        .all()
    )
    samples: list[dict[str, object]] = []
    for capture, url, content_type in rows:
        if not is_html_content_type(content_type or ""):
            continue
        html = _decoded_artifact(context, capture.artifact_id, content_type)
        if html is None:
            continue
        samples.append(
            {
                "capture_id": capture.id,
                "url": capture.final_url or url.original_url,
                "html": html,
            }
        )
    if capture_ids is not None:
        by_id = {int(sample["capture_id"]): sample for sample in samples}
        return [by_id[capture_id] for capture_id in capture_ids if capture_id in by_id][
            :limit
        ]
    return samples[:limit]


def _capture_html(context: Any, capture_id: int) -> str | None:
    row = (
        context.db.query(GetCapture, ContentTypeCode.name)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
        .filter(
            FullDomain.apex_domain_id == context.apex_domain_id,
            GetCapture.id == capture_id,
            GetCapture.is_deleted.is_(False),
        )
        .one_or_none()
    )
    if row is None:
        return None
    capture, content_type = row
    return _decoded_artifact(context, capture.artifact_id, content_type)


def _decoded_artifact(
    context: Any, artifact_id: int | None, content_type: str | None
) -> str | None:
    if artifact_id is None or context.storage is None:
        return None
    artifact = (
        context.db.query(Artifact)
        .filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False))
        .one_or_none()
    )
    if artifact is None:
        return None
    try:
        raw = context.storage.get_bytes(artifact.storage_path)
    except FileNotFoundError:
        return None
    decoded, decoded_ok, _ = _decode_with_charset_detection(
        raw, content_type=content_type or "text/html"
    )
    return decoded if decoded_ok and decoded is not None else None
