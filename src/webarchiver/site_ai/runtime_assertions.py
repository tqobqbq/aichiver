from __future__ import annotations

from collections.abc import Callable
from typing import Any

from webarchiver.parsing.html import parse_html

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
    if asserts.artifact_refs_must_exist:
        refs = record.get("artifact_refs")
        if refs is not None and not isinstance(refs, (list, tuple, dict)):
            raise SiteAiAssertionError(
                "record_view artifact_refs must be a list or object",
                failure_kind="record_assert_fail",
                evidence={"record_type": contract.record_schema.record_type},
            )


def assert_artifact_refs(
    record: dict[str, Any],
    contract: ExtractionContract,
    *,
    artifact_exists: Callable[[object], bool],
) -> None:
    if not contract.record_asserts.artifact_refs_must_exist:
        return
    refs = record.get("artifact_refs")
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


def assert_html_structure(html: str, record: dict[str, Any], contract: ExtractionContract) -> None:
    tree = parse_html(html)
    missing_selectors = [
        selector
        for selector in contract.html_structure_asserts.page_required_selectors
        if tree.css_first(selector) is None
    ]
    if missing_selectors:
        raise SiteAiAssertionError(
            "page required selectors are missing",
            failure_kind="structure_assert_fail",
            evidence={"missing_selectors": missing_selectors},
        )

    field_sources = record.get("_field_sources")
    source_map = field_sources if isinstance(field_sources, dict) else {}
    for field_name, field_assert in contract.html_structure_asserts.field_asserts.items():
        value = record.get(field_name)
        if field_assert.required and _is_empty(value):
            raise SiteAiAssertionError(
                "field required by html structure contract is empty",
                failure_kind="structure_assert_fail",
                evidence={"field": field_name},
            )
        if _is_empty(value):
            continue
        selector = source_map.get(field_name)
        node = tree.css_first(str(selector)) if isinstance(selector, str) and selector.strip() else None
        if node is None:
            node = _find_text_node(tree, str(value), preferred_tags=field_assert.allowed_tags)
        if node is None:
            raise SiteAiAssertionError(
                "field source node could not be found in HTML",
                failure_kind="structure_assert_fail",
                evidence={"field": field_name},
            )
        if field_assert.allowed_tags and node.tag not in {tag.lower() for tag in field_assert.allowed_tags}:
            raise SiteAiAssertionError(
                "field source tag is not allowed",
                failure_kind="structure_assert_fail",
                evidence={"field": field_name, "tag": node.tag, "allowed_tags": field_assert.allowed_tags},
            )
        forbidden = _matching_ancestors(node, field_assert.forbidden_ancestors)
        if forbidden:
            raise SiteAiAssertionError(
                "field source is inside forbidden ancestor",
                failure_kind="structure_assert_fail",
                evidence={"field": field_name, "forbidden_ancestors": forbidden},
            )
        if field_assert.allowed_ancestors and not _matching_ancestors(node, field_assert.allowed_ancestors):
            raise SiteAiAssertionError(
                "field source is outside allowed ancestors",
                failure_kind="structure_assert_fail",
                evidence={"field": field_name, "allowed_ancestors": field_assert.allowed_ancestors},
            )
        text = node.text(separator=" ", strip=True)
        if field_assert.min_text_length is not None and len(text) < field_assert.min_text_length:
            raise SiteAiAssertionError(
                "field source text is shorter than contract",
                failure_kind="structure_assert_fail",
                evidence={"field": field_name, "min_chars": field_assert.min_text_length, "actual_chars": len(text)},
            )
        if field_assert.max_link_density is not None:
            density = _link_density(node)
            if density > field_assert.max_link_density:
                raise SiteAiAssertionError(
                    "field source link density exceeds contract",
                    failure_kind="structure_assert_fail",
                    evidence={"field": field_name, "max_link_density": field_assert.max_link_density, "actual_link_density": density},
                )
        missing_context = [
            selector
            for selector in field_assert.required_nearby_context
            if node.parent is None or node.parent.css_first(selector) is None
        ]
        if missing_context:
            raise SiteAiAssertionError(
                "field source nearby context is missing",
                failure_kind="structure_assert_fail",
                evidence={"field": field_name, "missing_nearby_context": missing_context},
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


def assert_render_contains_record(result: object, record: dict[str, Any], contract: ExtractionContract) -> RenderResult:
    render = assert_render_result(result, contract)
    missing_values: list[str] = []
    for field in contract.record_asserts.render_must_include:
        value = record.get(field)
        if isinstance(value, str) and value.strip() and value.strip() not in render.html:
            missing_values.append(field)
    if missing_values:
        raise SiteAiAssertionError(
            "render output is missing required record values",
            failure_kind="render_assert_fail",
            evidence={"missing_render_value_fields": missing_values},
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


def _find_text_node(tree: Any, value: str, *, preferred_tags: list[str]) -> Any:
    needle = " ".join(value.split())
    if not needle:
        return None
    tags = [tag.lower() for tag in preferred_tags] or ["h1", "article", "main", "p", "div", "section"]
    for tag in tags:
        for node in tree.css(tag):
            if needle in " ".join(node.text(separator=" ", strip=True).split()):
                return node
    for node in tree.css("*"):
        if needle in " ".join(node.text(separator=" ", strip=True).split()):
            return node
    return None


def _matching_ancestors(node: Any, selectors: list[str]) -> list[str]:
    matches: list[str] = []
    current = node
    while current is not None:
        for selector in selectors:
            if _node_matches(current, selector) and selector not in matches:
                matches.append(selector)
        current = current.parent
    return matches


def _node_matches(node: Any, selector: str) -> bool:
    text = selector.strip()
    if not text:
        return False
    if text.startswith("."):
        classes = str(node.attributes.get("class") or "").split()
        return text[1:] in classes
    if text.startswith("#"):
        return str(node.attributes.get("id") or "") == text[1:]
    return node.tag == text.lower()


def _link_density(node: Any) -> float:
    text_len = len(node.text(separator=" ", strip=True))
    if text_len <= 0:
        return 0.0
    link_len = sum(len(link.text(separator=" ", strip=True)) for link in node.css("a"))
    return min(1.0, link_len / text_len)
