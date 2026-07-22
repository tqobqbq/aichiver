from __future__ import annotations

import json
from html import escape
from collections.abc import Callable
from typing import Any

from webarchiver.site_ai.contracts import (
    OneOfRecordSchemaContract,
    RecordSchemaContract,
    RenderResult,
    TemplateContract,
)


class SiteAiAssertionError(AssertionError):
    def __init__(self, message: str, *, failure_kind: str, evidence: dict[str, object] | None = None) -> None:
        super().__init__(message)
        self.failure_kind = failure_kind
        self.evidence = evidence or {}


class UnknownRoute(SiteAiAssertionError):
    def __init__(self, url: str, *, evidence: dict[str, object] | None = None) -> None:
        super().__init__(
            f"unknown route for URL: {url}",
            failure_kind="unknown_route",
            evidence={"url": url, "status": "unrouted", **(evidence or {})},
        )


# These fields are injected or owned by the platform rather than the authored
# record schema. All other public fields must be declared by the selected form.
_PLATFORM_RECORD_FIELDS = frozenset(
    {
        "source_url",
        "crawl_time",
        "form",
        "artifact_refs",
        "_codec_quality",
    }
)


def freeze_decision_for_failure(exc: Exception) -> dict[str, object]:
    if isinstance(exc, SiteAiAssertionError):
        return {
            "action": "freeze_apex_and_request_llm_rewrite",
            "failure_kind": exc.failure_kind,
            "evidence": exc.evidence,
        }
    return {
        "action": "freeze_apex_and_request_llm_rewrite",
        "failure_kind": type(exc).__name__,
        "evidence": {"error": str(exc)[:500]},
    }


def assert_route_resolved(url: str, routed_path: str | None) -> None:
    """The package router (``router.py`` ``route_url``) owns routing; an empty result is unknown."""
    if not routed_path or not str(routed_path).strip():
        raise UnknownRoute(url)


def assert_record_view(record: dict[str, Any], contract: TemplateContract) -> None:
    schema, payload = _resolve_record(record, contract)
    declared = set(schema.required_fields) | set(schema.optional_fields)
    unexpected = sorted(
        str(field)
        for field in payload
        if not str(field).startswith("_")
        and str(field) not in declared
        and str(field) not in _PLATFORM_RECORD_FIELDS
    )
    if unexpected:
        raise SiteAiAssertionError(
            "record_view contains undeclared fields",
            failure_kind="record_assert_fail",
            evidence={
                "undeclared_fields": unexpected,
                "record_type": schema.record_type,
            },
        )
    missing = [field for field in schema.required_fields if _is_empty(payload.get(field))]
    if missing:
        raise SiteAiAssertionError(
            "record_view is missing required fields",
            failure_kind="record_assert_fail",
            evidence={"missing_fields": missing, "record_type": schema.record_type},
        )
    for key_field in schema.key_fields:
        if _is_empty(payload.get(key_field)):
            raise SiteAiAssertionError(
                "record_view is missing key field",
                failure_kind="record_assert_fail",
                evidence={"key_field": key_field, "record_type": schema.record_type},
            )
    asserts = contract.runtime_asserts
    if asserts.body_not_empty:
        body = _first_string(payload, ("body", "content", "text"))
        if not body.strip():
            raise SiteAiAssertionError(
                "record_view body is empty",
                failure_kind="record_assert_fail",
                evidence={"record_type": schema.record_type},
            )
        if len(body.strip()) < asserts.body_min_chars:
            raise SiteAiAssertionError(
                "record_view body is shorter than contract",
                failure_kind="record_assert_fail",
                evidence={"min_chars": asserts.body_min_chars, "actual_chars": len(body.strip())},
            )
    title = str(payload.get("title") or "")
    if asserts.title_min_chars and len(title.strip()) < asserts.title_min_chars:
        raise SiteAiAssertionError(
            "record_view title is shorter than contract",
            failure_kind="record_assert_fail",
            evidence={"min_chars": asserts.title_min_chars, "actual_chars": len(title.strip())},
        )
    if asserts.artifact_refs_must_exist:
        refs = payload.get("artifact_refs")
        if refs is not None and not isinstance(refs, (list, tuple, dict)):
            raise SiteAiAssertionError(
                "record_view artifact_refs must be a list or object",
                failure_kind="record_assert_fail",
                evidence={"record_type": schema.record_type},
            )


def project_record_view(
    record: dict[str, Any],
    contract: TemplateContract,
) -> dict[str, Any]:
    """Project an extracted/runtime record onto its public contract.

    A codec may retain variable values solely to reconstruct captured HTML.  The
    record schema is the public semantic boundary; unlisted extraction paths are
    not records and must not leak into persistence or runtime assertions.  Keep
    platform/private fields, and flatten a root-oneof payload into the same flat
    view consumed by ``TemplateContract.resolve_record``.
    """

    schema, payload = _resolve_record(record, contract)
    declared = {
        str(field)
        for field in (*schema.required_fields, *schema.optional_fields)
    }
    allowed = declared | _PLATFORM_RECORD_FIELDS
    projected: dict[str, Any] = {}
    for key, value in payload.items():
        name = str(key)
        if name in allowed or name.startswith("_"):
            projected[name] = value
    # ``resolve_record`` merges a nested root-oneof arm into ``payload`` and
    # leaves its discriminator as ``form``.  Ensure that form survives even
    # when a caller supplied only the nested representation.
    if isinstance(contract.record_schema, OneOfRecordSchemaContract):
        form = payload.get("form")
        if isinstance(form, str) and form.strip():
            projected["form"] = form
    return projected


