from __future__ import annotations

from typing import Any

from webarchiver.application.generated_benchmark_examples import score_example_expectations
from webarchiver.application.generated_benchmark_quality import (
    score_expected_fields,
    score_extraction_schema_fields,
    score_quality_expectations,
    score_site_structure_expectations,
)


def normalize_benchmark_cases(cases: list[str | dict[str, Any]]) -> list[dict[str, object]]:
    normalized_rows = [_benchmark_case_row(item=item) for item in cases]
    normalized_rows = [row for row in normalized_rows if row["url"]]
    if not normalized_rows:
        raise ValueError("benchmark_cases must include at least one non-empty URL")
    return normalized_rows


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


def _benchmark_case_row(*, item: str | dict[str, Any]) -> dict[str, object]:
    normalized = _normalize_benchmark_url_item(item)
    if normalized is None:
        raise ValueError("benchmark_cases must include at least one non-empty URL")
    return {
        "url": str(normalized["url"]),
        "expected_capture_kind": normalized["expected_capture_kind"],
        "metadata": normalized["metadata"],
    }


def _normalize_benchmark_url_item(item: str | dict[str, Any]) -> dict[str, object] | None:
    if isinstance(item, dict):
        raw_url = item.get("url")
        if not isinstance(raw_url, str):
            raise ValueError("benchmark_cases must contain string url values")
        url = raw_url.strip()
        expected_capture_kind = item.get("expected_capture_kind")
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else item.get("metadata_json")
    else:
        if not isinstance(item, str):
            raise ValueError("benchmark_cases must contain strings or objects with string url")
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
    field_expectations = score_expected_fields(result_payload, case)
    schema_field_expectations = score_extraction_schema_fields(result_payload, case)
    site_structure_expectations = score_site_structure_expectations(result_payload, case)
    quality_expectations = score_quality_expectations(result_payload, case)
    example_expectations = score_example_expectations(case)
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
