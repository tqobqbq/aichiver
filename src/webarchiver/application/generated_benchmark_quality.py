from __future__ import annotations

from typing import Any

from webarchiver.extract.schemas import ExtractionSchema


def score_quality_expectations(
    result_payload: dict[str, object],
    case: dict[str, object],
) -> list[dict[str, object]]:
    metadata = case.get("metadata")
    if not isinstance(metadata, dict):
        return []
    expectations = metadata.get("quality_expectations")
    if not isinstance(expectations, dict):
        return []
    actual_fields = result_payload.get("fields")
    if not isinstance(actual_fields, dict):
        actual_fields = result_payload.get("structured_fields")
    if not isinstance(actual_fields, dict):
        actual_fields = {}
    readability = _actual_readability_signal(result_payload)

    items: list[dict[str, object]] = []
    for metric, expected in expectations.items():
        if metric == "min_non_empty_structured_fields":
            actual = sum(1 for value in actual_fields.values() if value not in (None, "", [], {}))
            passed = _site_structure_metric_passed(str(metric), expected, actual)
        elif metric == "min_saved_record_count":
            actual = _saved_record_count(result_payload)
            passed = _site_structure_metric_passed(str(metric), expected, actual)
        elif metric == "require_probably_readable":
            actual = readability.get("is_probably_readable") if readability is not None else None
            passed = isinstance(expected, bool) and actual is expected
        elif metric == "min_readability_score":
            actual = _metric_int_value(readability.get("score")) if readability is not None else None
            passed = readability is not None and _site_structure_metric_passed(str(metric), expected, actual)
        elif metric == "max_template_noise_ratio":
            actual = _metric_float_value(readability.get("template_noise_ratio")) if readability is not None else None
            passed = readability is not None and _max_metric_passed(expected, actual)
        elif metric == "min_candidate_content_blocks":
            actual = _actual_candidate_content_block_count(readability)
            passed = readability is not None and _site_structure_metric_passed(str(metric), expected, actual)
        elif metric == "expected_useful_text_digest":
            actual = _actual_useful_text_digest(readability)
            expected_digest = _non_empty_text(expected)
            passed = expected_digest is not None and actual == expected_digest
        elif metric == "min_browser_trace_steps":
            actual = _browser_trace_step_count(result_payload)
            passed = _site_structure_metric_passed(str(metric), expected, actual)
        else:
            actual = None
            passed = False
        items.append(
            {
                "metric": str(metric),
                "expected": expected,
                "actual": actual,
                "passed": passed,
            }
        )
    return items


def score_site_structure_expectations(
    result_payload: dict[str, object],
    case: dict[str, object],
) -> list[dict[str, object]]:
    metadata = case.get("metadata")
    if not isinstance(metadata, dict):
        return []
    expectations = metadata.get("site_structure_expectations")
    if not isinstance(expectations, dict):
        return []
    actual = _actual_site_structure_metrics(result_payload)
    if actual is None:
        actual = {
            "min_dom_depth": 0,
            "min_link_count": 0,
            "min_repeated_block_count": 0,
            "has_pagination": False,
            "has_auth_wall": False,
            "has_article": False,
            "has_time": False,
        }
    items: list[dict[str, object]] = []
    for metric, expected in expectations.items():
        actual_value = actual.get(metric)
        passed = _site_structure_metric_passed(metric, expected, actual_value)
        items.append(
            {
                "metric": str(metric),
                "expected": expected,
                "actual": actual_value,
                "passed": passed,
            }
        )
    return items


def score_expected_fields(result_payload: dict[str, object], case: dict[str, object]) -> list[dict[str, object]]:
    metadata = case.get("metadata")
    if not isinstance(metadata, dict):
        return []
    expected_fields = metadata.get("expected_fields")
    if not isinstance(expected_fields, dict):
        return []
    actual_fields = result_payload.get("fields")
    if not isinstance(actual_fields, dict):
        actual_fields = result_payload.get("structured_fields")
    if not isinstance(actual_fields, dict):
        actual_fields = {}
    return [
        {
            "field": str(field),
            "expected": expected,
            "actual": actual_fields.get(field),
            "passed": actual_fields.get(field) == expected,
        }
        for field, expected in expected_fields.items()
    ]


