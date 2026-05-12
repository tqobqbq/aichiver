from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from webarchiver.db.models import GeneratedScriptBenchmarkDataset, GeneratedScriptBenchmarkUrl
from webarchiver.extract.schemas import ExtractionSchema


def record_generated_script_benchmark_dataset(
    db: Session,
    *,
    name: str,
    urls: list[str | dict[str, Any]],
    description: str | None = None,
    apex_domain: str | None = None,
    source: str = "manual",
    metadata: dict | None = None,
) -> GeneratedScriptBenchmarkDataset:
    normalized_urls = [_normalize_benchmark_url_item(item) for item in urls]
    normalized_urls = [item for item in normalized_urls if item is not None]
    if not normalized_urls:
        raise ValueError("benchmark dataset urls must include at least one non-empty URL")

    dataset = GeneratedScriptBenchmarkDataset(
        name=name,
        description=description,
        apex_domain=apex_domain,
        source=source,
        metadata_json=metadata,
    )
    db.add(dataset)
    db.flush()
    for item in normalized_urls:
        db.add(_benchmark_url_row(dataset_id=dataset.id, item=item))
    db.flush()
    return dataset


def serialize_generated_script_benchmark_dataset(
    dataset: GeneratedScriptBenchmarkDataset,
    *,
    urls: list[GeneratedScriptBenchmarkUrl] | None = None,
) -> dict[str, object]:
    return {
        "id": dataset.id,
        "name": dataset.name,
        "description": dataset.description,
        "apex_domain": dataset.apex_domain,
        "source": dataset.source,
        "metadata": dataset.metadata_json,
        "urls": [serialize_generated_script_benchmark_url(row) for row in urls or []],
        "created_at": dataset.created_at.isoformat() if getattr(dataset, "created_at", None) else None,
    }


def serialize_generated_script_benchmark_url(row: GeneratedScriptBenchmarkUrl) -> dict[str, object]:
    return {
        "id": row.id,
        "dataset_id": row.dataset_id,
        "url": row.url,
        "expected_capture_kind": row.expected_capture_kind,
        "metadata": row.metadata_json,
        "created_at": row.created_at.isoformat() if getattr(row, "created_at", None) else None,
    }


class GeneratedScriptBenchmarkDatasetService:
    def create_dataset(
        self,
        db: Session,
        *,
        name: str,
        urls: list[str | dict[str, Any]],
        description: str | None = None,
        apex_domain: str | None = None,
        source: str = "manual",
        metadata: dict | None = None,
    ) -> dict[str, object]:
        dataset = record_generated_script_benchmark_dataset(
            db,
            name=name,
            urls=urls,
            description=description,
            apex_domain=apex_domain,
            source=source,
            metadata=metadata,
        )
        url_rows = (
            db.query(GeneratedScriptBenchmarkUrl)
            .filter(GeneratedScriptBenchmarkUrl.dataset_id == dataset.id)
            .order_by(GeneratedScriptBenchmarkUrl.id)
            .all()
        )
        return serialize_generated_script_benchmark_dataset(dataset, urls=url_rows)

    def get_dataset_urls(self, db: Session, *, dataset_id: int) -> list[str]:
        return [case["url"] for case in self.get_dataset_cases(db, dataset_id=dataset_id)]

    def get_dataset_cases(self, db: Session, *, dataset_id: int) -> list[dict[str, object]]:
        rows = (
            db.query(GeneratedScriptBenchmarkUrl)
            .filter(GeneratedScriptBenchmarkUrl.dataset_id == dataset_id)
            .order_by(GeneratedScriptBenchmarkUrl.id)
            .all()
        )
        return [
            {
                "url": row.url,
                "expected_capture_kind": row.expected_capture_kind,
                "metadata": row.metadata_json,
            }
            for row in rows
        ]


