"""MCP provenance and projection rules for model-visible Codex records."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping

MODEL_VISIBLE_SOURCE_TOOL_NAMES = frozenset(
    {
        "list_reference_files",
        "read_draft_files",
        "read_reference_file",
        "search_reference_files",
    }
)
MODEL_VISIBLE_MODEL_AUTHORED_SOURCE_TOOL_NAMES = frozenset(
    {
        "patch_draft_files",
        "write_draft_files",
    }
)


def _payload_type(value: object) -> str:
    return str(value.get("type") or "") if isinstance(value, Mapping) else ""


def _payload_call_id(value: object) -> str:
    return str(value.get("call_id") or "") if isinstance(value, Mapping) else ""


def _mcp_invocation_tool_and_arguments(
    invocation: object,
) -> tuple[str, Mapping[str, object]] | None:
    """Return one host-recorded Aichiver MCP invocation, value-free on fail."""

    if not isinstance(invocation, Mapping):
        return None
    tool = _recorded_aichiver_tool_name(
        invocation,
        allowed_names=MODEL_VISIBLE_MODEL_AUTHORED_SOURCE_TOOL_NAMES,
    )
    if not tool:
        return None
    arguments = invocation.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            return None
    if not isinstance(arguments, Mapping):
        return None
    return tool, arguments


def _recorded_aichiver_tool_name(
    invocation: Mapping[str, object],
    *,
    allowed_names: frozenset[str],
) -> str:
    """Resolve only an invocation owned by the isolated Aichiver MCP."""

    server = str(invocation.get("server") or "").strip()
    if server and server != "aichiver":
        return ""
    raw_tool = str(invocation.get("tool") or "").strip()
    for name in allowed_names:
        if raw_tool == name:
            # Current Codex recorder rows omit ``server`` for the single MCP
            # configured in the isolated CODEX_HOME. Exact unqualified names
            # remain compatible with that host-proven surface.
            return name
        if raw_tool == f"mcp__aichiver__{name}":
            return name
    return ""


def _split_model_authored_source_arguments(
    tool: str,
    arguments: Mapping[str, object],
) -> tuple[tuple[str, ...], dict[object, object]]:
    """Split schema-declared source leaves from strict invocation metadata."""

    files = arguments.get("files")
    if not isinstance(files, list):
        return (), dict(arguments)
    selected: list[str] = []
    projected_files: list[object] = []
    for item in files:
        if not isinstance(item, Mapping):
            projected_files.append(item)
            continue
        projected_item: dict[object, object] = dict(item)
        if tool == "write_draft_files":
            content = item.get("content")
            if isinstance(content, str) and content:
                selected.append(content)
                projected_item.pop("content", None)
            projected_files.append(projected_item)
            continue
        if tool != "patch_draft_files":
            projected_files.append(projected_item)
            continue
        replacements = item.get("replacements")
        if not isinstance(replacements, list):
            projected_files.append(projected_item)
            continue
        projected_replacements: list[object] = []
        for replacement in replacements:
            if not isinstance(replacement, Mapping):
                projected_replacements.append(replacement)
                continue
            projected_replacement: dict[object, object] = dict(replacement)
            for key in ("old", "new"):
                fragment = replacement.get(key)
                if isinstance(fragment, str) and fragment:
                    selected.append(fragment)
                    projected_replacement.pop(key, None)
            projected_replacements.append(projected_replacement)
        projected_item["replacements"] = projected_replacements
        projected_files.append(projected_item)
    projection: dict[object, object] = dict(arguments)
    projection["files"] = projected_files
    return tuple(selected), projection


def _rollout_model_authored_source_invocations(
    events: Iterable[object],
) -> dict[int, tuple[tuple[str, Mapping[str, object]], ...]]:
    """Bind host-recorded mutation completions to their enclosing call.

    A rejected write still contains model-authored source in its invocation
    arguments. The host-owned ``mcp_tool_call_end`` record proves that those
    schema leaves came from the Aichiver mutation call regardless of whether
    the broker returned ``Ok`` or ``Err``. Results remain strict at the
    model-visible output boundary.
    """

    proven: dict[int, list[tuple[str, Mapping[str, object]]]] = {}
    active_event_index: int | None = None
    active_call_id = ""
    for event_index, event in enumerate(events):
        if not isinstance(event, Mapping):
            continue
        if event.get("type") == "response_item":
            payload = event.get("payload")
            if _payload_type(payload) == "custom_tool_call":
                active_event_index = None
                active_call_id = ""
                if (
                    isinstance(payload, Mapping)
                    and str(payload.get("name") or "") == "exec"
                    and _payload_call_id(payload)
                ):
                    active_event_index = event_index
                    active_call_id = _payload_call_id(payload)
                continue
            if (
                _payload_type(payload) == "custom_tool_call_output"
                and _payload_call_id(payload) == active_call_id
            ):
                active_event_index = None
                active_call_id = ""
            continue
        if event.get("type") != "event_msg" or active_event_index is None:
            continue
        payload = event.get("payload")
        if (
            not isinstance(payload, Mapping)
            or payload.get("type") != "mcp_tool_call_end"
        ):
            continue
        result = payload.get("result")
        if not isinstance(result, Mapping) or ("Ok" in result) == ("Err" in result):
            continue
        invocation = _mcp_invocation_tool_and_arguments(payload.get("invocation"))
        if invocation is not None:
            proven.setdefault(active_event_index, []).append(invocation)
    return {index: tuple(items) for index, items in proven.items()}


def _stable_json_fingerprint(value: object) -> str | None:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError):
        return None


def _rollout_mcp_result_provenance(
    events: Iterable[object],
) -> dict[str, frozenset[bool]]:
    """Index exact host-recorded MCP results by their model-visible value.

    Unified ``exec`` batches several MCP calls into one outer output item. The
    host's ``mcp_tool_call_end`` records are the only trustworthy way to split
    that batch; custom-tool input alone is model-authored and cannot grant a
    trusted-source exemption.
    """

    statuses: dict[str, set[bool]] = {}
    for event in events:
        if not isinstance(event, Mapping) or event.get("type") != "event_msg":
            continue
        payload = event.get("payload")
        if (
            not isinstance(payload, Mapping)
            or payload.get("type") != "mcp_tool_call_end"
        ):
            continue
        invocation = payload.get("invocation")
        result = payload.get("result")
        if not isinstance(invocation, Mapping) or not isinstance(result, Mapping):
            continue
        for key in ("Ok", "Err"):
            if key not in result:
                continue
            fingerprint = _stable_json_fingerprint(result[key])
            if fingerprint is not None:
                statuses.setdefault(fingerprint, set()).add(
                    key == "Ok"
                    and bool(
                        _recorded_aichiver_tool_name(
                            invocation,
                            allowed_names=MODEL_VISIBLE_SOURCE_TOOL_NAMES,
                        )
                    )
                )
            break
    return {fingerprint: frozenset(values) for fingerprint, values in statuses.items()}


def _split_rollout_custom_output(
    payload: Mapping[str, object],
    *,
    result_provenance: Mapping[str, frozenset[bool]],
) -> tuple[list[object], list[object], bool]:
    """Split a composite ``exec`` result into strict/source-audited values.

    The unified ``exec`` wire returns one output block per batched MCP call: a
    non-JSON preamble block plus one JSON block per call, each carrying a
    single result object. A simpler shape carries one JSON block whose text is
    a list of results. The final boolean reports whether any structured host
    result was recognized; unknown or mixed provenance stays strict.
    """

    output = payload.get("output")
    if not isinstance(output, list):
        return [], [], False
    nested: list[object] = []
    wrapper_blocks: list[object] = []
    recognized = False
    for block in output:
        decoded: object | None = None
        if isinstance(block, Mapping):
            text = block.get("text")
            if isinstance(text, str):
                try:
                    decoded = json.loads(text)
                except json.JSONDecodeError:
                    decoded = None
        if isinstance(decoded, list):
            nested.extend(decoded)
            recognized = True
            continue
        if isinstance(decoded, Mapping):
            nested.append(decoded)
            recognized = True
            continue
        wrapper_blocks.append(block)
    if not recognized:
        return [], [], False

    strict: list[object] = []
    trusted: list[object] = []
    for item in nested:
        fingerprint = _stable_json_fingerprint(item)
        statuses = result_provenance.get(fingerprint or "", frozenset())
        if statuses == frozenset({True}):
            trusted.append(item)
        else:
            strict.append(item)
    if wrapper_blocks:
        wrapper = dict(payload)
        wrapper["output"] = wrapper_blocks
        strict.append(wrapper)
    return strict, trusted, True


def _is_trusted_reference_mcp_item(item: Mapping[str, object]) -> bool:
    for key in ("name", "tool"):
        raw_name = str(item.get(key) or "")
        if _recorded_aichiver_tool_name(
            {
                "server": item.get("server"),
                "tool": raw_name,
            },
            allowed_names=MODEL_VISIBLE_SOURCE_TOOL_NAMES,
        ):
            return True
    dispatcher = str(item.get("tool") or item.get("name") or "")
    if dispatcher != "call_tool":
        return False
    arguments = item.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            return False
    if not isinstance(arguments, Mapping):
        return False
    return bool(
        _recorded_aichiver_tool_name(
            {
                "server": item.get("server"),
                "tool": arguments.get("name"),
            },
            allowed_names=MODEL_VISIBLE_SOURCE_TOOL_NAMES,
        )
    )


def _model_authored_source_mcp_item(
    item: Mapping[str, object],
) -> tuple[str, Mapping[str, object]] | None:
    """Resolve a completed CLI MCP item to an actual mutation invocation."""

    direct_names: set[str] = set()
    claimed_direct = False
    for key in ("name", "tool"):
        raw_tool = str(item.get(key) or "").strip()
        if not raw_tool or raw_tool == "call_tool":
            continue
        claimed_direct = True
        resolved = _recorded_aichiver_tool_name(
            {"server": item.get("server"), "tool": raw_tool},
            allowed_names=MODEL_VISIBLE_MODEL_AUTHORED_SOURCE_TOOL_NAMES,
        )
        if not resolved:
            return None
        direct_names.add(resolved)
    if claimed_direct:
        if len(direct_names) != 1:
            return None
        return _mcp_invocation_tool_and_arguments(
            {
                "server": item.get("server"),
                "tool": next(iter(direct_names)),
                "arguments": item.get("arguments"),
            }
        )
    dispatcher = str(item.get("tool") or item.get("name") or "")
    if dispatcher != "call_tool":
        return None
    arguments = item.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            return None
    if not isinstance(arguments, Mapping):
        return None
    return _mcp_invocation_tool_and_arguments(
        {
            "server": item.get("server"),
            "tool": arguments.get("name"),
            "arguments": arguments.get("arguments"),
        }
    )


def _mcp_item_succeeded(item: Mapping[str, object]) -> bool:
    """Require a completed CLI MCP result without any failure evidence."""

    status = str(item.get("status") or "").strip().casefold()
    if status in {"cancelled", "canceled", "error", "failed", "rejected"}:
        return False
    if item.get("error") not in (None, "", False, {}, []):
        return False
    if "result" not in item or item.get("result") is None:
        return False
    result = item.get("result")
    if isinstance(result, Mapping):
        if result.get("isError") is True:
            return False
        result_status = str(result.get("status") or "").strip().casefold()
        if result_status in {
            "cancelled",
            "canceled",
            "error",
            "failed",
            "rejected",
        }:
            return False
        if result.get("success") is False:
            return False
        if result.get("error") not in (None, "", False, {}, []):
            return False
        if "Err" in result and "Ok" not in result:
            return False
    return True


def _mcp_item_strict_projection(
    item: Mapping[str, object],
    selected: Mapping[str, object],
    strict_arguments: Mapping[object, object],
) -> dict[str, object]:
    """Replace only the structured argument field with its strict metadata."""

    projection = dict(selected)
    if "arguments" not in projection:
        return projection
    dispatcher = str(item.get("tool") or item.get("name") or "")
    if dispatcher != "call_tool":
        projection["arguments"] = dict(strict_arguments)
        return projection
    outer_arguments = item.get("arguments")
    if isinstance(outer_arguments, str):
        try:
            outer_arguments = json.loads(outer_arguments)
        except json.JSONDecodeError:
            outer_arguments = None
    if not isinstance(outer_arguments, Mapping):
        return projection
    projected_outer = dict(outer_arguments)
    projected_outer["arguments"] = dict(strict_arguments)
    projection["arguments"] = projected_outer
    return projection