def score_extraction_schema_fields(result_payload: dict[str, object], case: dict[str, object]) -> list[dict[str, object]]:
    metadata = case.get("metadata")
    if not isinstance(metadata, dict):
        return []
    schema_payload = metadata.get("extraction_schema")
    if not isinstance(schema_payload, dict):
        return []
    try:
        extraction_schema = ExtractionSchema.model_validate(schema_payload)
    except ValueError as exc:
        return [{"field": "__schema__", "required": True, "actual": str(exc), "passed": False}]

    actual_fields = result_payload.get("fields")
    if not isinstance(actual_fields, dict):
        actual_fields = result_payload.get("structured_fields")
    if not isinstance(actual_fields, dict):
        actual_fields = {}

    if extraction_schema.key_fields:
        fields = [field for field in extraction_schema.fields if field.name in extraction_schema.key_fields]
    else:
        fields = [field for field in extraction_schema.fields if field.required]

    expectations: list[dict[str, object]] = []
    for field in fields:
        actual = actual_fields.get(field.name)
        has_value = actual not in (None, "", [], {})
        confidence = _field_confidence(result_payload, field.name)
        provenance = _field_provenance(result_payload, field.name)
        confidence_passed = (
            True if field.confidence_threshold is None else confidence is not None and confidence >= field.confidence_threshold
        )
        provenance_passed = (
            True
            if field.provenance_selector is None
            else _provenance_matches(provenance, field.provenance_selector)
        )
        expectation: dict[str, object] = {
            "field": field.name,
            "required": field.required,
            "actual": actual,
            "passed": has_value and confidence_passed and provenance_passed,
        }
        if field.confidence_threshold is not None:
            expectation["confidence_threshold"] = field.confidence_threshold
            expectation["actual_confidence"] = confidence
            expectation["confidence_passed"] = confidence_passed
        if field.provenance_selector is not None:
            expectation["provenance_selector"] = field.provenance_selector
            expectation["actual_provenance"] = provenance
            expectation["provenance_passed"] = provenance_passed
        expectations.append(expectation)
    return expectations


def _field_confidence(result_payload: dict[str, object], field_name: str) -> float | None:
    for key in ("field_confidences", "field_confidence", "confidence"):
        payload = result_payload.get(key)
        if isinstance(payload, dict):
            value = payload.get(field_name)
            if isinstance(value, bool):
                return None
            if isinstance(value, (int, float)):
                return float(value)
    return None


def _field_provenance(result_payload: dict[str, object], field_name: str) -> object:
    for key in ("field_provenance", "field_provenances", "provenance"):
        payload = result_payload.get(key)
        if not isinstance(payload, dict) or field_name not in payload:
            continue
        value = payload[field_name]
        if isinstance(value, dict):
            for nested_key in ("selector", "source", "path", "evidence"):
                nested_value = value.get(nested_key)
                if nested_value is not None:
                    return nested_value
        return value
    return None


def _provenance_matches(actual: object, expected: str) -> bool:
    if isinstance(actual, str):
        return actual.strip() == expected
    if isinstance(actual, list):
        return expected in [str(item).strip() for item in actual]
    return False


def _saved_record_count(result_payload: dict[str, object]) -> int:
    for key in ("saved_records", "records"):
        records = result_payload.get(key)
        if isinstance(records, list):
            return len([record for record in records if isinstance(record, dict)])
    summary = result_payload.get("saved_information_summary")
    if isinstance(summary, dict):
        value = summary.get("saved_record_count")
        if isinstance(value, int) and value >= 0:
            return value
    return 0


def _actual_readability_signal(result_payload: dict[str, object]) -> dict[str, object] | None:
    direct = result_payload.get("readability_signal")
    if isinstance(direct, dict):
        return direct
    extraction = result_payload.get("readable_text_extraction")
    if isinstance(extraction, dict) and isinstance(extraction.get("readability_signal"), dict):
        return extraction["readability_signal"]
    return None


