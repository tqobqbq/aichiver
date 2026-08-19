"""Codex rollout and JSONL model-visibility projections."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from uuid import UUID

from .aggregate import (
    _audit_copy,
    _audit_from_counts,
    _category_counts,
    _detector_counts,
    _non_negative_int,
    _source_class_counts,
    merge_model_visibility_audits,
)
from .models import _MODEL_VISIBILITY_STRICT_SOURCE_CLASS
from .mcp import (
    _is_trusted_reference_mcp_item,
    _mcp_item_strict_projection,
    _mcp_item_succeeded,
    _model_authored_source_mcp_item,
    _payload_type,
    _rollout_mcp_result_provenance,
    _rollout_model_authored_source_invocations,
    _split_model_authored_source_arguments,
    _split_rollout_custom_output,
)
from .python_source import _proven_contextvar_names
from .scan import (
    _audit_model_visible_value,
    _model_visible_text,
    audit_model_visible_model_authored_source_value,
    audit_model_visible_source_value,
)


def audit_codex_rollout(
    codex_home: str | Path | None,
    session_id: object,
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None = None,
    allowed_literals: Iterable[object] = (),
    required: bool = False,
) -> dict[str, object]:
    """Scan every actual conversation item in one isolated Codex rollout.

    ``response_item`` is the canonical model conversation boundary.  It
    includes CLI-injected system/developer/user bootstrap messages as well as
    assistant calls and tool results, so all roles must be audited.  Sibling
    ``session_meta``, ``world_state``, and ``turn_context`` rows are internal
    recorder state, not additional messages; auditing them would report paths
    that were never sent unless they also occur in a ``response_item``.

    A successful host ``mcp_tool_call_end`` record may additionally prove the
    schema-declared source leaves of a draft write/patch. Only those leaves use
    the model-authored-source scan; the surrounding call and every other role
    or tool result remain strict. Missing provenance therefore fails closed to
    the strict path.
    """

    raw_session_id = str(session_id or "").strip().casefold()
    if not raw_session_id:
        # No session means the model process never started, so there is no
        # conversation boundary to prove or audit unless a completed provider
        # attempt claims that a model ran.
        counts = Counter({"scan_unavailable": 1}) if required else Counter()
        return _audit_from_counts(counts, checked_chars=0, checked_sources=0)
    try:
        normalized_session_id = str(UUID(raw_session_id))
    except (ValueError, AttributeError):
        return _audit_from_counts(
            Counter({"scan_unavailable": 1}),
            checked_chars=0,
            checked_sources=0,
        )
    if raw_session_id != normalized_session_id:
        return _audit_from_counts(
            Counter({"scan_unavailable": 1}),
            checked_chars=0,
            checked_sources=0,
        )
    if codex_home is None:
        return _audit_from_counts(
            Counter({"scan_unavailable": 1}),
            checked_chars=0,
            checked_sources=0,
        )
    try:
        sessions_root = (Path(codex_home).expanduser() / "sessions").resolve(
            strict=False
        )
    except (OSError, RuntimeError, TypeError, ValueError):
        return _audit_from_counts(
            Counter({"scan_unavailable": 1}),
            checked_chars=0,
            checked_sources=0,
        )
    if not sessions_root.is_dir():
        return _audit_from_counts(
            Counter({"scan_unavailable": 1}),
            checked_chars=0,
            checked_sources=0,
        )
    candidates: list[Path] = []
    try:
        for candidate in sessions_root.rglob(f"*-{normalized_session_id}.jsonl"):
            if candidate.is_symlink():
                continue
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(sessions_root)
            if resolved.is_file():
                candidates.append(resolved)
    except (OSError, ValueError):
        return _audit_from_counts(
            Counter({"scan_unavailable": 1}),
            checked_chars=0,
            checked_sources=0,
        )
    if len(candidates) > 1:
        return _audit_from_counts(
            Counter({"scan_unavailable": 1}),
            checked_chars=0,
            checked_sources=0,
        )
    if not candidates:
        return _audit_from_counts(
            Counter({"scan_unavailable": 1}),
            checked_chars=0,
            checked_sources=0,
        )

    visible_items: list[object] = []
    trusted_source_items: list[object] = []
    model_authored_source_items: list[object] = []
    precomputed_audits: list[Mapping[str, object]] = []
    events: list[object] = []
    response_item_count = 0
    counts: Counter[str] = Counter()
    try:
        with candidates[0].open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    counts["scan_unavailable"] += 1
                    continue
                if not isinstance(event, Mapping):
                    counts["scan_unavailable"] += 1
                    continue
                events.append(event)
    except (OSError, UnicodeError):
        counts["scan_unavailable"] += 1
    result_provenance = _rollout_mcp_result_provenance(events)
    mutation_provenance = _rollout_model_authored_source_invocations(events)
    for event_index, event in enumerate(events):
        if event.get("type") != "response_item":
            continue
        response_item_count += 1
        payload = _rollout_model_visible_payload(event.get("payload"))
        mutation_invocations = mutation_provenance.get(event_index, ())
        if mutation_invocations and isinstance(payload, Mapping):
            source_values: list[str] = []
            strict_argument_projections: list[object] = []
            for tool, arguments in mutation_invocations:
                sources, strict_arguments = _split_model_authored_source_arguments(
                    tool,
                    arguments,
                )
                source_values.extend(sources)
                strict_argument_projections.append(strict_arguments)
            if source_values:
                envelope = dict(payload)
                raw_input = envelope.pop("input", None)
                visible_items.append(envelope)
                visible_items.extend(strict_argument_projections)
                if isinstance(raw_input, str):
                    precomputed_audits.append(
                        _audit_strict_text_with_source_assignment_exemptions(
                            raw_input,
                            source_values,
                            forbidden_values=forbidden_values,
                            allowed_literals=allowed_literals,
                        )
                    )
                elif raw_input is not None:
                    visible_items.append(raw_input)
                model_authored_source_items.extend(source_values)
                continue
        if _payload_type(payload) == "custom_tool_call_output":
            strict, trusted, structured = _split_rollout_custom_output(
                payload,
                result_provenance=result_provenance,
            )
            if structured:
                visible_items.extend(strict)
                trusted_source_items.extend(trusted)
                continue
        visible_items.append(payload)
    if response_item_count == 0:
        counts["scan_unavailable"] += 1
        return _audit_from_counts(
            counts,
            checked_chars=0,
            checked_sources=0,
        )
    audits: list[Mapping[str, object]] = list(precomputed_audits)
    if visible_items:
        audits.append(
            _audit_model_visible_value(
                visible_items,
                forbidden_values=forbidden_values,
                allowed_literals=allowed_literals,
                source_class=_MODEL_VISIBILITY_STRICT_SOURCE_CLASS,
                additional_proven_contextvars=_proven_contextvar_names(
                    trusted_source_items
                ),
            )
        )
    if trusted_source_items:
        audits.append(
            audit_model_visible_source_value(
                trusted_source_items,
                forbidden_values=forbidden_values,
                allowed_literals=allowed_literals,
            )
        )
    if model_authored_source_items:
        audits.append(
            audit_model_visible_model_authored_source_value(
                model_authored_source_items,
                forbidden_values=forbidden_values,
                allowed_literals=allowed_literals,
            )
        )
    return merge_model_visibility_audits(
        _audit_from_counts(counts, checked_chars=0, checked_sources=0),
        *audits,
    )


_ROLLOUT_INTERNAL_PAYLOAD_KEYS = frozenset(
    {
        # Provider bookkeeping is stored beside the conversation item but is
        # not part of the item supplied to the model.
        "internal_chat_message_metadata_passthrough",
        # Reasoning ciphertext is an at-rest provider representation.  A
        # plaintext summary, when present, remains audited.
        "encrypted_content",
    }
)


def _rollout_model_visible_payload(value: object) -> object:
    """Remove only documented recorder-only fields from a response item."""

    if isinstance(value, Mapping):
        return {
            str(key): _rollout_model_visible_payload(item)
            for key, item in value.items()
            if str(key) not in _ROLLOUT_INTERNAL_PAYLOAD_KEYS
        }
    if isinstance(value, list):
        return [_rollout_model_visible_payload(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_rollout_model_visible_payload(item) for item in value)
    return value


def _model_authored_source_representations(source: str) -> tuple[str, ...]:
    encoded = json.dumps(source, ensure_ascii=False)[1:-1]
    ascii_encoded = json.dumps(source, ensure_ascii=True)[1:-1]
    single_quoted_encoded = (
        source.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    return tuple(
        representation
        for representation in dict.fromkeys(
            (source, encoded, ascii_encoded, single_quoted_encoded)
        )
        if representation
    )


def _audit_strict_text_with_source_assignment_exemptions(
    text: str,
    source_values: Iterable[str],
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None,
    allowed_literals: Iterable[object],
) -> dict[str, object]:
    """Keep a raw call strict except proven source-only assignment findings."""

    audit = _audit_model_visible_value(
        text,
        forbidden_values=forbidden_values,
        allowed_literals=allowed_literals,
        source_class=_MODEL_VISIBILITY_STRICT_SOURCE_CLASS,
    )
    source_occurrences = Counter(str(item) for item in source_values if item)
    exemption_count = 0
    for source, structured_occurrences in source_occurrences.items():
        represented_occurrences = max(
            (
                text.count(representation)
                for representation in _model_authored_source_representations(source)
            ),
            default=0,
        )
        if not represented_occurrences:
            continue
        source_audit = _audit_model_visible_value(
            source,
            forbidden_values=None,
            allowed_literals=(),
            source_class=_MODEL_VISIBILITY_STRICT_SOURCE_CLASS,
        )
        per_source = _detector_counts(source_audit).get(
            "credential_assignment",
            0,
        )
        exemption_count += per_source * min(
            represented_occurrences,
            structured_occurrences,
        )
    return _remove_credential_assignment_findings(audit, exemption_count)


def _remove_credential_assignment_findings(
    audit: Mapping[str, object],
    exemption_count: int,
) -> dict[str, object]:
    categories = _category_counts(audit)
    detectors = _detector_counts(audit)
    removed = min(
        max(0, int(exemption_count)),
        detectors.get("credential_assignment", 0),
        categories.get("credential_or_connection_string", 0),
    )
    if not removed:
        return _audit_copy(audit)
    detectors["credential_assignment"] -= removed
    categories["credential_or_connection_string"] -= removed
    return _audit_from_counts(
        categories,
        detector_counts=detectors,
        source_class_counts=_source_class_counts(audit),
        checked_chars=_non_negative_int(audit.get("checked_chars")),
        checked_sources=_non_negative_int(audit.get("checked_sources")),
    )


def audit_codex_jsonl_model_visible_output(
    stdout: object,
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None = None,
    allowed_literals: Iterable[object] = (),
) -> dict[str, object]:
    """Audit model-visible values in ``codex exec --json`` output.

    The JSONL stream is a user-facing projection of the conversation, not the
    conversation itself.  In particular, ``file_change`` items are synthesized
    from Codex's ``patch_apply_end`` observer event and contain canonical host
    paths even when the model supplied a draft-relative patch.  Those path
    fields are neither returned to the model nor present in the canonical
    rollout ``response_item`` records, which are audited separately by
    :func:`audit_codex_rollout`.

    Agent messages and the substantive portions of command/tool items remain
    fully audited.  Malformed non-JSON lines are audited verbatim so a broken
    stream cannot bypass the boundary.
    """

    visible_items: list[object] = []
    trusted_source_items: list[object] = []
    model_authored_source_items: list[object] = []
    precomputed_audits: list[Mapping[str, object]] = []
    for line in _model_visible_text(stdout).splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            visible_items.append(line)
            continue
        if not isinstance(event, Mapping):
            visible_items.append(event)
            continue
        if event.get("type") in {"error", "turn.failed"}:
            visible_items.append(
                _selected_mapping_values(
                    event,
                    ("error", "message", "details"),
                )
            )
            continue
        if event.get("type") != "item.completed":
            continue
        item = event.get("item")
        if not isinstance(item, Mapping):
            continue
        item_type = str(item.get("type") or "")
        if item_type == "agent_message":
            visible_items.append(_selected_mapping_values(item, ("text", "content")))
            continue
        if item_type == "file_change":
            # ``changes[*].path`` is CLI observer metadata.  Patch arguments
            # and the actual custom-tool result live in rollout response items
            # and are therefore still covered by ``audit_codex_rollout``.
            visible_items.append(
                _selected_mapping_values(
                    item,
                    ("error", "message", "stdout", "stderr"),
                )
            )
            continue
        selected = _selected_mapping_values(
            item,
            (
                "arguments",
                "input",
                "result",
                "output",
                "content",
                "error",
                "message",
                "text",
                "command",
                "cmd",
                "aggregated_output",
                "stdout",
                "stderr",
            ),
        )
        mutation_invocation = (
            _model_authored_source_mcp_item(item)
            if item_type == "mcp_tool_call"
            else None
        )
        if mutation_invocation is not None:
            tool, arguments = mutation_invocation
            source_values, strict_arguments = _split_model_authored_source_arguments(
                tool, arguments
            )
            if source_values:
                model_authored_source_items.extend(source_values)
                strict_selected = _mcp_item_strict_projection(
                    item,
                    selected,
                    strict_arguments,
                )
                raw_input = strict_selected.pop("input", None)
                if isinstance(raw_input, str):
                    precomputed_audits.append(
                        _audit_strict_text_with_source_assignment_exemptions(
                            raw_input,
                            source_values,
                            forbidden_values=forbidden_values,
                            allowed_literals=allowed_literals,
                        )
                    )
                elif raw_input is not None:
                    visible_items.append(raw_input)
                visible_items.append(strict_selected)
            else:
                visible_items.append(selected)
        elif (
            item_type == "mcp_tool_call"
            and _mcp_item_succeeded(item)
            and _is_trusted_reference_mcp_item(item)
        ):
            strict_selected = dict(selected)
            trusted_result = strict_selected.pop("result", None)
            visible_items.append(strict_selected)
            if trusted_result is not None:
                trusted_source_items.append(trusted_result)
        else:
            visible_items.append(selected)
    audits = [
        *precomputed_audits,
        _audit_model_visible_value(
            visible_items,
            forbidden_values=forbidden_values,
            allowed_literals=allowed_literals,
            source_class=_MODEL_VISIBILITY_STRICT_SOURCE_CLASS,
            additional_proven_contextvars=_proven_contextvar_names(
                trusted_source_items
            ),
        ),
    ]
    if trusted_source_items:
        audits.append(
            audit_model_visible_source_value(
                trusted_source_items,
                forbidden_values=forbidden_values,
                allowed_literals=allowed_literals,
            )
        )
    if model_authored_source_items:
        audits.append(
            audit_model_visible_model_authored_source_value(
                model_authored_source_items,
                forbidden_values=forbidden_values,
                allowed_literals=allowed_literals,
            )
        )
    return merge_model_visibility_audits(*audits)


def _selected_mapping_values(
    value: Mapping[str, object],
    keys: Iterable[str],
) -> dict[str, object]:
    return {key: value[key] for key in keys if key in value}
