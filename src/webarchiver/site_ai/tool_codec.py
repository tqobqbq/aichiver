"""Bounded, handle-based authoring tools for the optional template-tree codec.

The codec is an implementation aid inside an arbitrary Site-AI package tree,
never a package manifest or a crawler/file binding.  Full live HTML remains in
the broker's in-memory response cache; model calls pass opaque handles and
receive bounded summaries while codec bytes are written through draft CAS.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from typing import Any

from webarchiver.site_ai.template_tree.tool import (
    assert_codec,
    induce_page_codec as _induce_page_codec,
    merge_page_codecs as _merge_page_codecs,
    profile_codec_holes,
    render_codec_preview,
    scan_codec_relations,
)
from webarchiver.site_ai.tool_draft_files import (
    ABSENT_SHA256,
    DRAFT_FILE_MAX_BYTES,
    read_complete_draft_file,
    write_draft_files,
)
from webarchiver.site_ai.tool_live_fetch import live_response_samples


CODEC_RESPONSE_HANDLE_MAX_ITEMS = 8
CODEC_INPUT_MAX_ITEMS = 8
CODEC_REGION_DEFAULT_LIMIT = 40
CODEC_REGION_MAX_LIMIT = 100
CODEC_PROFILE_DEFAULT_LIMIT = 40
CODEC_PROFILE_MAX_LIMIT = 100
CODEC_RELATION_MAX_ITEMS = 100
CODEC_PREVIEW_MAX_CHARS = 8_000
CODEC_VALUE_MAX_CHARS = 300
CODEC_VALUE_MAX_FIELDS = 80


def induce_page_codec(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    """Induce one codec from cached live responses and atomically write it."""

    samples = _engine_samples(context, arguments.get("response_handles"))
    result = _induce_page_codec(samples)
    if result.get("status") != "ok":
        return _bounded_mapping(result)
    codec_html = result.get("codec_html")
    if not isinstance(codec_html, str) or not codec_html:
        raise ValueError("codec induction returned no codec artifact")
    written = _write_codec(
        context,
        path=arguments.get("output_path"),
        content=codec_html,
        expected_sha256=arguments.get("expected_sha256", ABSENT_SHA256),
    )
    regions = result.get("region_digest")
    region_rows = regions if isinstance(regions, list) else []
    decisions = result.get("structural_decisions")
    decision_rows = decisions if isinstance(decisions, list) else []
    return {
        "status": "ok",
        "artifact": written,
        "sample_count": len(samples),
        "samples_used": int(result.get("samples_used") or 0),
        "unified": bool(result.get("unified")),
        "form_count": int(result.get("form_count") or 0),
        "form_names": _bounded_string_list(result.get("form_names"), limit=32),
        "structural_decision_count": len(decision_rows),
        "structural_decisions": _bounded_json(decision_rows[:20]),
        "structural_decisions_omitted": max(0, len(decision_rows) - 20),
        "region_count": len(region_rows),
        "region_digest": _bounded_json(
            region_rows[:CODEC_REGION_DEFAULT_LIMIT]
        ),
        "regions_omitted": max(
            0,
            len(region_rows) - CODEC_REGION_DEFAULT_LIMIT,
        ),
    }


def validate_page_codec(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    """Validate extraction plus record/render round trips for one exact codec."""

    codec = _read_codec(context, arguments)
    samples = _resolved_samples(context, arguments.get("response_handles"))
    reports: list[dict[str, object]] = []
    statuses: Counter[str] = Counter()
    for sample in samples:
        result = assert_codec(str(codec["content"]), sample["html"])
        status = str(result.get("status") or "unknown")
        statuses[status] += 1
        extracted = result.get("extracted")
        extracted_is_mapping = isinstance(extracted, dict)
        extracted_mapping = extracted if isinstance(extracted, dict) else {}
        preview = _render_supplied_record(
            str(codec["content"]),
            extracted_mapping,
        )
        rendered_value = preview.get("html")
        rendered = rendered_value if isinstance(rendered_value, str) else ""
        roundtrip_extract = assert_codec(str(codec["content"]), rendered)
        roundtrip_extracted = roundtrip_extract.get("extracted")
        roundtrip_extracted_is_mapping = isinstance(roundtrip_extracted, dict)
        roundtrip_record = (
            roundtrip_extracted
            if isinstance(roundtrip_extracted, dict)
            else {}
        )
        record_roundtrip_equal = (
            extracted_is_mapping
            and roundtrip_extracted_is_mapping
            and roundtrip_record == extracted_mapping
        )
        roundtrip_preview = _render_supplied_record(
            str(codec["content"]),
            roundtrip_record,
        )
        roundtrip_rendered = roundtrip_preview.get("html")
        render_roundtrip_equal = (
            isinstance(rendered_value, str)
            and isinstance(roundtrip_rendered, str)
            and roundtrip_rendered == rendered_value
        )
        values = _flatten_values(extracted_mapping)
        reports.append(
            {
                "response_handle": sample["handle"],
                "status": status,
                "drift": _bounded_json(
                    list(result.get("drift") or [])[:12]
                ),
                "drift_omitted": max(
                    0,
                    len(list(result.get("drift") or [])) - 12,
                ),
                "quality": _bounded_json(result.get("quality") or {}),
                "residual_breakdown": _bounded_json(
                    result.get("residual_breakdown") or {}
                ),
                "extracted_sha256": _json_digest(extracted_mapping),
                "extracted_field_count": len(values),
                "extracted_values": values[:CODEC_VALUE_MAX_FIELDS],
                "extracted_values_omitted": max(
                    0,
                    len(values) - CODEC_VALUE_MAX_FIELDS,
                ),
                "roundtrip_extract_status": str(
                    roundtrip_extract.get("status") or "unknown"
                ),
                "record_roundtrip_equal": record_roundtrip_equal,
                "render_roundtrip_equal": render_roundtrip_equal,
            }
        )
    ok = bool(reports) and all(
        row["status"] == "ok"
        and row["roundtrip_extract_status"] == "ok"
        and row["record_roundtrip_equal"] is True
        and row["render_roundtrip_equal"] is True
        for row in reports
    )
    return {
        "status": "ok" if ok else "validation_failed",
        "codec": _codec_identity(codec),
        "sample_count": len(reports),
        "status_counts": dict(sorted(statuses.items())),
        "samples": reports,
    }


def profile_page_codec(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    codec = _read_codec(context, arguments)
    samples = _engine_samples(context, arguments.get("response_handles"))
    result = profile_codec_holes(str(codec["content"]), samples)
    holes = result.pop("holes", [])
    rows = holes if isinstance(holes, list) else []
    offset = _bounded_int(arguments.get("offset"), default=0, minimum=0)
    limit = _bounded_int(
        arguments.get("limit"),
        default=CODEC_PROFILE_DEFAULT_LIMIT,
        minimum=1,
        maximum=CODEC_PROFILE_MAX_LIMIT,
    )
    selected = rows[offset : offset + limit]
    next_offset = offset + len(selected)
    return {
        **_bounded_mapping(result),
        "codec": _codec_identity(codec),
        "holes": _bounded_json(selected),
        "hole_count": len(rows),
        "offset": offset,
        "limit": limit,
        "next_offset": next_offset if next_offset < len(rows) else None,
    }


def scan_page_codec_relations(
    context: Any,
    arguments: dict[str, object],
) -> dict[str, object]:
    codec = _read_codec(context, arguments)
    samples = _engine_samples(context, arguments.get("response_handles"))
    raw_fields = arguments.get("fields")
    fields = None
    if raw_fields is not None:
        if not isinstance(raw_fields, list) or len(raw_fields) > 32:
            raise ValueError("fields must be an array with at most 32 items")
        fields = []
        for value in raw_fields:
            if (
                not isinstance(value, str)
                or not value
                or value != value.strip()
                or "\r" in value
                or "\n" in value
                or len(value) > 256
            ):
                raise ValueError("fields must contain bounded trimmed strings")
            fields.append(value)
        if len(set(fields)) != len(fields):
            raise ValueError("fields must not contain duplicates")
    result = scan_codec_relations(
        str(codec["content"]),
        samples,
        fields=fields,
    )
    equal = result.pop("equal_pairs", [])
    derives = result.pop("derive_candidates", [])
    equal_rows = equal if isinstance(equal, list) else []
    derive_rows = derives if isinstance(derives, list) else []
    return {
        **_bounded_mapping(result),
        "codec": _codec_identity(codec),
        "equal_pair_count": len(equal_rows),
        "equal_pairs": _bounded_json(equal_rows[:CODEC_RELATION_MAX_ITEMS]),
        "equal_pairs_omitted": max(
            0,
            len(equal_rows) - CODEC_RELATION_MAX_ITEMS,
        ),
        "derive_candidate_count": len(derive_rows),
        "derive_candidates": _bounded_json(
            derive_rows[:CODEC_RELATION_MAX_ITEMS]
        ),
        "derive_candidates_omitted": max(
            0,
            len(derive_rows) - CODEC_RELATION_MAX_ITEMS,
        ),
    }


def render_page_codec_preview(
    context: Any,
    arguments: dict[str, object],
) -> dict[str, object]:
    codec = _read_codec(context, arguments)
    record_supplied = "record" in arguments
    record = arguments.get("record")
    if record is not None and not isinstance(record, dict):
        raise ValueError("record must be a JSON object")
    result = (
        _render_supplied_record(str(codec["content"]), record)
        if record_supplied and isinstance(record, dict)
        else render_codec_preview(str(codec["content"]), None)
    )
    html = str(result.pop("html", ""))
    return {
        **_bounded_mapping(result),
        "codec": _codec_identity(codec),
        "html_chars": len(html),
        "html_sha256": hashlib.sha256(html.encode("utf-8")).hexdigest(),
        "html_head": html[:CODEC_PREVIEW_MAX_CHARS],
        "html_truncated": len(html) > CODEC_PREVIEW_MAX_CHARS,
    }


def merge_page_codecs(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    raw_inputs = arguments.get("inputs")
    raw_form_names = arguments.get("form_names")
    if not isinstance(raw_inputs, list) or not 2 <= len(raw_inputs) <= CODEC_INPUT_MAX_ITEMS:
        raise ValueError("inputs must contain between 2 and 8 codec files")
    if (
        not isinstance(raw_form_names, list)
        or len(raw_form_names) != len(raw_inputs)
    ):
        raise ValueError("form_names must pair one-to-one with inputs")
    codecs: list[str] = []
    form_names: list[str] = []
    sources: list[dict[str, object]] = []
    seen_paths: set[str] = set()
    seen_forms: set[str] = set()
    for item, form in zip(raw_inputs, raw_form_names, strict=True):
        if not isinstance(item, dict) or set(item) != {"path", "sha256"}:
            raise ValueError("each codec input requires path and sha256")
        if (
            not isinstance(form, str)
            or not form
            or form != form.strip()
            or "\r" in form
            or "\n" in form
            or len(form) > 80
        ):
            raise ValueError("form_names must contain bounded trimmed strings")
        if form in seen_forms:
            raise ValueError("form_names must be distinct")
        seen_forms.add(form)
        source = read_complete_draft_file(
            context,
            item.get("path"),
            expected_sha256=item.get("sha256"),
        )
        path = str(source["path"])
        if path in seen_paths:
            raise ValueError("codec inputs must use distinct paths")
        seen_paths.add(path)
        codecs.append(str(source["content"]))
        form_names.append(form)
        sources.append(_codec_identity(source))
    result = _merge_page_codecs(codecs, form_names)
    codec_html = result.get("codec_html")
    if not isinstance(codec_html, str) or not codec_html:
        raise ValueError("codec merge returned no codec artifact")
    written = _write_codec(
        context,
        path=arguments.get("output_path"),
        content=codec_html,
        expected_sha256=arguments.get("expected_sha256", ABSENT_SHA256),
    )
    regions = result.get("region_digest")
    rows = regions if isinstance(regions, list) else []
    return {
        "status": "ok",
        "artifact": written,
        "sources": sources,
        "form_count": int(result.get("form_count") or 0),
        "form_names": _bounded_string_list(result.get("form_names"), limit=32),
        "region_count": len(rows),
        "region_digest": _bounded_json(rows[:CODEC_REGION_DEFAULT_LIMIT]),
        "regions_omitted": max(0, len(rows) - CODEC_REGION_DEFAULT_LIMIT),
        "required_revalidation": True,
    }


def _resolved_samples(context: Any, handles: object) -> list[dict[str, str]]:
    return live_response_samples(
        context,
        handles,
        maximum=CODEC_RESPONSE_HANDLE_MAX_ITEMS,
    )


def _engine_samples(context: Any, handles: object) -> list[dict[str, str]]:
    return [
        {"url": sample["url"], "html": sample["html"]}
        for sample in _resolved_samples(context, handles)
    ]


def _read_codec(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    return read_complete_draft_file(
        context,
        arguments.get("codec_path"),
        expected_sha256=arguments.get("codec_sha256"),
    )


def _write_codec(
    context: Any,
    *,
    path: object,
    content: str,
    expected_sha256: object,
) -> dict[str, object]:
    result = write_draft_files(
        context,
        {
            "files": [
                {
                    "path": path,
                    "content": content,
                    "expected_sha256": expected_sha256,
                }
            ]
        },
        max_file_bytes=DRAFT_FILE_MAX_BYTES,
        max_total_bytes=DRAFT_FILE_MAX_BYTES,
    )
    item = result["items"][0]
    return {
        key: item[key]
        for key in ("path", "action", "bytes", "sha256")
    }


def _codec_identity(value: dict[str, object]) -> dict[str, object]:
    return {
        key: value[key]
        for key in ("path", "bytes", "sha256")
        if key in value
    }


class _SuppliedEmptyRecord(dict[str, object]):
    """Keep an explicit ``{}`` distinct from the engine's omitted-record sentinel."""

    def __bool__(self) -> bool:
        return True


