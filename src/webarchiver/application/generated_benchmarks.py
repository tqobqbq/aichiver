from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy.orm import Session

from webarchiver.extract.schemas import ExtractionSchema
from webarchiver.db.models import GeneratedScriptBenchmarkDataset, GeneratedScriptBenchmarkUrl


def _is_sqlalchemy_session(db: object) -> bool:
    return isinstance(db, Session)


def record_generated_script_benchmark_dataset(
    db: Session,
    *,
    name: str,
    urls: list[str | dict[str, Any]],
    description: str | None = None,
    apex_domain: str | None = None,
    source: str = "manual",
    metadata: dict | None = None,
) -> dict[str, object]:
    normalized_rows = [_benchmark_url_row(dataset_id=0, item=item) for item in urls]
    normalized_rows = [row for row in normalized_rows if row["url"]]
    if not normalized_rows:
        raise ValueError("benchmark dataset urls must include at least one non-empty URL")
    if _is_sqlalchemy_session(db):
        return _removed_benchmark_dataset_response(url_count=len(normalized_rows))
    dataset = GeneratedScriptBenchmarkDataset(
        name=name,
        description=description,
        apex_domain=apex_domain,
        source=source,
        metadata_json=metadata,
    )
    db.add(dataset)
    flush = getattr(db, "flush", None)
    if callable(flush):
        flush()
    dataset_id = int(getattr(dataset, "id", 0) or 0)
    for row_payload in normalized_rows:
        row_payload["dataset_id"] = dataset_id
        db.add(
            GeneratedScriptBenchmarkUrl(
                dataset_id=dataset_id,
                url=row_payload["url"],
                expected_capture_kind=row_payload["expected_capture_kind"],
                metadata_json=row_payload["metadata"],
                url_digest_prefix=hashlib.sha256(str(row_payload["url"]).encode("utf-8")).hexdigest()[:16],
            )
        )
    return dataset


def _removed_benchmark_dataset_response(*, url_count: int = 0) -> dict[str, object]:
    return {
        "profile": "generated-script-benchmark-dataset-removed-v1",
        "status": "removed",
        "reason": "generated script benchmark dataset tables were removed from the final schema",
        "record_status": "not_persisted_removed_ledger",
        "removed_tables": ["generated_script_benchmark_datasets", "generated_script_benchmark_urls"],
        "removed_ledger_table_query": False,
        "input_url_count": url_count,
        "datasets": [],
        "urls": [],
    }


