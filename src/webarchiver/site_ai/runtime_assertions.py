from __future__ import annotations

from collections.abc import Callable
from typing import Any

from webarchiver.site_ai.contracts import RecordSchemaContract, RenderResult, TemplateContract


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
    values = refs.values() if isinstance(refs, dict) else refs if isinstance(refs, (list, tuple)) else []
    missing = [ref for ref in values if not artifact_exists(ref)]
    if missing:
        raise SiteAiAssertionError(
            "record_view references missing artifacts",
            failure_kind="record_assert_fail",
            evidence={"missing_artifact_ref_count": len(missing)},
        )


def assert_render_result(result: object, contract: TemplateContract | None = None) -> RenderResult:
    render = RenderResult.model_validate(result)
    if contract is None:
        return render
    missing = [field for field in contract.runtime_asserts.render_must_include if str(field) not in render.html]
    if missing:
        raise SiteAiAssertionError(
            "render output is missing required fields",
            failure_kind="render_assert_fail",
            evidence={"missing_render_fields": missing},
        )
    return render


def assert_render_contains_record(result: object, record: dict[str, Any], contract: TemplateContract) -> RenderResult:
    render = assert_render_result(result, contract)
    _schema, payload = _resolve_record(record, contract)
    missing_values: list[str] = []
    for field in contract.runtime_asserts.render_must_include:
        value = payload.get(field)
        if isinstance(value, str) and value.strip() and value.strip() not in render.html:
            missing_values.append(field)
    if missing_values:
        raise SiteAiAssertionError(
            "render output is missing required record values",
            failure_kind="render_assert_fail",
            evidence={"missing_render_value_fields": missing_values},
        )
    return render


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