def _render_supplied_record(
    codec_html: str,
    record: dict[str, object],
) -> dict[str, object]:
    # The lower-level optional API historically selects sample defaults with
    # ``record or defaults``.  A truthy empty mapping preserves the caller's
    # explicit empty record without adding a synthetic field to the render.
    supplied = record if record else _SuppliedEmptyRecord()
    return render_codec_preview(codec_html, supplied)


def _flatten_values(record: dict[str, object]) -> list[dict[str, object]]:
    values: dict[str, list[str]] = {}

    def visit(value: object, path: str) -> None:
        if isinstance(value, dict):
            for key in sorted(value, key=str):
                visit(value[key], f"{path}.{key}" if path else str(key))
        elif isinstance(value, list):
            for item in value:
                visit(item, path)
        elif value is not None:
            rows = values.setdefault(path, [])
            rendered = str(value)[:CODEC_VALUE_MAX_CHARS]
            if rendered not in rows and len(rows) < 3:
                rows.append(rendered)

    visit(record, "")
    return [
        {"field": field, "values": rows}
        for field, rows in sorted(values.items())
    ]


def _json_digest(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _bounded_string_list(value: object, *, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item)[:CODEC_VALUE_MAX_CHARS] for item in value[:limit]]


def _bounded_mapping(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    bounded = _bounded_json(value)
    return bounded if isinstance(bounded, dict) else {}


def _bounded_json(value: object, *, depth: int = 0) -> object:
    if depth >= 6:
        return "[depth-omitted]"
    if isinstance(value, dict):
        return {
            str(key)[:120]: _bounded_json(item, depth=depth + 1)
            for key, item in list(value.items())[:100]
        }
    if isinstance(value, (list, tuple)):
        return [_bounded_json(item, depth=depth + 1) for item in value[:100]]
    if isinstance(value, str):
        return value[:CODEC_VALUE_MAX_CHARS]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:CODEC_VALUE_MAX_CHARS]


def _bounded_int(
    value: object,
    *,
    default: int,
    minimum: int,
    maximum: int | None = None,
) -> int:
    selected = default if value is None else value
    if isinstance(selected, bool) or not isinstance(selected, int):
        raise ValueError("integer argument has the wrong type")
    if selected < minimum or (maximum is not None and selected > maximum):
        raise ValueError("integer argument is outside its allowed range")
    return selected


__all__ = [
    "induce_page_codec",
    "merge_page_codecs",
    "profile_page_codec",
    "render_page_codec_preview",
    "scan_page_codec_relations",
    "validate_page_codec",
]