def serialize_generated_script_benchmark_dataset(
    dataset: object,
    *,
    urls: list[object] | None = None,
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


def serialize_generated_script_benchmark_url(row: object) -> dict[str, object]:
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
        if isinstance(dataset, dict) and dataset.get("status") == "removed":
            return dataset
        return serialize_generated_script_benchmark_dataset(dataset, urls=self._dataset_url_rows(db, dataset_id=dataset.id))

    def get_dataset_urls(self, db: Session, *, dataset_id: int) -> list[str]:
        if _is_sqlalchemy_session(db):
            raise ValueError("generated script benchmark dataset tables were removed from the final schema")
        return [row.url for row in self._dataset_url_rows(db, dataset_id=dataset_id)]

    def get_dataset_cases(self, db: Session, *, dataset_id: int) -> list[dict[str, object]]:
        if _is_sqlalchemy_session(db):
            raise ValueError("generated script benchmark dataset tables were removed from the final schema")
        return [
            {
                "url": row.url,
                "expected_capture_kind": row.expected_capture_kind,
                "metadata": row.metadata_json,
            }
            for row in self._dataset_url_rows(db, dataset_id=dataset_id)
        ]

    def _dataset_url_rows(self, db: Session, *, dataset_id: int) -> list[object]:
        return (
            db.query(GeneratedScriptBenchmarkUrl)
            .filter(GeneratedScriptBenchmarkUrl.dataset_id == dataset_id)
            .order_by(GeneratedScriptBenchmarkUrl.id.asc())
            .all()
        )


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


def _benchmark_url_row(*, dataset_id: int, item: str | dict[str, Any]) -> dict[str, object]:
    normalized = _normalize_benchmark_url_item(item)
    if normalized is None:
        raise ValueError("benchmark dataset urls must include at least one non-empty URL")
    return {
        "dataset_id": dataset_id,
        "url": str(normalized["url"]),
        "expected_capture_kind": normalized["expected_capture_kind"],
        "metadata": normalized["metadata"],
    }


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
    quality_expectations = _score_quality_expectations(result_payload, case)
    example_expectations = _score_example_expectations(case)
    fields_passed = all(item["passed"] is True for item in field_expectations)
    schema_fields_passed = all(item["passed"] is True for item in schema_field_expectations)
    site_structure_passed = all(item["passed"] is True for item in site_structure_expectations)
    quality_passed = all(item["passed"] is True for item in quality_expectations)
    passed = (
        bool(trial_result.get("success"))
        and capture_kind_passed
        and fields_passed
        and schema_fields_passed
        and site_structure_passed
        and quality_passed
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
    if quality_expectations:
        expectation["quality_expectations"] = quality_expectations
    if example_expectations is not None:
        expectation["example_expectations"] = example_expectations
    return expectation


def _score_example_expectations(case: dict[str, object]) -> dict[str, object] | None:
    metadata = case.get("metadata")
    if not isinstance(metadata, dict):
        return None
    wanted_profiles = _example_profiles(metadata.get("wanted_examples"), source="wanted_examples")
    negative_profiles = _example_profiles(metadata.get("negative_examples"), source="negative_examples")
    field_profiles = _field_example_profiles(metadata.get("field_examples"))
    if not wanted_profiles and not negative_profiles and not field_profiles:
        return None
    fields = sorted(
        {
            str(profile["field"])
            for profile in [*wanted_profiles, *negative_profiles, *field_profiles]
            if isinstance(profile.get("field"), str) and profile.get("field")
        }
    )
    return {
        "profile": "autoscraper-inspired-benchmark-example-expectations-v1",
        "source": "benchmark_case.metadata",
        "wanted_example_count": len(wanted_profiles),
        "negative_example_count": len(negative_profiles),
        "field_example_count": len(field_profiles),
        "field_count": len(fields),
        "fields": fields,
        "wanted_example_profiles": wanted_profiles,
        "negative_example_profiles": negative_profiles,
        "field_example_profiles": field_profiles,
        "limitations": [
            "compact_example_fingerprints_only",
            "not_raw_example_values",
            "not_selector_model",
        ],
    }


def _example_profiles(value: object, *, source: str) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    profiles: list[dict[str, object]] = []
    for item in value:
        profile = _example_profile(item, source=source)
        if profile is not None:
            profiles.append(profile)
    return profiles


def _field_example_profiles(value: object) -> list[dict[str, object]]:
    if not isinstance(value, dict):
        return []
    profiles: list[dict[str, object]] = []
    for raw_field, raw_examples in value.items():
        field = str(raw_field).strip()
        if not field:
            continue
        examples = raw_examples if isinstance(raw_examples, list) else [raw_examples]
        for example in examples:
            text = _example_text(example)
            if text is None:
                continue
            profiles.append(
                {
                    "field": field,
                    "digest_prefix": _example_digest_prefix(text),
                    "source": "field_examples",
                }
            )
    return profiles


def _example_profile(value: object, *, source: str) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    field = str(value.get("field") or "").strip()
    text = _example_text(value)
    if not field or text is None:
        return None
    return {
        "field": field,
        "digest_prefix": _example_digest_prefix(text),
        "source": source,
    }


def _example_text(value: object) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if not isinstance(value, dict):
        return None
    for key in ("value", "text", "example"):
        candidate = value.get(key)
        if isinstance(candidate, str):
            text = candidate.strip()
            if text:
                return text
    return None


def _example_digest_prefix(value: str) -> str:
    return hashlib.sha256(value.strip().encode("utf-8")).hexdigest()[:16]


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


def _score_quality_expectations(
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