def assert_artifact_refs(
    record: dict[str, Any],
    contract: TemplateContract,
    *,
    artifact_exists: Callable[[object], bool],
) -> None:
    if not contract.runtime_asserts.artifact_refs_must_exist:
        return
    _schema, payload = _resolve_record(record, contract)
    refs = payload.get("artifact_refs")
    if refs is None:
        return
    missing = [
        ref
        for ref in _iter_artifact_refs(refs)
        if not artifact_exists(ref)
    ]
    if missing:
        raise SiteAiAssertionError(
            "record_view references missing artifacts",
            failure_kind="record_assert_fail",
            evidence={"missing_artifact_ref_count": len(missing)},
        )


def _iter_artifact_refs(value: object):
    if isinstance(value, dict):
        reference_keys = {
            "artifact_id",
            "response_artifact_id",
            "artifact_path",
            "storage_path",
        }
        if reference_keys & {str(key) for key in value}:
            yield value
            return
        for key, item in value.items():
            if str(key) in reference_keys:
                continue
            yield from _iter_artifact_refs(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_artifact_refs(item)
    elif isinstance(value, int) and not isinstance(value, bool) and value > 0:
        yield value
    elif isinstance(value, str) and value.startswith("artifact-pack://"):
        yield value


def assert_render_result(result: object, contract: TemplateContract | None = None) -> RenderResult:
    render = RenderResult.model_validate(result)
    # ``render_must_include`` names record fields, not literal labels.  A
    # renderer is free to present a field as an h1, image, link, or other
    # reader-facing element without emitting the internal field name.
    return render


def assert_render_contains_record(result: object, record: dict[str, Any], contract: TemplateContract) -> RenderResult:
    render = assert_render_result(result, contract)
    _schema, payload = _resolve_record(record, contract)
    missing_values: list[str] = []
    for field in contract.runtime_asserts.render_must_include:
        value = payload.get(field)
        if _is_empty(value) or not _rendered_value_contains(render.html, value):
            missing_values.append(field)
    if missing_values:
        raise SiteAiAssertionError(
            "render output is missing required record values",
            failure_kind="render_assert_fail",
            evidence={"missing_render_value_fields": missing_values},
        )
    return render


def _rendered_string_contains(rendered_html: str, value: str) -> bool:
    """Return whether a string survives the platform's safe HTML renderer.

    ``render_records`` escapes text and turns newlines into ``<br>``.  A
    contract assertion must inspect the representation that a reader receives,
    while still accepting custom renderers that deliberately keep the literal
    value. This remains a containment check over a schema-declared field.
    """

    raw = value.strip()
    if raw in rendered_html:
        return True
    escaped = escape(raw).replace("\n", "<br>")
    return bool(escaped) and escaped in rendered_html


def _rendered_value_contains(rendered_html: str, value: object) -> bool:
    """Check that a declared field contributes a non-empty reader-visible value."""

    if isinstance(value, str):
        return _rendered_string_contains(rendered_html, value)
    if isinstance(value, (int, float, bool)):
        return _rendered_string_contains(rendered_html, str(value))
    if isinstance(value, (list, tuple, dict)):
        try:
            serialized = json.dumps(
                value,
                ensure_ascii=False,
                sort_keys=True,
                default=str,
            )
        except (TypeError, ValueError):
            serialized = str(value)
        if _rendered_string_contains(rendered_html, serialized):
            return True
        # Custom renderers often display reader-facing string leaves (notably
        # image URLs) instead of the whole container as JSON. Prefer URLs when
        # present and require every selected string, avoiding false positives
        # from common numeric values such as a page index of zero.
        strings = [
            item.strip()
            for item in _iter_non_empty_leaves(value)
            if isinstance(item, str) and item.strip()
        ]
        urls = [
            item
            for item in strings
            if item.startswith(("http://", "https://"))
        ]
        selected = urls or strings
        return bool(selected) and all(
            _rendered_string_contains(rendered_html, item)
            for item in selected
        )
    return _rendered_string_contains(rendered_html, str(value))


def _iter_non_empty_leaves(value: object):
    if isinstance(value, dict):
        for item in value.values():
            yield from _iter_non_empty_leaves(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_non_empty_leaves(item)
    elif not _is_empty(value):
        yield value


def _resolve_record(
    record: dict[str, Any],
    contract: TemplateContract,
) -> tuple[RecordSchemaContract, dict[str, Any]]:
    try:
        return contract.resolve_record(record)
    except ValueError as exc:
        raise SiteAiAssertionError(
            "record_view does not select a valid record form",
            failure_kind="record_assert_fail",
            evidence={"record_schema_error": str(exc)},
        ) from exc


def _is_empty(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, dict, set)):
        return len(value) == 0
    return False


def _first_string(record: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = record.get(key)
        if isinstance(value, str):
            return value
    return ""