def _actual_useful_text_digest(readability: dict[str, object] | None) -> str | None:
    if readability is None:
        return None
    signature = readability.get("useful_text_signature")
    if not isinstance(signature, dict):
        return None
    return _non_empty_text(signature.get("digest"))


def _actual_candidate_content_block_count(readability: dict[str, object] | None) -> int | None:
    if readability is None:
        return None
    profile = readability.get("text_block_density_profile")
    if not isinstance(profile, dict):
        return None
    value = profile.get("candidate_content_block_count")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _non_empty_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _browser_trace_step_count(result_payload: dict[str, object]) -> int:
    for key in ("browser_action_trace", "browser_trace", "trace"):
        payload = result_payload.get(key)
        if isinstance(payload, list):
            return len([item for item in payload if isinstance(item, dict)])
        if isinstance(payload, dict):
            steps = payload.get("steps")
            if isinstance(steps, list):
                return len([item for item in steps if isinstance(item, dict)])
    return 0


def _actual_site_structure_metrics(result_payload: dict[str, object]) -> dict[str, object] | None:
    raw = result_payload.get("site_structure") if isinstance(result_payload.get("site_structure"), dict) else None
    summary = (
        result_payload.get("site_structure_summary")
        if isinstance(result_payload.get("site_structure_summary"), dict)
        else None
    )
    if raw is None and summary is None:
        return None

    if raw is not None:
        dom = raw.get("dom") if isinstance(raw.get("dom"), dict) else {}
        repeated_blocks = raw.get("repeated_blocks")
        pagination = raw.get("pagination") if isinstance(raw.get("pagination"), dict) else {}
        auth_wall = raw.get("auth_wall") if isinstance(raw.get("auth_wall"), dict) else {}
        content_hints = raw.get("content_hints") if isinstance(raw.get("content_hints"), dict) else {}
        return {
            "min_dom_depth": _metric_int(dom, "max_depth"),
            "min_link_count": _metric_int(dom, "link_count"),
            "min_repeated_block_count": len(repeated_blocks) if isinstance(repeated_blocks, list) else 0,
            "has_pagination": bool(pagination.get("has_next_link")),
            "has_auth_wall": bool(auth_wall.get("password_field") or auth_wall.get("login_text") or auth_wall.get("risk_flags")),
            "has_article": bool(content_hints.get("has_article")),
            "has_time": bool(content_hints.get("has_time")),
        }

    dom = summary.get("dom") if isinstance(summary.get("dom"), dict) else {}
    content_hints = summary.get("content_hints") if isinstance(summary.get("content_hints"), dict) else {}
    return {
        "min_dom_depth": _metric_int(dom, "max_depth"),
        "min_link_count": _metric_int(dom, "link_count"),
        "min_repeated_block_count": _metric_int(summary, "repeated_block_count"),
        "has_pagination": bool(summary.get("has_pagination")),
        "has_auth_wall": bool(summary.get("has_auth_wall")),
        "has_article": bool(content_hints.get("has_article")),
        "has_time": bool(content_hints.get("has_time")),
    }


def _site_structure_metric_passed(metric: str, expected: object, actual: object) -> bool:
    if metric.startswith("min_"):
        if isinstance(expected, bool):
            return False
        try:
            return _metric_int_value(actual) >= int(expected)
        except (TypeError, ValueError):
            return False
    if metric.startswith("has_"):
        return bool(actual) is bool(expected)
    return actual == expected


def _metric_int(payload: dict[str, object], field: str) -> int:
    value = payload.get(field)
    return _metric_int_value(value)


def _metric_int_value(value: object) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _metric_float_value(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _max_metric_passed(expected: object, actual: object) -> bool:
    if isinstance(expected, bool):
        return False
    actual_value = _metric_float_value(actual)
    expected_value = _metric_float_value(expected)
    if actual_value is None or expected_value is None:
        return False
    return actual_value <= expected_value


__all__ = ["score_quality_expectations", "score_expected_fields", "score_extraction_schema_fields"]
