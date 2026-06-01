from __future__ import annotations

from typing import Any

from webarchiver.site_ai.contracts import ExtractionContract, RenderResult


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
            evidence={"url": url, **(evidence or {})},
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


def assert_known_route(url: str, route_name: str | None, contract: ExtractionContract) -> None:
    if not route_name:
        raise UnknownRoute(url, evidence={"known_routes": [route.name for route in contract.routes]})
    if route_name not in {route.name for route in contract.routes}:
        raise UnknownRoute(
            url,
            evidence={
                "selected_route": route_name,
                "known_routes": [route.name for route in contract.routes],
            },
        )


def assert_record_view(record: dict[str, Any], contract: ExtractionContract) -> None:
    missing = [field for field in contract.record_schema.required_fields if _is_empty(record.get(field))]
    if missing:
        raise SiteAiAssertionError(
            "record_view is missing required fields",
            failure_kind="record_assert_fail",
            evidence={"missing_fields": missing, "record_type": contract.record_schema.record_type},
        )
    for key_field in contract.record_schema.key_fields:
        if _is_empty(record.get(key_field)):
            raise SiteAiAssertionError(
                "record_view is missing key field",
                failure_kind="record_assert_fail",
                evidence={"key_field": key_field, "record_type": contract.record_schema.record_type},
            )
    asserts = contract.record_asserts
    if asserts.body_not_empty:
        body = _first_string(record, ("body", "content", "text"))
        if not body.strip():
            raise SiteAiAssertionError(
                "record_view body is empty",
                failure_kind="record_assert_fail",
                evidence={"record_type": contract.record_schema.record_type},
            )
        if len(body.strip()) < asserts.body_min_chars:
            raise SiteAiAssertionError(
                "record_view body is shorter than contract",
                failure_kind="record_assert_fail",
                evidence={"min_chars": asserts.body_min_chars, "actual_chars": len(body.strip())},
            )
    title = str(record.get("title") or "")
    if asserts.title_min_chars and len(title.strip()) < asserts.title_min_chars:
        raise SiteAiAssertionError(
            "record_view title is shorter than contract",
            failure_kind="record_assert_fail",
            evidence={"min_chars": asserts.title_min_chars, "actual_chars": len(title.strip())},
        )


def assert_render_result(result: object, contract: ExtractionContract | None = None) -> RenderResult:
    render = RenderResult.model_validate(result)
    if contract is None:
        return render
    missing = [field for field in contract.record_asserts.render_must_include if str(field) not in render.html]
    if missing:
        raise SiteAiAssertionError(
            "render output is missing required fields",
            failure_kind="render_assert_fail",
            evidence={"missing_render_fields": missing},
        )
    return render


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
