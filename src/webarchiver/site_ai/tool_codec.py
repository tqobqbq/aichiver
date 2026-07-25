from __future__ import annotations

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

from webarchiver.db.models import (
    Artifact,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    GetUrl,
)
from webarchiver.replay.render_interpretation import _decode_with_charset_detection
from webarchiver.site_ai.codec_governance import prepare_codec_template
from webarchiver.site_ai.drift_hints import drift_hint
from webarchiver.site_ai.induction_groups import induction_capture_groups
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
from webarchiver.site_ai.tool_queries_support import (
    _bounded_int,
    _required_int,
    _required_text,
)

_MAX_CAPTURE_IDS = 30
_MAX_PROFILE_FIELDS = 12
_COMPACT_PROFILE_PAGE_SIZE = min(6, SHARED_MARKUP_PAGE_SIZE)
_COMPACT_PROFILE_ALERT_LIMIT = 6
_COMPACT_RELATION_PAGE_SIZE = 12
_COMPACT_RELATION_MAX_PAGE_SIZE = 40
_COMPACT_VALIDATION_FIELD_LIMIT = 16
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
            "detail": detail,
        }
        codec_html = result.get("codec_html")
        if isinstance(codec_html, str):
            result.update(_codec_reference(codec_html, source="induced"))
        if output is not None and result.get("status") == "ok":
            if not (isinstance(codec_html, str) and codec_html):
                raise RuntimeError("successful induction did not produce codec_html")
            root_fd, relative, relative_text, overwrite = output
            _atomic_write_codec(root_fd, relative, codec_html, overwrite=overwrite)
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
    root_fd: int, relative: Path, codec_html: str, *, overwrite: bool
) -> None:
    payload = codec_html.encode("utf-8")
    parent_fd = _open_output_parent(root_fd, relative)
    temporary = ""
    try:
        _validate_output_target(
            parent_fd, relative.name, relative.as_posix(), overwrite=overwrite
        )
        fd, temporary = _create_codec_temp(parent_fd, relative.name)
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fchmod(handle.fileno(), 0o644)
            os.fsync(handle.fileno())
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
            "text_fixed_point": to_codec_html(from_codec_html(after)) == after,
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

    raw_path = _required_text(arguments.get("codec_path"), "codec_path")
    if not raw_path.endswith(".codec.html"):
        raise ValueError("codec_path must name a .codec.html file")
    codec_html, reference = _codec_source(context, {"codec_path": raw_path})
    template = from_codec_html(codec_html)
    actions = arguments.get("field_actions", [])
    if not isinstance(actions, list):
        raise ValueError("field_actions must be a list")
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
        }:
            raise ValueError(
                "field action must be one of rename, opaque, unopaque, noextract, "
                "volatile, derive_identity, assert_scope"
            )
        requested = _required_text(raw_action.get("field"), "field_actions.field")
        paths = _codec_hole_paths(template)
        path, hole = _resolve_codec_hole(paths, requested)
        old_field = hole.field
        if action == "rename":
            new_field = _required_text(
                raw_action.get("new_field"), "field_actions.new_field"
            )
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", new_field):
                raise ValueError("new_field must be a marker-safe [A-Za-z0-9_.-] token")
            if new_field == old_field:
                raise ValueError("new_field must differ from the existing field")
            if sum(candidate.field == old_field for candidate in template.walk_holes()) != 1:
                raise ValueError(
                    f"rename requires a unique codec field; {old_field!r} appears more than once"
                )
            _replace_codec_field_references(template, old_field, new_field)
            applied.append({"action": action, "path": path, "old_field": old_field, "new_field": new_field})
        elif action == "opaque":
            hole.opaque = True
            hole.default = False
            hole.volatile = False
            hole.derive = None
            applied.append({"action": action, "path": path, "field": old_field})
            # An identity-derived copy carries the same value as its source:
            # confirmed-boilerplate source means the copy is boilerplate too.
            # Cascade so opaque never strands a dangling derive reference.
            for dependent_path, dependent in _codec_hole_paths(template).items():
                if (
                    dependent is not hole
                    and isinstance(dependent.derive, list)
                    and len(dependent.derive) == 2
                    and dependent.derive[0] == "identity"
                    and isinstance(dependent.derive[1], dict)
                    and dependent.derive[1].get("field") == old_field
                ):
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
                    f"field {requested!r} is not a scope; assert_scope requires a scope node"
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
                    f"field {requested!r} is not a scope; noextract requires a bounded scope node"
                )
            hole.extract = False
            applied.append({"action": action, "path": path, "field": old_field})
        elif action == "volatile":
            hole.volatile = True
            hole.default = False
            hole.opaque = False
            hole.derive = None
            applied.append({"action": action, "path": path, "field": old_field})
        else:
            source = _required_text(
                raw_action.get("source_field"),
                "field_actions.source_field",
            )
            _source_path, source_hole = _resolve_codec_hole(paths, source)
            source_field = source_hole.field
            if source_field == old_field:
                raise ValueError("derive_identity source_field must differ from field")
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

    raw_relations = arguments.get("equal_relations", [])
    if raw_relations not in (None, []):
        if not isinstance(raw_relations, list):
            raise ValueError("equal_relations must be a list")
        if len(raw_relations) > _EDIT_CODEC_ACTION_LIMIT:
            raise ValueError(
                f"equal_relations exceeds the {_EDIT_CODEC_ACTION_LIMIT}-relation limit"
            )
        capture_ids = _capture_ids(arguments.get("capture_ids"), minimum=2)
        samples = _selected_html_samples(
            context,
            len(capture_ids),
            capture_ids,
        )
        if len(samples) != len(capture_ids):
            raise ValueError("equal_relations requires every requested capture_id")
        plan = compile_codec_html(to_codec_html(template), cache=False)
        extracted_rows = [
            assert_extract(plan, str(sample.get("html") or "")).extracted
            for sample in samples
        ]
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
            values = [_codec_value(row, source_field) for row in extracted_rows]
            target_values = [_codec_value(row, target_field) for row in extracted_rows]
            if any(value is None for value in (*values, *target_values)):
                raise ValueError(
                    f"equal relation {source_field!r} -> {target_field!r} is absent from at least one capture"
                )
            if not all(value == target_value for value, target_value in zip(values, target_values)):
                raise ValueError(
                    f"equal relation {source_field!r} -> {target_field!r} is not exact on every capture"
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

    contract_patch = arguments.get("contract")
    if contract_patch is not None:
        if not isinstance(contract_patch, dict):
            raise ValueError("contract must be an object")
        unknown = sorted(set(contract_patch) - _EDIT_CODEC_CONTRACT_KEYS)
        if unknown:
            raise ValueError(f"contract contains unsupported keys: {unknown}")
        for key, value in contract_patch.items():
            if not isinstance(value, (dict, list)):
                raise ValueError(f"contract.{key} must be an object or list")
            template.meta[key] = value

    _prune_dangling_derive_rules(template)
    prepared = prepare_codec_template(
        template,
        apex_hostname=str(getattr(context, "apex_hostname", "") or "") or None,
    )
    after = to_codec_html(prepared)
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


def _codec_hole_paths(template: Any) -> dict[str, Any]:
    paths: dict[str, Any] = {}

    def visit(current: Any, prefix: str) -> None:
        for hole in current.parts:
            if isinstance(hole, str):
                continue
            path = f"{prefix}/{hole.field}" if prefix else hole.field
            paths[path] = hole
            for child in (hole.item, hole.separator, hole.body):
                if child is not None:
                    visit(child, path)
            for name, arm in hole.arms or ():
                visit(arm, f"{path}/{name}")

    visit(template, "")
    return paths


def _resolve_codec_hole(paths: dict[str, Any], requested: str) -> tuple[str, Any]:
    if requested in paths:
        return requested, paths[requested]
    matches = [(path, hole) for path, hole in paths.items() if hole.field == requested]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ValueError(f"codec hole not found: {requested}")
    raise ValueError(
        f"codec hole {requested!r} is ambiguous; use one exact path: "
        + ", ".join(path for path, _hole in matches[:8])
    )


def _replace_codec_field_references(template: Any, old: str, new: str) -> None:
    template.meta = _replace_codec_field_value(template.meta, old, new)
    for hole in template.walk_holes():
        if hole.field == old:
            hole.field = new
        if hole.derive is not None:
            hole.derive = _replace_codec_field_value(hole.derive, old, new)
        if hole.embedded_align is not None:
            hole.embedded_align = _replace_codec_field_value(
                hole.embedded_align,
                old,
                new,
            )


def _replace_codec_field_value(value: Any, old: str, new: str) -> Any:
    if isinstance(value, list):
        for index, item in enumerate(value):
            value[index] = _replace_codec_field_value(item, old, new)
        return value
    if isinstance(value, dict):
        for key in list(value):
            replacement = new if key == old else key
            item = value.pop(key)
            value[replacement] = _replace_codec_field_value(item, old, new)
        return value
    return new if value == old else value


def _codec_value(record: object, field: str) -> object:
    if isinstance(record, dict):
        if field in record:
            return record[field]
        for value in record.values():
            found = _codec_value(value, field)
            if found is not None:
                return found
    elif isinstance(record, list):
        for value in record:
            found = _codec_value(value, field)
            if found is not None:
                return found
    return None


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
        elif any(
            isinstance(page.get("quality"), dict)
            and bool(page["quality"].get("has_unexplained_residual"))
            for page in pages
        ):
            response["reason"] = "unexplained_residual_must_be_declared"
    return response if detail == "full" else _compact_validation_response(response)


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


def _merge_page_codecs(arguments: dict[str, object]) -> dict[str, object]:
    codecs = arguments.get("codecs")
    form_names = arguments.get("form_names")
    if not isinstance(codecs, list) or not all(
        isinstance(item, str) and item.strip() for item in codecs
    ):
        return {
            "status": "error",
            "error": "invalid_arguments",
            "message": "codecs must be a list of codec.html strings",
        }
    if not isinstance(form_names, list) or not all(
        isinstance(item, str) and item.strip() for item in form_names
    ):
        return {
            "status": "error",
            "error": "invalid_arguments",
            "message": "form_names must be a list of form name strings",
        }
    return merge_page_codecs(codecs, form_names)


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
    result = scan_codec_relations(codec_html, samples)
    fields = _profile_fields(arguments.get("fields"))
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
    for key in ("requested_fields", "missing_fields"):
        if key in result:
            compact[key] = result[key]
    return compact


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