def score_evaluation_against_benchmark_cases(evaluation: dict, cases: list[dict[str, object]]) -> dict:
    case_by_url = {str(case.get("url") or ""): case for case in cases}
    trial_results = evaluation.get("trial_results")
    if not isinstance(trial_results, list) or not case_by_url:
        return evaluation

    scored_results: list[dict[str, object]] = []
    total = 0
    passed = 0
    for trial_result in trial_results:
        if not isinstance(trial_result, dict):
            scored_results.append({"benchmark_expectation": {"passed": False}})
            total += 1
            continue
        scored_result = dict(trial_result)
        case = case_by_url.get(str(trial_result.get("url") or ""))
        if case is not None:
            expectation = _score_trial_result(trial_result, case)
            scored_result["benchmark_expectation"] = expectation
            total += 1
            if expectation["passed"] is True:
                passed += 1
        scored_results.append(scored_result)

    if total == 0:
        return evaluation

    failed = total - passed
    status = "accepted" if failed == 0 else "needs_review"
    reason = "benchmark_expectations_passed" if failed == 0 else "benchmark_expectations_failed"
    scored = dict(evaluation)
    scored["trial_results"] = scored_results
    scored["successful_trials"] = passed
    scored["failed_trials"] = failed
    scored["acceptance"] = {"status": status, "reason": reason}
    scored["benchmark_score"] = {
        "total": total,
        "passed": passed,
        "failed": failed,
        "status": status,
        "reason": reason,
    }
    return scored


def _benchmark_url_row(*, dataset_id: int, item: str | dict[str, Any]) -> GeneratedScriptBenchmarkUrl:
    normalized = _normalize_benchmark_url_item(item)
    if normalized is None:
        raise ValueError("benchmark dataset urls must include at least one non-empty URL")
    return GeneratedScriptBenchmarkUrl(
        dataset_id=dataset_id,
        url=str(normalized["url"]),
        expected_capture_kind=normalized["expected_capture_kind"],
        metadata_json=normalized["metadata"],
    )


def _normalize_benchmark_url_item(item: str | dict[str, Any]) -> dict[str, object] | None:
    if isinstance(item, dict):
        raw_url = item.get("url")
        if not isinstance(raw_url, str):
            raise ValueError("benchmark dataset urls must contain string url values")
        url = raw_url.strip()
        expected_capture_kind = item.get("expected_capture_kind")
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else item.get("metadata_json")
    else:
        if not isinstance(item, str):
            raise ValueError("benchmark dataset urls must contain strings or objects with string url")
        url = item.strip()
        expected_capture_kind = None
        metadata = None
    if not url:
        return None
    return {
        "url": url,
        "expected_capture_kind": str(expected_capture_kind).strip() if expected_capture_kind else None,
        "metadata": metadata if isinstance(metadata, dict) else None,
    }


def _score_trial_result(trial_result: dict[str, object], case: dict[str, object]) -> dict[str, object]:
    result_payload = trial_result.get("result") if isinstance(trial_result.get("result"), dict) else {}
    expected_capture_kind = case.get("expected_capture_kind")
    actual_capture_kind = result_payload.get("capture_kind") or trial_result.get("capture_kind")
    capture_kind_passed = not expected_capture_kind or actual_capture_kind == expected_capture_kind
    field_expectations = _score_expected_fields(result_payload, case)
    schema_field_expectations = _score_extraction_schema_fields(result_payload, case)
    site_structure_expectations = _score_site_structure_expectations(result_payload, case)
    fields_passed = all(item["passed"] is True for item in field_expectations)
    schema_fields_passed = all(item["passed"] is True for item in schema_field_expectations)
    site_structure_passed = all(item["passed"] is True for item in site_structure_expectations)
    passed = (
        bool(trial_result.get("success"))
        and capture_kind_passed
        and fields_passed
        and schema_fields_passed
        and site_structure_passed
    )
    expectation = {
        "expected_capture_kind": expected_capture_kind,
        "actual_capture_kind": actual_capture_kind,
        "passed": passed,
        "metadata": case.get("metadata"),
    }
    if field_expectations:
        expectation["field_expectations"] = field_expectations
    if schema_field_expectations:
        expectation["schema_field_expectations"] = schema_field_expectations
    if site_structure_expectations:
        expectation["site_structure_expectations"] = site_structure_expectations
    return expectation


def _score_expected_fields(result_payload: dict[str, object], case: dict[str, object]) -> list[dict[str, object]]:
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


def _score_extraction_schema_fields(result_payload: dict[str, object], case: dict[str, object]) -> list[dict[str, object]]:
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

    return [
        {
            "field": field.name,
            "required": field.required,
            "actual": actual_fields.get(field.name),
            "passed": actual_fields.get(field.name) not in (None, "", [], {}),
        }
        for field in fields
    ]


def _score_site_structure_expectations(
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
