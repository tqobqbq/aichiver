from __future__ import annotations

import copy
import hashlib
import html as html_lib
import json
import re
import statistics
import time
import tracemalloc
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterable

from webarchiver.site_ai.codec_benchmark_datasets import (
    BenchmarkGroup,
    BenchmarkPage,
    DragnetSyntheticCase,
    build_dragnet_synthetic_cases,
    load_swde_groups,
    split_group,
)
from webarchiver.site_ai.codec_benchmark_metrics import (
    FieldMapping,
    f1,
    flatten_record,
    learn_field_mapping,
    normalized_value,
    percentile,
    score_field_mapping,
    score_roles,
)
from webarchiver.site_ai.drift_hints import drift_hint
from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.extract import AssertResult, assert_extract
from webarchiver.site_ai.template_tree.induce import induce
from webarchiver.site_ai.template_tree.lex import Tok, tokenize
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.plan import DynamicTagPattern, Plan, compile_codec_html
from webarchiver.site_ai.template_tree.render import RenderedSpan, render, render_with_spans
from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal, text_byte_len
from webarchiver.site_ai.template_tree.tool import (
    induce_page_codec,
    profile_codec_holes,
    scan_codec_relations,
)


@dataclass(slots=True)
class _Candidate:
    index: int
    template: Template
    codec_html: str
    plan: Plan
    compile_seconds: float
    codec_fixed_point: bool
    codec_semantic_fixed_point: bool
    governance_passed: bool
    governance_error: str | None
    induction_self_consistent: bool
    raw_natural_induction: dict[str, object]
    induction_results: list[AssertResult]
    induction_elapsed: list[float]
    dev_results: list[AssertResult]
    dev_elapsed: list[float]
    test_results: list[AssertResult]
    test_elapsed: list[float]
    mapping: FieldMapping
    dev_field_score: dict[str, object]
    test_field_score: dict[str, object]
    dev_extractable_field_score: dict[str, object]
    test_extractable_field_score: dict[str, object]
    natural_induction: dict[str, object]
    natural_dev: dict[str, object]
    natural_test: dict[str, object]
    balanced_score: float
    supervised_score: float
    oracle_score: float


@dataclass(frozen=True, slots=True)
class _MutationExpectation:
    status: str
    record_preservation: str | None = None
    require_round_trip: bool = False

    def accepts(self, actual: str) -> bool:
        if self.status == "detected":
            return actual in _MUTATION_DETECTION_STATUSES
        return actual == self.status


_MUTATION_DETECTION_STATUSES = frozenset({"drift", "extract_incomplete", "route_mismatch"})
_REPAIR_SIGNAL_STATUSES = frozenset({"drift", "extract_incomplete", "route_mismatch", "unrouted"})
_MIXED_SELECTION_FAILURE_STATUSES = frozenset({
    "error",
    "tool_induction_failed",
    "no_compilable_unified_codec",
    "no_direct_form_oneof",
    "no_compilable_candidates",  # legacy report status
})
_ROUND_TRIP_ERROR_TYPE_LIMIT = 5
_SAME_TEMPLATE_MUTATIONS = {
    "whitespace_should_ok": _MutationExpectation("ok", record_preservation="semantic", require_round_trip=True),
    "data_change_should_ok": _MutationExpectation("ok", require_round_trip=True),
    "required_value_empty_should_incomplete": _MutationExpectation("extract_incomplete"),
    "attribute_order_should_ok": _MutationExpectation("ok", record_preservation="exact", require_round_trip=True),
    "attribute_quote_should_ok": _MutationExpectation("ok", record_preservation="exact", require_round_trip=True),
    "attribute_unquoted_should_ok": _MutationExpectation("ok", record_preservation="exact", require_round_trip=True),
    "stable_attribute_should_detect": _MutationExpectation("detected"),
    "stable_structure_should_detect": _MutationExpectation("detected"),
}
_FOREIGN_MUTATION = "foreign_should_route_mismatch"


def _validate_benchmark_configuration(
    *,
    max_swde_pages_per_site: int,
    induction_count: int,
    dev_count: int,
    test_count: int,
    dragnet_cases: int,
) -> None:
    if max_swde_pages_per_site <= 0:
        raise ValueError("max_swde_pages_per_site must be > 0")
    if induction_count < 2:
        raise ValueError("induction_count must be >= 2")
    if dev_count < 1:
        raise ValueError("dev_count must be >= 1")
    if test_count < 1:
        raise ValueError("test_count must be >= 1")
    if dragnet_cases < 0:
        raise ValueError("dragnet_cases must be >= 0")


def _error_payload(*, stage: str, exc: Exception, **identity: object) -> dict[str, object]:
    return {
        **identity,
        "status": "error",
        "stage": stage,
        "error_type": type(exc).__name__,
        "error": str(exc),
    }


def _benchmark_run_status(
    *,
    swde_groups: list[BenchmarkGroup],
    swde_rows: list[dict[str, Any]],
    dragnet_cases_requested: int,
    dragnet: list[DragnetSyntheticCase],
    dragnet_rows: list[dict[str, Any]],
    mixed_selection: dict[str, object],
) -> tuple[str, list[str]]:
    completed_swde = sum(row.get("status") == "ok" for row in swde_rows)
    completed_dragnet = sum(row.get("status") == "ok" for row in dragnet_rows)
    fatal: list[str] = []
    partial: list[str] = []
    if not swde_groups:
        fatal.append("no_swde_groups_loaded")
    elif not completed_swde:
        fatal.append("no_swde_groups_completed")
    elif completed_swde < len(swde_groups):
        partial.append("some_swde_groups_failed")
    if dragnet_cases_requested:
        if not dragnet:
            fatal.append("no_dragnet_cases_constructed")
        elif not completed_dragnet:
            fatal.append("no_dragnet_cases_completed")
        else:
            if len(dragnet) < dragnet_cases_requested:
                partial.append("fewer_dragnet_cases_constructed_than_requested")
            if completed_dragnet < len(dragnet):
                partial.append("some_dragnet_cases_failed")
    mixed_statuses = [mixed_selection.get("status")]
    structure_only = mixed_selection.get("structure_only")
    if isinstance(structure_only, dict):
        mixed_statuses.append(structure_only.get("status"))
    if any(status in _MIXED_SELECTION_FAILURE_STATUSES for status in mixed_statuses):
        partial.append("mixed_template_selection_failed")
    reasons = [*fatal, *partial]
    if fatal:
        return "failed", reasons
    if partial:
        return "partial", reasons
    return "ok", []


def _html_bytes(value: str) -> bytes:
    try:
        return value.encode("utf-8", errors="surrogateescape")
    except UnicodeEncodeError:
        return value.encode("utf-8", errors="surrogatepass")


def _text_sha256(value: str) -> str:
    return hashlib.sha256(_html_bytes(value)).hexdigest()


def _canonical_sha256(value: object) -> str:
    encoded = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def _page_manifest(page: BenchmarkPage) -> dict[str, object]:
    annotations = {
        "gold_fields": page.gold_fields,
        "roles": page.roles,
    }
    html_bytes = _html_bytes(page.html)
    content_sha256 = hashlib.sha256(html_bytes).hexdigest()
    annotation_sha256 = _canonical_sha256(annotations)
    fingerprint = _canonical_sha256({
        "dataset": page.dataset,
        "group": page.group,
        "page_id": page.page_id,
        "content_sha256": content_sha256,
        "annotation_sha256": annotation_sha256,
    })
    return {
        "page_id": page.page_id,
        "content_bytes": len(html_bytes),
        "content_sha256": content_sha256,
        "annotation_sha256": annotation_sha256,
        "fingerprint_sha256": fingerprint,
    }


def _pages_manifest(pages: Iterable[BenchmarkPage]) -> dict[str, object]:
    entries = [_page_manifest(page) for page in pages]
    return {
        "count": len(entries),
        "fingerprint_sha256": _canonical_sha256(entries),
        "pages": entries,
    }


def _split_manifest(
    *,
    induction: Iterable[BenchmarkPage],
    dev: Iterable[BenchmarkPage],
    test: Iterable[BenchmarkPage],
) -> dict[str, object]:
    manifests = {
        "induction": _pages_manifest(induction),
        "dev": _pages_manifest(dev),
        "test": _pages_manifest(test),
    }
    page_ids = {
        name: {str(row["page_id"]) for row in manifest["pages"]}
        for name, manifest in manifests.items()
    }
    content_hashes = {
        name: {str(row["content_sha256"]) for row in manifest["pages"]}
        for name, manifest in manifests.items()
    }
    pairs = (("induction", "dev"), ("induction", "test"), ("dev", "test"))
    page_id_overlaps = {
        f"{left}_vs_{right}": sorted(page_ids[left] & page_ids[right])
        for left, right in pairs
    }
    content_hash_overlaps = {
        f"{left}_vs_{right}": sorted(content_hashes[left] & content_hashes[right])
        for left, right in pairs
    }
    return {
        **manifests,
        "fingerprint_sha256": _canonical_sha256({
            name: manifest["fingerprint_sha256"]
            for name, manifest in manifests.items()
        }),
        "page_id_disjoint": not any(page_id_overlaps.values()),
        "content_hash_disjoint": not any(content_hash_overlaps.values()),
        "page_id_overlaps": page_id_overlaps,
        "content_hash_overlaps": content_hash_overlaps,
    }


def _swde_fingerprint(groups: Iterable[BenchmarkGroup]) -> str:
    return _canonical_sha256([
        {
            "group": group.name,
            "attributes": group.attributes,
            "pages": [_page_manifest(page)["fingerprint_sha256"] for page in group.pages],
        }
        for group in groups
    ])


def _dragnet_fingerprint(cases: Iterable[DragnetSyntheticCase]) -> str:
    return _canonical_sha256([
        {
            "source_id": case.source_id,
            "train": [_page_manifest(page)["fingerprint_sha256"] for page in case.train_pages],
            "test": [_page_manifest(page)["fingerprint_sha256"] for page in case.test_pages],
        }
        for case in cases
    ])


def _dragnet_split_manifest(case: DragnetSyntheticCase) -> dict[str, object]:
    train = _pages_manifest(case.train_pages)
    test = _pages_manifest(case.test_pages)
    train_ids = {str(row["page_id"]) for row in train["pages"]}
    test_ids = {str(row["page_id"]) for row in test["pages"]}
    train_hashes = {str(row["content_sha256"]) for row in train["pages"]}
    test_hashes = {str(row["content_sha256"]) for row in test["pages"]}
    return {
        "train": train,
        "test": test,
        "fingerprint_sha256": _canonical_sha256({
            "train": train["fingerprint_sha256"],
            "test": test["fingerprint_sha256"],
        }),
        "page_id_disjoint": train_ids.isdisjoint(test_ids),
        "content_hash_disjoint": train_hashes.isdisjoint(test_hashes),
        "page_id_overlaps": sorted(train_ids & test_ids),
        "content_hash_overlaps": sorted(train_hashes & test_hashes),
    }


def run_codec_dataset_benchmark(
    *,
    swde_root: str | Path,
    dragnet_root: str | Path,
    include_swde_sites: tuple[str, ...] | list[str] | None = None,
    max_swde_pages_per_site: int = 48,
    induction_count: int = 5,
    dev_count: int = 8,
    test_count: int = 12,
    dragnet_cases: int = 8,
    seed: str = "webarchiver-codec-bench-v1",
) -> dict[str, Any]:
    _validate_benchmark_configuration(
        max_swde_pages_per_site=max_swde_pages_per_site,
        induction_count=induction_count,
        dev_count=dev_count,
        test_count=test_count,
        dragnet_cases=dragnet_cases,
    )
    started = time.perf_counter()
    swde_groups = load_swde_groups(
        swde_root,
        include_sites=include_swde_sites,
        max_pages_per_site=max_swde_pages_per_site,
        seed=seed,
    )
    dragnet = build_dragnet_synthetic_cases(dragnet_root, limit=dragnet_cases, seed=seed)
    swde_rows: list[dict[str, Any]] = []
    for group_index, group in enumerate(swde_groups):
        try:
            induction, dev, test = split_group(
                group,
                induction_count=induction_count,
                dev_count=dev_count,
                test_count=test_count,
            )
        except Exception as exc:
            swde_rows.append({
                **_error_payload(group=group.name, stage="dataset_split", exc=exc),
                "requested_split": {
                    "induction": induction_count,
                    "dev": dev_count,
                    "test": test_count,
                },
                "available_pages": _pages_manifest(group.pages),
            })
            continue
        foreign_page = None
        if len(swde_groups) > 1:
            foreign_page = swde_groups[(group_index + 1) % len(swde_groups)].pages[0]
        tracing_before_group = tracemalloc.is_tracing()
        try:
            swde_rows.append(_run_swde_group(
                group,
                induction=induction,
                dev=dev,
                test=test,
                foreign_page=foreign_page,
            ))
        except Exception as exc:
            swde_rows.append({
                **_error_payload(group=group.name, stage="group_evaluation", exc=exc),
                "split": {"induction": len(induction), "dev": len(dev), "test": len(test)},
                "split_manifest": _split_manifest(induction=induction, dev=dev, test=test),
            })
        finally:
            if not tracing_before_group and tracemalloc.is_tracing():
                tracemalloc.stop()
    dragnet_rows: list[dict[str, Any]] = []
    for case in dragnet:
        try:
            dragnet_rows.append(_run_dragnet_case(case))
        except Exception as exc:
            dragnet_rows.append(_error_payload(source_id=case.source_id, stage="case_evaluation", exc=exc))
    mixed_selection = _run_mixed_selection_tracks(swde_groups, induction_count=min(3, induction_count))
    swde_summary = _summarize_swde(swde_rows)
    dragnet_summary = _summarize_dragnet(dragnet_rows)
    run_status, status_reasons = _benchmark_run_status(
        swde_groups=swde_groups,
        swde_rows=swde_rows,
        dragnet_cases_requested=dragnet_cases,
        dragnet=dragnet,
        dragnet_rows=dragnet_rows,
        mixed_selection=mixed_selection,
    )
    report: dict[str, Any] = {
        "status": run_status,
        "status_reasons": status_reasons,
        "profile": "webarchiver-codec-dataset-benchmark-v1",
        "uses_real_llm": False,
        "llm_policy": "deterministic-candidate-simulation-only",
        "seed": seed,
        "configuration": {
            "swde_root": str(Path(swde_root)),
            "dragnet_root": str(Path(dragnet_root)),
            "include_swde_sites": list(include_swde_sites or ()),
            "max_swde_pages_per_site": max_swde_pages_per_site,
            "induction_count": induction_count,
            "dev_count": dev_count,
            "test_count": test_count,
            "dragnet_cases": dragnet_cases,
            "dragnet_split": "training",
        },
        "datasets": {
            "swde": {
                "loaded_group_count": len(swde_groups),
                "completed_group_count": sum(row.get("status") == "ok" for row in swde_rows),
                "input_fingerprint_sha256": _swde_fingerprint(swde_groups),
                "groups": swde_rows,
                "summary": swde_summary,
            },
            "dragnet": {
                "constructed_case_count": len(dragnet),
                "completed_case_count": sum(row.get("status") == "ok" for row in dragnet_rows),
                "input_fingerprint_sha256": _dragnet_fingerprint(dragnet),
                "cases": dragnet_rows,
                "summary": dragnet_summary,
            },
        },
        "capabilities": {
            "mixed_template_selection": mixed_selection,
        },
        "elapsed_seconds": time.perf_counter() - started,
    }
    report["improvements"] = _find_improvements(report)
    return report


def _run_swde_group(
    group: BenchmarkGroup,
    *,
    induction: tuple[BenchmarkPage, ...],
    dev: tuple[BenchmarkPage, ...],
    test: tuple[BenchmarkPage, ...],
    foreign_page: BenchmarkPage | None,
) -> dict[str, Any]:
    split_manifest = _split_manifest(induction=induction, dev=dev, test=test)
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
        tracemalloc.reset_peak()
    induction_started = time.perf_counter()
    templates = induce([{"html": page.html, "url": page.url} for page in induction])
    induction_seconds = time.perf_counter() - induction_started
    induction_peak = None
    if not tracing:
        _current, induction_peak = tracemalloc.get_traced_memory()
        tracemalloc.reset_peak()
    candidates: list[_Candidate] = []
    candidate_errors: list[dict[str, object]] = []
    for index, template in enumerate(templates):
        raw_results, raw_elapsed = _evaluate(template, induction)
        raw_natural_induction = _natural_metrics(template, induction, raw_results, raw_elapsed)
        try:
            candidates.append(_build_candidate(
                index,
                template,
                raw_induction_results=raw_results,
                raw_natural_induction=raw_natural_induction,
                induction=induction,
                dev=dev,
                test=test,
                attributes=group.attributes,
            ))
        except Exception as exc:
            candidate_errors.append({
                "index": index,
                "error_type": type(exc).__name__,
                "error": str(exc),
                "raw_induction": raw_natural_induction,
            })
    if not candidates:
        group_peak = None
        if not tracing:
            _current, post_induction_peak = tracemalloc.get_traced_memory()
            group_peak = max(induction_peak or 0, post_induction_peak)
        if not tracing:
            tracemalloc.stop()
        return {
            "group": group.name,
            "status": "error",
            "error_type": "NoCompilableCandidates",
            "error": "no compilable codec candidates",
            "attributes": list(group.attributes),
            "split": {"induction": len(induction), "dev": len(dev), "test": len(test)},
            "split_manifest": split_manifest,
            "template_generation": {
                "candidate_count": len(templates),
                "compilable_candidate_count": 0,
                "candidate_errors": candidate_errors,
                "self_consistent_candidate_count": 0,
                "singleton_candidate_count": sum(template.sample_count == 1 for template in templates),
                "induction_seconds": induction_seconds,
                "induction_timing_instrumentation": "tracemalloc_enabled",
                "induction_tracemalloc_peak_bytes": induction_peak,
                "default_candidate_exposure_rate": 1.0 if templates else 0.0,
                "candidate_exposure_count": len(templates),
            },
            "runtime": {
                "tracemalloc_scope": "benchmark_group" if not tracing else "external_trace_unavailable",
                "tracemalloc_peak_bytes": group_peak,
            },
        }
    default = min(candidates, key=lambda candidate: candidate.index)
    maximal = _select_candidate(candidates, score="maximal")
    balanced = _select_candidate(candidates, score="balanced_score")
    supervised = _select_candidate(candidates, score="supervised_score")
    # Keep the test-labelled oracle isolated as an evaluation-only upper bound.
    oracle = _select_candidate(candidates, score="oracle_score")
    conservative_candidates = [
        candidate
        for candidate in candidates
        if candidate.induction_self_consistent
        and candidate.codec_fixed_point
        and candidate.codec_semantic_fixed_point
        and candidate.governance_passed
    ]
    selections = {
        "default": _selection_payload(default, oracle, strategy="default"),
        "maximal": _selection_payload(maximal, oracle, strategy="maximal"),
        "balanced": _selection_payload(balanced, oracle, strategy="balanced"),
        "supervised": _selection_payload(supervised, oracle, strategy="supervised"),
        "oracle_test_upper_bound": _selection_payload(oracle, oracle, strategy="oracle_test_upper_bound"),
        "conservative": (
            _selection_payload(
                _select_candidate(conservative_candidates, score="supervised_score"),
                oracle,
                strategy="conservative",
            )
            if conservative_candidates
            else {
                "abstained": True,
                "reason": "no_candidate_passed_self_consistency_fixed_point_and_governance",
                "candidate_count": len(candidates),
            }
        ),
    }
    # The production-shaped benchmark profile intentionally keeps the largest
    # induced template.  Drift is repair evidence, not an induction failure;
    # field-guided and conservative choices remain explicit comparison tracks.
    selected = maximal
    profile = profile_codec_holes(selected.codec_html, [{"html": page.html} for page in dev])
    relations = scan_codec_relations(selected.codec_html, [{"html": page.html} for page in dev])
    mutation_tracks = {}
    for partition, pages, baseline_results in (
        ("induction", induction, selected.induction_results),
        ("test", test, selected.test_results),
    ):
        baseline, mutations = _score_mutations(
            selected,
            pages,
            baseline_results,
            foreign_page=foreign_page,
        )
        mutation_tracks[partition] = {"baseline": baseline, "mutations": mutations}
    group_peak = None
    if not tracing:
        _current, post_induction_peak = tracemalloc.get_traced_memory()
        group_peak = max(induction_peak or 0, post_induction_peak)
    if not tracing:
        tracemalloc.stop()
    return {
        "group": group.name,
        "status": "ok",
        "attributes": list(group.attributes),
        "split": {"induction": len(induction), "dev": len(dev), "test": len(test)},
        "split_manifest": split_manifest,
        "template_generation": {
            "candidate_count": len(templates),
            "compilable_candidate_count": len(candidates),
            "candidate_errors": candidate_errors,
            "governance_passed_count": sum(candidate.governance_passed for candidate in candidates),
            "codec_fixed_point_count": sum(candidate.codec_fixed_point for candidate in candidates),
            "codec_semantic_fixed_point_count": sum(candidate.codec_semantic_fixed_point for candidate in candidates),
            "self_consistent_candidate_count": sum(candidate.induction_self_consistent for candidate in candidates),
            "singleton_candidate_count": sum(template.sample_count == 1 for template in templates),
            "induction_seconds": induction_seconds,
            "induction_page_count": len(induction),
            "induction_pages_per_second": (
                len(induction) / induction_seconds if induction_seconds else None
            ),
            "induction_seconds_per_page": (
                induction_seconds / len(induction) if induction else None
            ),
            "induction_timing_instrumentation": "tracemalloc_enabled",
            "induction_tracemalloc_peak_bytes": induction_peak,
            "default_candidate_exposure_rate": 1.0 if templates else 0.0,
            "candidate_exposure_count": len(templates),
        },
        "runtime": {
            "tracemalloc_scope": "benchmark_group" if not tracing else "external_trace_unavailable",
            "tracemalloc_peak_bytes": group_peak,
        },
        "candidate_audit": [_candidate_audit_payload(candidate) for candidate in candidates],
        "selections": selections,
        "selected_strategy": "maximal",
        "selected_candidate": selected.index,
        "assert_mutation_tracks": mutation_tracks,
        "evidence_tools": {
            "profile_input_samples": profile["input_sample_count"],
            "profile_matched_samples": profile["sample_count"],
            "profile_complete_samples": profile["complete_sample_count"],
            "profile_partial_samples": profile["partial_sample_count"],
            "profile_skipped_rate": profile["skipped_sample_count"] / max(1, profile["input_sample_count"]),
            "profile_hole_count": len(profile["holes"]),
            "relation_input_samples": relations["input_sample_count"],
            "relation_matched_samples": relations["sample_count"],
            "relation_complete_samples": relations["complete_sample_count"],
            "relation_partial_samples": relations["partial_sample_count"],
            "relation_skipped_rate": relations["skipped_sample_count"] / max(1, relations["input_sample_count"]),
            "equal_candidate_count": len(relations["equal_pairs"]),
            "derive_candidate_count": len(relations["derive_candidates"]),
        },
    }


def _build_candidate(
    index: int,
    template: Template,
    *,
    raw_induction_results: list[AssertResult],
    raw_natural_induction: dict[str, object],
    induction: tuple[BenchmarkPage, ...],
    dev: tuple[BenchmarkPage, ...],
    test: tuple[BenchmarkPage, ...],
    attributes: tuple[str, ...],
) -> _Candidate:
    codec_html = to_codec_html(template)
    compile_started = time.perf_counter()
    plan = compile_codec_html(codec_html, cache=False)
    compile_seconds = time.perf_counter() - compile_started
    reparsed = from_codec_html(codec_html)
    codec_fixed_point = to_codec_html(reparsed) == codec_html
    codec_semantic_fixed_point = codec_fixed_point and _hole_signatures(template) == _hole_signatures(reparsed)
    governance_passed, governance_error = _governance_result(template)
    induction_results, induction_elapsed = _evaluate(plan, induction)
    dev_results, dev_elapsed = _evaluate(plan, dev)
    test_results, test_elapsed = _evaluate(plan, test)
    dev_records = [result.extracted if result.status == "ok" else {} for result in dev_results]
    test_records = [result.extracted if result.status == "ok" else {} for result in test_results]
    mapping = learn_field_mapping(dev_records, dev, attributes)
    dev_field_score = score_field_mapping(dev_records, dev, mapping, attributes)
    test_field_score = score_field_mapping(test_records, test, mapping, attributes)
    extractable_dev_records = [result.extracted for result in dev_results]
    extractable_test_records = [result.extracted for result in test_results]
    extractable_mapping = learn_field_mapping(extractable_dev_records, dev, attributes)
    dev_extractable_field_score = score_field_mapping(
        extractable_dev_records,
        dev,
        extractable_mapping,
        attributes,
    )
    test_extractable_field_score = score_field_mapping(
        extractable_test_records,
        test,
        extractable_mapping,
        attributes,
    )
    natural_induction = _natural_metrics(plan, induction, induction_results, induction_elapsed)
    natural_dev = _natural_metrics(plan, dev, dev_results, dev_elapsed)
    natural_test = _natural_metrics(plan, test, test_results, test_elapsed)
    holes = len(list(plan.walk_holes()))
    residual = float(natural_dev["residual_ratio_mean"])
    ok_rate = float(natural_dev["ok_rate"])
    balanced_score = ok_rate - 0.25 * residual - min(0.2, holes / 5000)
    supervised_score = float(dev_field_score["micro_f1"]) + ok_rate - 0.25 * residual
    oracle_score = float(test_field_score["micro_f1"]) + float(natural_test["ok_rate"])
    raw_matches = {index for index, result in enumerate(raw_induction_results) if result.status == "ok"}
    serialized_matches = {index for index, result in enumerate(induction_results) if result.status == "ok"}
    induction_self_consistent = raw_matches == serialized_matches and len(raw_matches) >= template.sample_count
    return _Candidate(
        index=index,
        template=template,
        codec_html=codec_html,
        plan=plan,
        compile_seconds=compile_seconds,
        codec_fixed_point=codec_fixed_point,
        codec_semantic_fixed_point=codec_semantic_fixed_point,
        governance_passed=governance_passed,
        governance_error=governance_error,
        induction_self_consistent=induction_self_consistent,
        raw_natural_induction=raw_natural_induction,
        induction_results=induction_results,
        induction_elapsed=induction_elapsed,
        dev_results=dev_results,
        dev_elapsed=dev_elapsed,
        test_results=test_results,
        test_elapsed=test_elapsed,
        mapping=mapping,
        dev_field_score=dev_field_score,
        test_field_score=test_field_score,
        dev_extractable_field_score=dev_extractable_field_score,
        test_extractable_field_score=test_extractable_field_score,
        natural_induction=natural_induction,
        natural_dev=natural_dev,
        natural_test=natural_test,
        balanced_score=balanced_score,
        supervised_score=supervised_score,
        oracle_score=oracle_score,
    )


def _select_candidate(candidates: Iterable[_Candidate], *, score: str) -> _Candidate:
    ranked = list(candidates)
    if not ranked:
        raise ValueError("cannot select from an empty candidate set")
    return max(ranked, key=lambda candidate: _candidate_selection_key(candidate, score=score))


_DEV_SELECTION_PRIORITIES = {
    "balanced_score": (
        ("dev_status_coverage", "max"),
        ("dev_route_coverage", "max"),
        ("dev_residual_ratio_mean", "min"),
        ("template_hole_count", "min"),
        ("codec_bytes", "min"),
    ),
    "supervised_score": (
        ("dev_status_coverage", "max"),
        ("dev_route_coverage", "max"),
        ("dev_field_micro_f1", "max"),
        ("dev_extractable_field_micro_f1", "max"),
        ("dev_residual_ratio_mean", "min"),
        ("template_hole_count", "min"),
        ("codec_bytes", "min"),
    ),
}


def _template_literal_bytes(template: Template) -> int:
    """Count frozen literal bytes recursively, excluding hole samples."""
    total = 0
    for part in template.parts:
        if isinstance(part, str):
            total += text_byte_len(part)
            continue
        for child in part.subtemplates():
            total += _template_literal_bytes(child)
    return total


def _maximal_selection_key(candidate: _Candidate) -> tuple[int | float, ...]:
    template = candidate.plan.template
    return (
        template.sample_count,
        _template_literal_bytes(template),
        -len(list(candidate.plan.walk_holes())),
        -text_byte_len(candidate.codec_html),
        -candidate.index,
    )


def _candidate_selection_evidence(candidate: _Candidate) -> dict[str, float | int]:
    page_count = int(candidate.natural_dev["page_count"])
    statuses = candidate.natural_dev["status_counts"]
    if not isinstance(statuses, dict):
        raise TypeError("candidate dev status_counts must be a mapping")
    route_mismatches = int(statuses.get("route_mismatch", 0))
    return {
        "sample_count": candidate.plan.template.sample_count,
        "literal_bytes": _template_literal_bytes(candidate.plan.template),
        "dev_status_coverage": float(candidate.natural_dev["ok_rate"]),
        "dev_route_coverage": (page_count - route_mismatches) / page_count if page_count else 0.0,
        "dev_field_micro_f1": float(candidate.dev_field_score["micro_f1"]),
        "dev_extractable_field_micro_f1": float(candidate.dev_extractable_field_score["micro_f1"]),
        "dev_residual_ratio_mean": float(candidate.natural_dev["residual_ratio_mean"]),
        "template_hole_count": len(list(candidate.plan.walk_holes())),
        "codec_bytes": text_byte_len(candidate.codec_html),
    }


def _candidate_selection_key(candidate: _Candidate, *, score: str) -> tuple[float | int, ...]:
    if score == "maximal":
        return _maximal_selection_key(candidate)
    if score == "oracle_score":
        return (candidate.oracle_score, -candidate.index)
    try:
        priorities = _DEV_SELECTION_PRIORITIES[score]
    except KeyError as exc:
        raise ValueError(f"unknown candidate selection score: {score}") from exc
    evidence = _candidate_selection_evidence(candidate)
    key = tuple(
        evidence[name] if direction == "max" else -evidence[name]
        for name, direction in priorities
    )
    return (*key, -candidate.index)


def _candidate_selection_ranking(candidate: _Candidate, *, score: str) -> dict[str, object]:
    if score == "maximal":
        return {
            "mode": "maximal_template",
            "priority": [
                {"metric": "sample_count", "direction": "max"},
                {"metric": "literal_bytes", "direction": "max"},
                {"metric": "hole_count", "direction": "min"},
                {"metric": "codec_bytes", "direction": "min"},
            ],
            "values": {
                "sample_count": candidate.plan.template.sample_count,
                "literal_bytes": _template_literal_bytes(candidate.plan.template),
                "hole_count": len(list(candidate.plan.walk_holes())),
                "codec_bytes": text_byte_len(candidate.codec_html),
            },
            "effective_key": list(_maximal_selection_key(candidate)),
            "final_tie_break": "lowest_candidate_index",
        }
    if score == "oracle_score":
        return {
            "mode": "oracle_test_upper_bound",
            "priority": [{"metric": "oracle_test_score", "direction": "max"}],
            "values": {"oracle_test_score": candidate.oracle_score},
            "effective_key": list(_candidate_selection_key(candidate, score=score)),
            "final_tie_break": "lowest_candidate_index",
        }
    priorities = _DEV_SELECTION_PRIORITIES[score]
    evidence = _candidate_selection_evidence(candidate)
    return {
        "mode": "lexicographic_dev_evidence",
        "priority": [
            {"metric": name, "direction": direction}
            for name, direction in priorities
        ],
        "values": {name: evidence[name] for name, _direction in priorities},
        "effective_key": list(_candidate_selection_key(candidate, score=score)),
        "final_tie_break": "lowest_candidate_index",
    }


def _candidate_scores(candidate: _Candidate) -> dict[str, float]:
    return {
        "balanced_dev_score": candidate.balanced_score,
        "supervised_dev_score": candidate.supervised_score,
        "oracle_test_score": candidate.oracle_score,
    }


def _candidate_audit_payload(candidate: _Candidate) -> dict[str, object]:
    return {
        "candidate_index": candidate.index,
        "codec_sha256": _text_sha256(candidate.codec_html),
        "scores": _candidate_scores(candidate),
        "selection_evidence": _candidate_selection_evidence(candidate),
        "codec_fixed_point": candidate.codec_fixed_point,
        "codec_semantic_fixed_point": candidate.codec_semantic_fixed_point,
        "governance_passed": candidate.governance_passed,
        "induction_self_consistent": candidate.induction_self_consistent,
        "template": {
            "codec_bytes": text_byte_len(candidate.codec_html),
            "literal_bytes": _template_literal_bytes(candidate.plan.template),
            "hole_count": len(list(candidate.plan.walk_holes())),
            "sample_count": candidate.plan.template.sample_count,
            "confidence": candidate.plan.template.confidence,
        },
    }


def _selection_payload(
    candidate: _Candidate,
    oracle: _Candidate,
    *,
    strategy: str,
) -> dict[str, object]:
    scores = _candidate_scores(candidate)
    score_name = {
        "default": None,
        "maximal": "maximal",
        "balanced": "balanced_score",
        "supervised": "supervised_score",
        "conservative": "supervised_score",
        "oracle_test_upper_bound": "oracle_score",
    }[strategy]
    selection_score = {
        "default": None,
        "maximal": None,
        "balanced": scores["balanced_dev_score"],
        "supervised": scores["supervised_dev_score"],
        "conservative": scores["supervised_dev_score"],
        "oracle_test_upper_bound": scores["oracle_test_score"],
    }[strategy]
    return {
        "candidate_index": candidate.index,
        "selection_strategy": strategy,
        "uses_test_labels": strategy == "oracle_test_upper_bound",
        "selection_score": selection_score,
        "tie_break": "lowest_candidate_index",
        "scores": scores,
        "ranking": (
            _candidate_selection_ranking(candidate, score=score_name)
            if score_name is not None
            else {
                "mode": "generation_order",
                "priority": [{"metric": "candidate_index", "direction": "min"}],
                "values": {"candidate_index": candidate.index},
                "effective_key": [-candidate.index],
                "final_tie_break": "none",
            }
        ),
        "codec_sha256": _text_sha256(candidate.codec_html),
        "oracle_regret": oracle.oracle_score - candidate.oracle_score,
        "compile_seconds": candidate.compile_seconds,
        "codec_fixed_point": candidate.codec_fixed_point,
        "codec_semantic_fixed_point": candidate.codec_semantic_fixed_point,
        "governance_passed": candidate.governance_passed,
        "governance_error": candidate.governance_error,
        "induction_self_consistent": candidate.induction_self_consistent,
        "raw_induction": candidate.raw_natural_induction,
        "induction": candidate.natural_induction,
        "dev": candidate.natural_dev,
        "test": candidate.natural_test,
        "dev_fields": candidate.dev_field_score,
        "test_fields": candidate.test_field_score,
        "dev_extractable_fields": candidate.dev_extractable_field_score,
        "test_extractable_fields": candidate.test_extractable_field_score,
        "template": {
            "codec_bytes": text_byte_len(candidate.codec_html),
            "literal_bytes": _template_literal_bytes(candidate.plan.template),
            "hole_count": len(list(candidate.plan.walk_holes())),
            "sample_count": candidate.plan.template.sample_count,
            "confidence": candidate.plan.template.confidence,
        },
    }


def _hole_signatures(template: Template) -> tuple[tuple[object, ...], ...]:
    rows: list[tuple[object, ...]] = []

    def visit(current: Template, path: tuple[str | int, ...]) -> None:
        hole_ordinal = 0
        for part in current.parts:
            if isinstance(part, str):
                continue
            address = (*path, "hole", hole_ordinal)
            effective_min = part.min_count if part.min_count is not None else (part.count[0] if part.count else None)
            rows.append((
                address,
                part.field,
                part.kind,
                part.content_kind,
                part.count,
                effective_min,
                part.max_count,
                round(part.presence, 3),
                json.dumps(part.derive, ensure_ascii=False, sort_keys=True) if part.derive is not None else None,
                part.embedded,
                json.dumps(part.embedded_align, ensure_ascii=False, sort_keys=True) if part.embedded_align else None,
                part.volatile,
                part.opaque,
                part.default,
                part.assert_depth,
                part.extract,
            ))
            if part.item is not None:
                visit(part.item, (*address, "item"))
            if part.body is not None:
                visit(part.body, (*address, "body"))
            for name, arm in part.arms or ():
                visit(arm, (*address, "form", name))
            hole_ordinal += 1

    visit(template, ())
    return tuple(rows)


def _evaluate(plan: Template | Plan, pages: Iterable[BenchmarkPage]) -> tuple[list[AssertResult], list[float]]:
    results: list[AssertResult] = []
    elapsed: list[float] = []
    for page in pages:
        started = time.perf_counter()
        result = assert_extract(plan, page.html)
        elapsed.append(time.perf_counter() - started)
        results.append(result)
    return results, elapsed


def _residual_byte_summary(byte_counts: list[int], page_byte_counts: list[int]) -> dict[str, int | float]:
    ratios = [
        byte_count / page_byte_count if page_byte_count else 0.0
        for byte_count, page_byte_count in zip(byte_counts, page_byte_counts, strict=True)
    ]
    return {
        "total": sum(byte_counts),
        "mean_per_page": statistics.fmean(byte_counts) if byte_counts else 0.0,
        "ratio_mean": statistics.fmean(ratios) if ratios else 0.0,
        "ratio_p95": percentile(ratios, 0.95),
        "ratio_max": max(ratios, default=0.0),
    }


def _natural_metrics(
    plan: Template | Plan,
    pages: Iterable[BenchmarkPage],
    results: list[AssertResult],
    elapsed: list[float],
) -> dict[str, object]:
    pages = list(pages)
    statuses = Counter(result.status for result in results)
    drift_reasons = Counter(
        f"{item.kind}:{item.reason}"
        for result in results
        for item in result.drift
    )
    drift_examples = [
        {
            "page_id": page.page_id,
            "status": result.status,
            "drift_hint": drift_hint(result.drift),
            "items": [
                {"field": item.field, "kind": item.kind, "reason": item.reason}
                for item in result.drift[:5]
            ],
        }
        for page, result in zip(pages, results, strict=True)
        if result.drift
    ][:3]
    repair_signal_count = sum(statuses[status] for status in _REPAIR_SIGNAL_STATUSES)
    drift_item_count = sum(len(result.drift) for result in results)
    round_trip_total = round_trip_ok = 0
    all_round_trip_checked: Counter[str] = Counter()
    all_round_trip_passed: Counter[str] = Counter()
    render_error_types: Counter[str] = Counter()
    residual_ratios: list[float] = []
    page_byte_counts: list[int] = []
    declared_byte_counts: list[int] = []
    unexplained_byte_counts: list[int] = []
    for page, result in zip(pages, results, strict=True):
        page_bytes = text_byte_len(page.html)
        page_byte_counts.append(page_bytes)
        residual_ratios.append(float(result.quality.get("residual_bytes") or 0) / max(1, page_bytes))
        declared_byte_counts.append(int(result.residual_breakdown.get("declared_bytes") or 0))
        unexplained_byte_counts.append(int(result.residual_breakdown.get("unexplained_bytes") or 0))
        all_round_trip_checked[result.status] += 1
        if result.status == "ok":
            round_trip_total += 1
        try:
            rendered = render(plan, result.extracted)
        except Exception as exc:
            render_error_types[type(exc).__name__] += 1
            continue
        round_trip_passed = residual_round_trip_equal(rendered, page.html, result.residual, result.masks)
        all_round_trip_passed[result.status] += int(round_trip_passed)
        if result.status == "ok":
            round_trip_ok += int(round_trip_passed)
    total_seconds = sum(elapsed)
    zero_unexplained_page_count = sum(byte_count == 0 for byte_count in unexplained_byte_counts)
    all_round_trip_checked_total = sum(all_round_trip_checked.values())
    all_round_trip_passed_total = sum(all_round_trip_passed.values())
    return {
        "page_count": len(pages),
        "status_counts": dict(sorted(statuses.items())),
        "drift_reason_counts": dict(drift_reasons.most_common(12)),
        "drift_examples": drift_examples,
        "ok_rate": statuses["ok"] / len(pages) if pages else 0.0,
        "repair_signal_count": repair_signal_count,
        "repair_signal_rate": repair_signal_count / len(pages) if pages else 0.0,
        "drift_item_count": drift_item_count,
        "drift_items_per_page": drift_item_count / len(pages) if pages else 0.0,
        "round_trip_rate": round_trip_ok / round_trip_total if round_trip_total else 0.0,
        "round_trip_checked": round_trip_total,
        "round_trip_passed": round_trip_ok,
        "round_trip_eligible_rate": round_trip_total / len(pages) if pages else 0.0,
        "all_status_round_trip": {
            "checked": all_round_trip_checked_total,
            "passed": all_round_trip_passed_total,
            "rate": (
                all_round_trip_passed_total / all_round_trip_checked_total
                if all_round_trip_checked_total
                else 0.0
            ),
            "by_status": {
                status: {
                    "checked": checked,
                    "passed": all_round_trip_passed[status],
                    "rate": all_round_trip_passed[status] / checked if checked else 0.0,
                }
                for status, checked in sorted(all_round_trip_checked.items())
            },
            "render_error_count": sum(render_error_types.values()),
            "render_error_types": dict(
                sorted(render_error_types.items(), key=lambda item: (-item[1], item[0]))[
                    :_ROUND_TRIP_ERROR_TYPE_LIMIT
                ]
            ),
        },
        "residual_ratio_mean": statistics.fmean(residual_ratios) if residual_ratios else 0.0,
        "residual_ratio_p95": percentile(residual_ratios, 0.95),
        "residual_breakdown_summary": {
            "declared_bytes": _residual_byte_summary(declared_byte_counts, page_byte_counts),
            "unexplained_bytes": _residual_byte_summary(unexplained_byte_counts, page_byte_counts),
            "zero_unexplained_page_count": zero_unexplained_page_count,
            "zero_unexplained_page_rate": zero_unexplained_page_count / len(pages) if pages else 0.0,
        },
        "extract_seconds_mean": statistics.fmean(elapsed) if elapsed else 0.0,
        "extract_seconds_p50": percentile(elapsed, 0.50),
        "extract_seconds_p95": percentile(elapsed, 0.95),
        "pages_per_second": len(pages) / total_seconds if total_seconds else None,
    }


def _score_mutations(
    candidate: _Candidate,
    pages: tuple[BenchmarkPage, ...],
    baseline_results: list[AssertResult],
    *,
    foreign_page: BenchmarkPage | None,
) -> tuple[dict[str, object], dict[str, object]]:
    totals: Counter[str] = Counter()
    status_ok: Counter[str] = Counter()
    detected: Counter[str] = Counter()
    expected_status_passed: Counter[str] = Counter()
    status_record_passed: Counter[str] = Counter()
    strict_passed: Counter[str] = Counter()
    round_trip_totals: Counter[str] = Counter()
    round_trip_passed: Counter[str] = Counter()
    record_totals: Counter[str] = Counter()
    record_preserved: Counter[str] = Counter()
    exact_record_preserved: Counter[str] = Counter()
    semantic_record_preserved: Counter[str] = Counter()
    statuses: dict[str, Counter[str]] = defaultdict(Counter)
    baseline_statuses = Counter(result.status for result in baseline_results)
    baseline_eligible_count = baseline_statuses["ok"]

    def score(
        kind: str,
        result: AssertResult,
        page_html: str,
        *,
        baseline: AssertResult | None,
    ) -> None:
        expectation = (
            _MutationExpectation("route_mismatch")
            if kind == _FOREIGN_MUTATION
            else _SAME_TEMPLATE_MUTATIONS[kind]
        )
        totals[kind] += 1
        statuses[kind][result.status] += 1
        status_ok[kind] += int(result.status == "ok")
        detected[kind] += int(result.status in _MUTATION_DETECTION_STATUSES)
        status_matches = expectation.accepts(result.status)
        expected_status_passed[kind] += int(status_matches)

        preservation_matches = True
        if expectation.record_preservation is not None:
            if baseline is None:
                raise ValueError(f"mutation {kind} requires a baseline record")
            record_totals[kind] += 1
            exact_matches = result.extracted == baseline.extracted
            semantic_matches = _semantic_record_equal(candidate.plan, result.extracted, baseline.extracted)
            exact_record_preserved[kind] += int(exact_matches)
            semantic_record_preserved[kind] += int(semantic_matches)
            preservation_matches = (
                semantic_matches if expectation.record_preservation == "semantic" else exact_matches
            )
            record_preserved[kind] += int(preservation_matches)

        status_record_matches = status_matches and preservation_matches
        status_record_passed[kind] += int(status_record_matches)
        round_trip = _mutation_round_trip(candidate.plan, result, page_html)
        if round_trip is not None:
            round_trip_totals[kind] += 1
            round_trip_passed[kind] += int(round_trip)
        strict_passed[kind] += int(
            status_record_matches and (not expectation.require_round_trip or round_trip is True)
        )

    for page, baseline in zip(pages, baseline_results, strict=True):
        if baseline.status != "ok":
            continue
        variants = {
            "whitespace_should_ok": _whitespace_mutation(page.html),
            "data_change_should_ok": _gold_value_mutation(candidate.plan, page, baseline, empty=False),
            "required_value_empty_should_incomplete": _gold_value_mutation(
                candidate.plan,
                page,
                baseline,
                empty=True,
            ),
            "attribute_order_should_ok": _literal_attribute_mutation(candidate.plan, page.html, "order"),
            "attribute_quote_should_ok": _literal_attribute_mutation(candidate.plan, page.html, "quote"),
            "attribute_unquoted_should_ok": _literal_attribute_mutation(candidate.plan, page.html, "unquoted"),
            "stable_attribute_should_detect": _literal_attribute_mutation(candidate.plan, page.html, "value"),
            "stable_structure_should_detect": _stable_structure_mutation(candidate.plan, page.html),
        }
        for kind, mutated in variants.items():
            if mutated is None or mutated == page.html:
                continue
            result = assert_extract(candidate.plan, mutated)
            score(kind, result, mutated, baseline=baseline)
    if foreign_page is not None:
        result = assert_extract(candidate.plan, foreign_page.html)
        score(_FOREIGN_MUTATION, result, foreign_page.html, baseline=None)

    baseline_metrics = {
        "page_count": len(pages),
        "eligible_status": "ok",
        "baseline_eligible_count": baseline_eligible_count,
        "baseline_ineligible_count": len(pages) - baseline_eligible_count,
        "baseline_eligible_coverage": baseline_eligible_count / len(pages) if pages else 0.0,
        "status_counts": dict(sorted(baseline_statuses.items())),
    }
    included_kinds = set(_SAME_TEMPLATE_MUTATIONS)
    if foreign_page is not None:
        included_kinds.add(_FOREIGN_MUTATION)
    mutation_metrics = {
        kind: {
            "expectation": (
                "route_mismatch" if kind == _FOREIGN_MUTATION else _SAME_TEMPLATE_MUTATIONS[kind].status
            ),
            "record_preservation_mode": (
                None if kind == _FOREIGN_MUTATION else _SAME_TEMPLATE_MUTATIONS[kind].record_preservation
            ),
            "baseline_gated": kind != _FOREIGN_MUTATION,
            "total": totals[kind],
            "applicable_count": totals[kind],
            "baseline_eligible_count": (
                baseline_eligible_count if kind != _FOREIGN_MUTATION else None
            ),
            "not_applicable_count": (
                baseline_eligible_count - totals[kind] if kind != _FOREIGN_MUTATION else 0
            ),
            "mutation_coverage": (
                totals[kind] / baseline_eligible_count
                if kind != _FOREIGN_MUTATION and baseline_eligible_count
                else None
            ),
            "status_counts": dict(sorted(statuses[kind].items())),
            "status_ok_count": status_ok[kind],
            "status_ok_rate": status_ok[kind] / totals[kind] if totals[kind] else None,
            "detection_count": detected[kind],
            "detection_rate": detected[kind] / totals[kind] if totals[kind] else None,
            "expected_status_passed": expected_status_passed[kind],
            "expected_status_rate": (
                expected_status_passed[kind] / totals[kind] if totals[kind] else None
            ),
            "record_preservation_checked": record_totals[kind],
            "record_preserved": record_preserved[kind],
            "exact_record_preserved": exact_record_preserved[kind],
            "exact_record_preservation_rate": (
                exact_record_preserved[kind] / record_totals[kind]
                if record_totals[kind]
                else None
            ),
            "semantic_record_preserved": semantic_record_preserved[kind],
            "semantic_record_preservation_rate": (
                semantic_record_preserved[kind] / record_totals[kind]
                if record_totals[kind]
                else None
            ),
            "round_trip_rate": (
                round_trip_passed[kind] / round_trip_totals[kind]
                if round_trip_totals[kind]
                else None
            ),
            "round_trip_checked": round_trip_totals[kind],
            "round_trip_passed": round_trip_passed[kind],
            "record_preservation_rate": (
                record_preserved[kind] / record_totals[kind]
                if record_totals[kind]
                else None
            ),
            "status_record_preservation_passed": status_record_passed[kind],
            "status_record_preservation_rate": (
                status_record_passed[kind] / totals[kind] if totals[kind] else None
            ),
            "strict_all_conditions_passed": strict_passed[kind],
            "strict_all_conditions_rate": (
                strict_passed[kind] / totals[kind] if totals[kind] else None
            ),
            # Backward-compatible aliases: the old score was the strict conjunction.
            "passed": strict_passed[kind],
            "rate": strict_passed[kind] / totals[kind] if totals[kind] else None,
        }
        for kind in sorted(included_kinds)
    }
    return baseline_metrics, mutation_metrics


def _mutation_round_trip(plan: Plan, result: AssertResult, page_html: str) -> bool | None:
    if result.status == "route_mismatch":
        return None
    try:
        rendered = render(plan, result.extracted)
    except (KeyError, TypeError, ValueError):
        return False
    return residual_round_trip_equal(rendered, page_html, result.residual, result.masks)


def _run_dragnet_case(case: DragnetSyntheticCase) -> dict[str, Any]:
    templates = induce([{"html": page.html} for page in case.train_pages])
    if not templates:
        raise ValueError("no template induced")
    raw_template = templates[0]
    raw_plan = compile_codec_html(to_codec_html(raw_template), cache=False)
    raw_train_results, _ = _evaluate(raw_plan, case.train_pages)
    field_roles = _field_roles(raw_train_results, case.train_pages)
    profile = profile_codec_holes(to_codec_html(raw_template), [{"html": page.html} for page in case.train_pages])
    evidence_fields = {
        row["field"]
        for row in profile["holes"]
        if row["profile"]["volatile_shaped"] and not row["profile"]["url_shaped"]
    }
    noise_fields = {field for field, role in field_roles.items() if role == "noise"}
    content_fields = {field for field, role in field_roles.items() if role == "content"}
    all_varying_fields = noise_fields | content_fields
    strategies = {
        "identity": raw_template,
        "evidence": _with_volatile_fields(raw_template, evidence_fields),
        "aggressive": _with_volatile_fields(raw_template, all_varying_fields),
        "oracle_upper_bound": _with_volatile_fields(raw_template, noise_fields),
    }
    results: dict[str, dict[str, object]] = {}
    for name, template in strategies.items():
        plan = compile_codec_html(to_codec_html(template), cache=False)
        evaluated, elapsed = _evaluate(plan, case.test_pages)
        records = [result.extracted if result.status == "ok" else {} for result in evaluated]
        natural = _natural_metrics(plan, case.test_pages, evaluated, elapsed)
        roles = score_roles(records, case.test_pages)
        selected_fields = {hole.field for hole in plan.walk_holes() if hole.volatile}
        tp = len(selected_fields & noise_fields)
        fp = len(selected_fields & content_fields)
        fn = len(noise_fields - selected_fields)
        results[name] = {
            "natural": natural,
            "roles": roles,
            "volatile_selection": {
                "selected_count": len(selected_fields),
                "precision": tp / (tp + fp) if tp + fp else 0.0,
                "recall": tp / (tp + fn) if tp + fn else 0.0,
                "f1": f1(tp, fp, fn),
                "tp": tp,
                "fp": fp,
                "fn": fn,
            },
        }
    evidence_complete = float(results["evidence"]["roles"]["content_complete_without_noise_rate"])
    oracle_complete = float(results["oracle_upper_bound"]["roles"]["content_complete_without_noise_rate"])
    return {
        "source_id": case.source_id,
        "status": "ok",
        "split_manifest": _dragnet_split_manifest(case),
        "content_slot_count": case.content_slot_count,
        "noise_slot_count": case.noise_slot_count,
        "candidate_count": len(templates),
        "field_role_counts": dict(Counter(field_roles.values())),
        "profile": {
            "input_samples": profile["input_sample_count"],
            "matched_samples": profile["sample_count"],
            "skipped_rate": profile["skipped_sample_count"] / max(1, profile["input_sample_count"]),
            "volatile_shaped_count": len(evidence_fields),
        },
        "strategies": results,
        "evidence_oracle_regret": oracle_complete - evidence_complete,
    }


def _structure_only_group(group: BenchmarkGroup) -> BenchmarkGroup:
    return replace(
        group,
        pages=tuple(_structure_only_page(page) for page in group.pages),
    )


def _structure_only_page(page: BenchmarkPage) -> BenchmarkPage:
    html = re.sub(r"https?://[^\s\"'<>]+", "https://structure-only.invalid/", page.html, flags=re.IGNORECASE)
    site_name = page.group.rsplit("/", 1)[-1]
    if site_name:
        html = re.sub(re.escape(site_name), "site-neutral", html, flags=re.IGNORECASE)
    html = re.sub(
        r"<base\b[^>]*>",
        '<base data-wa-structure-only="1">',
        html,
        flags=re.IGNORECASE,
    )
    html = re.sub(
        r"<link\b(?=[^>]*\brel\s*=\s*([\"'])[^>]*\bcanonical\b[^>]*\1)[^>]*>",
        '<link rel="canonical">',
        html,
        flags=re.IGNORECASE,
    )
    return replace(page, html=html, url="")


def _field_roles(results: list[AssertResult], pages: Iterable[BenchmarkPage]) -> dict[str, str]:
    role_votes: dict[str, Counter[str]] = defaultdict(Counter)
    for result, page in zip(results, pages, strict=True):
        flattened = flatten_record(result.extracted if result.status == "ok" else {})
        content = {normalized_value(value) for value in (page.roles or {}).get("content", ())}
        noise = {normalized_value(value) for value in (page.roles or {}).get("noise", ())}
        for field, values in flattened.items():
            normalized = {normalized_value(value) for value in values}
            role_votes[field]["content"] += len(normalized & content)
            role_votes[field]["noise"] += len(normalized & noise)
    return {
        field: votes.most_common(1)[0][0]
        for field, votes in role_votes.items()
        if votes and votes.most_common(1)[0][1] > 0
    }


def _with_volatile_fields(template: Template, fields: set[str]) -> Template:
    authored = copy.deepcopy(template)
    for hole in authored.walk_holes():
        if hole.field in fields and hole.kind == "var" and not hole.embedded:
            hole.volatile = True
    return authored


def _governance_result(template: Template) -> tuple[bool, str | None]:
    try:
        from webarchiver.site_ai.codec_governance import prepare_codec_template

        prepare_codec_template(copy.deepcopy(template), apex_hostname=None)
        return True, None
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def _run_mixed_selection_tracks(
    groups: list[BenchmarkGroup],
    *,
    induction_count: int,
) -> dict[str, object]:
    tracks: dict[str, object] = {}
    for name, structure_only in (("url_aware", False), ("structure_only", True)):
        try:
            tracks[name] = _mixed_template_selection(
                groups,
                induction_count=induction_count,
                structure_only=structure_only,
            )
        except Exception as exc:
            tracks[name] = _error_payload(stage=f"mixed_template_selection.{name}", exc=exc)
    primary = dict(tracks["url_aware"])
    primary["structure_only"] = tracks["structure_only"]
    return primary


def _mixed_template_selection(
    groups: list[BenchmarkGroup],
    *,
    induction_count: int,
    structure_only: bool = False,
) -> dict[str, object]:
    eligible = [group for group in groups if len(group.pages) >= induction_count + 4]
    if len(eligible) < 2:
        return {"status": "not_enough_groups"}
    if structure_only:
        eligible = [_structure_only_group(group) for group in eligible]
    anchor = eligible[0]
    chosen = [anchor]
    for same_vertical in (True, False):
        match = next(
            (
                group
                for group in eligible[1:]
                if group not in chosen
                and ((group.name.partition("/")[0] == anchor.name.partition("/")[0]) is same_vertical)
            ),
            None,
        )
        if match is not None:
            chosen.append(match)
    for group in eligible[1:]:
        if len(chosen) >= min(3, len(eligible)):
            break
        if group not in chosen:
            chosen.append(group)
    train = [(group, page) for group in chosen for page in group.pages[:induction_count]]
    test = [(group, page) for group in chosen for page in group.pages[induction_count:induction_count + 4]]
    tool_result = induce_page_codec([{"html": page.html, "url": page.url} for _group, page in train])
    if tool_result.get("status") != "ok" or tool_result.get("unified") is not True:
        return {
            "status": "tool_induction_failed",
            "tool_status": tool_result.get("status"),
            "tool_reason": tool_result.get("reason"),
            "tool_unified": tool_result.get("unified"),
        }
    codec = str(tool_result["codec_html"])
    try:
        plan = compile_codec_html(codec, cache=False)
    except Exception as exc:
        return {
            "status": "no_compilable_unified_codec",
            "compile_error": f"{type(exc).__name__}: {exc}",
        }
    direct_oneofs = [hole for hole in plan.template.holes() if hole.kind == "oneof"]
    if len(direct_oneofs) != 1:
        return {
            "status": "no_direct_form_oneof",
            "direct_oneof_count": len(direct_oneofs),
            "tool_form_count": int(tool_result.get("form_count") or 0),
            "tool_form_names": list(tool_result.get("form_names") or ()),
        }
    routing_hole = direct_oneofs[0]
    form_names = [name for name, _arm in routing_hole.arms or ()]
    form_set = set(form_names)
    if len(form_names) < 2:
        return {
            "status": "no_direct_form_oneof",
            "direct_oneof_count": 1,
            "direct_form_count": len(form_names),
        }

    train_routes = {name: Counter() for name in form_names}
    train_statuses: Counter[str] = Counter()
    train_routed = 0
    for group, page in train:
        result = assert_extract(plan, page.html)
        train_statuses[result.status] += 1
        form = _selected_form(result, routing_hole.field, form_set)
        if form is not None:
            train_routes[form][group.name] += 1
            train_routed += 1
    labels: dict[str, dict[str, object]] = {}
    for form_name in form_names:
        counts = train_routes[form_name]
        if not counts:
            continue
        best_count = max(counts.values())
        acceptable_groups = sorted(group for group, count in counts.items() if count == best_count)
        labels[form_name] = {
            "form": form_name,
            "primary_group": acceptable_groups[0],
            "acceptable_groups": acceptable_groups,
            "train_match_counts": dict(sorted(counts.items())),
            "primary_tie_break": "lexicographically_lowest_group",
        }

    strict_correct = acceptable_correct = form_ambiguity = 0
    routed = discriminator_missing = wrong_route = acceptable_wrong_route = 0
    observed_forms: set[str] = set()
    test_statuses: Counter[str] = Counter()
    form_routes: dict[str, Counter[str]] = defaultdict(Counter)
    negative_counts: dict[str, list[int]] = {
        "same_vertical": [0, 0, 0],
        "cross_vertical": [0, 0, 0],
    }
    for group, page in test:
        result = assert_extract(plan, page.html)
        test_statuses[result.status] += 1
        selected_form = _selected_form(result, routing_hole.field, form_set)
        for form_name, label in labels.items():
            primary_group = str(label["primary_group"])
            if primary_group == group.name:
                continue
            bucket = (
                "same_vertical"
                if primary_group.partition("/")[0] == group.name.partition("/")[0]
                else "cross_vertical"
            )
            counts = negative_counts[bucket]
            counts[2] += 1
            counts[0] += int(selected_form == form_name)
            counts[1] += int(
                selected_form == form_name and group.name not in label["acceptable_groups"]
            )
        if selected_form is None:
            discriminator_missing += int(result.status == "ok")
            continue
        routed += 1
        observed_forms.add(selected_form)
        form_routes[group.name][selected_form] += 1
        selected_label = labels.get(selected_form)
        strict_match = selected_label is not None and selected_label["primary_group"] == group.name
        acceptable_match = (
            selected_label is not None and group.name in selected_label["acceptable_groups"]
        )
        strict_correct += int(strict_match)
        acceptable_correct += int(acceptable_match)
        form_ambiguity += int(
            selected_label is not None and len(selected_label["acceptable_groups"]) > 1
        )
        wrong_route += int(not strict_match)
        acceptable_wrong_route += int(not acceptable_match)
    governance_passed, governance_error = _governance_result(plan.template)
    unified_governance: dict[str, object] = {
        "status": "ok",
        "compile_passed": True,
        "governance_passed": governance_passed,
        "governance_error": governance_error,
        "heldout_status_counts": dict(sorted(test_statuses.items())),
    }
    test_count = len(test)
    declared_form_count = len(form_names)
    structural_decisions = tool_result.get("structural_decisions", [])
    return {
        "status": "ok",
        "selection_track": "structure_only" if structure_only else "url_aware",
        "unified": True,
        "expected_group_count": len(chosen),
        "compiled_codec_count": 1,
        "compile_count": 1,
        "routing_field": routing_hole.field,
        "form_count": declared_form_count,
        "form_names": form_names,
        "tool_form_count": int(tool_result.get("form_count") or 0),
        "tool_form_names": list(tool_result.get("form_names") or ()),
        "structural_decisions": (
            structural_decisions if isinstance(structural_decisions, (dict, list)) else []
        ),
        "form_labels": [labels[name] for name in form_names if name in labels],
        "labeled_form_count": len(labels),
        "unlabeled_form_count": declared_form_count - len(labels),
        "ambiguous_form_label_count": sum(
            len(label["acceptable_groups"]) > 1 for label in labels.values()
        ),
        "train_page_count": len(train),
        "train_routed_count": train_routed,
        "train_routing_coverage_rate": train_routed / len(train) if train else 0.0,
        "train_status_counts": dict(sorted(train_statuses.items())),
        "train_form_coverage_count": sum(bool(train_routes[name]) for name in form_names),
        "train_form_coverage_rate": (
            sum(bool(train_routes[name]) for name in form_names) / declared_form_count
            if declared_form_count
            else 0.0
        ),
        "page_count": test_count,
        "routed_page_count": routed,
        "routing_coverage_rate": routed / test_count if test_count else 0.0,
        "discriminator_missing_count": discriminator_missing,
        "form_coverage_count": len(observed_forms),
        "form_coverage_rate": len(observed_forms) / declared_form_count if declared_form_count else 0.0,
        "form_accuracy": strict_correct / test_count if test_count else 0.0,
        "acceptable_form_accuracy": acceptable_correct / test_count if test_count else 0.0,
        "form_ambiguity_count": form_ambiguity,
        "form_ambiguity_rate": form_ambiguity / test_count if test_count else 0.0,
        "wrong_route_count": wrong_route,
        "wrong_route_rate": wrong_route / test_count if test_count else 0.0,
        "acceptable_wrong_route_count": acceptable_wrong_route,
        "acceptable_wrong_route_rate": acceptable_wrong_route / test_count if test_count else 0.0,
        "test_status_counts": dict(sorted(test_statuses.items())),
        "form_routes": {
            group: dict(sorted(counts.items())) for group, counts in sorted(form_routes.items())
        },
        "negative_routing": {
            bucket: {
                "false_accept_count": counts[0],
                "acceptable_false_accept_count": counts[1],
                "checked": counts[2],
                "false_accept_rate": counts[0] / counts[2] if counts[2] else None,
                "acceptable_false_accept_rate": counts[1] / counts[2] if counts[2] else None,
            }
            for bucket, counts in negative_counts.items()
        },
        "groups": [group.name for group in chosen],
        "unified_oneof_governance": unified_governance,
        "legacy_candidate_fields": {
            "candidate_count": 1,
            "compilable_candidate_count": 1,
            "tool_top_level_exposure_count": 1,
            "candidate_exposure_rate": 1.0,
            "tool_requires_explicit_selection": False,
            "candidate_overlap_count": 0,
            "candidate_overlap_rate": 0.0,
            "note": "legacy candidate fields; unified form metrics are authoritative",
        },
    }


def _selected_form(result: AssertResult, field: str, allowed: set[str]) -> str | None:
    if result.status != "ok":
        return None
    value = result.extracted.get(field)
    if not isinstance(value, dict):
        return None
    form = value.get("form")
    return str(form) if form in allowed else None


def _whitespace_mutation(page_html: str) -> str:
    tokens = tokenize(page_html)
    markup_kinds = {"open", "void", "close", "comment", "doctype"}
    mutated: list[str] = []
    for index, token in enumerate(tokens):
        if (
            token.kind == "text"
            and token.raw.isspace()
            and index > 0
            and index + 1 < len(tokens)
            and tokens[index - 1].kind in markup_kinds
            and tokens[index + 1].kind in markup_kinds
        ):
            mutated.append("\n    ")
        else:
            mutated.append(token.raw)
    return "".join(mutated)


def _gold_value_mutation(
    plan: Plan,
    page: BenchmarkPage,
    baseline: AssertResult,
    *,
    empty: bool,
) -> str | None:
    flattened = flatten_record(baseline.extracted)
    rendered, spans = render_with_spans(plan, baseline.extracted)
    gold_values = [
        value
        for attribute in sorted(page.gold_fields or {})
        for value in (page.gold_fields or {})[attribute]
        if value
    ]
    for field in sorted(flattened):
        hole = _record_hole(plan, field)
        if hole is None or not _is_mutable_atomic_hole(hole):
            continue
        if empty and not _is_required_scalar_hole(hole):
            continue
        extracted = {normalized_value(value) for value in flattened[field]}
        for gold in gold_values:
            if normalized_value(gold) not in extracted:
                continue
            source_span = _atomic_source_span(
                field,
                gold,
                rendered=rendered,
                spans=spans,
                baseline=baseline,
                page_html=page.html,
            )
            if source_span is None:
                continue
            replacement = "" if empty else "BENCHMARK CHANGED DATA VALUE"
            start, end = source_span
            return page.html[:start] + replacement + page.html[end:]
    return None


def _atomic_source_span(
    field: str,
    gold: str,
    *,
    rendered: str,
    spans: list[RenderedSpan],
    baseline: AssertResult,
    page_html: str,
) -> tuple[int, int] | None:
    leaf = field.rsplit(".", 1)[-1]
    if not baseline.masks:
        for span in spans:
            value = rendered[span.start:span.end]
            if (
                span.kind == "hole"
                and span.field in {field, leaf}
                and normalized_value(value) == normalized_value(gold)
            ):
                window = _residual_page_window(
                    span.start,
                    span.end,
                    baseline.residual,
                    page_len=len(page_html),
                )
                source = _source_in_window(page_html, window, gold, value)
                if source is not None:
                    return source
    return _source_in_window(page_html, (0, len(page_html)), gold)


def _residual_page_window(
    start: int,
    end: int,
    residual: list[tuple[int, int, str]],
    *,
    page_len: int,
) -> tuple[int, int] | None:
    if end <= start:
        return None
    windows: list[tuple[int, int]] = []
    rendered_cursor = page_cursor = 0
    for op_start, op_end, original in residual:
        if op_start < rendered_cursor or op_end < op_start:
            return None
        overlap_start = max(start, rendered_cursor)
        overlap_end = min(end, op_start)
        if overlap_start < overlap_end:
            windows.append((
                page_cursor + overlap_start - rendered_cursor,
                page_cursor + overlap_end - rendered_cursor,
            ))
        op_page_start = page_cursor + op_start - rendered_cursor
        op_page_end = op_page_start + len(original)
        if start < op_end and op_start < end:
            windows.append((op_page_start, op_page_end))
        rendered_cursor = op_end
        page_cursor = op_page_end
    overlap_start = max(start, rendered_cursor)
    if overlap_start < end:
        windows.append((
            page_cursor + overlap_start - rendered_cursor,
            page_cursor + end - rendered_cursor,
        ))
    if not windows:
        return None
    page_start = min(window[0] for window in windows)
    page_end = max(window[1] for window in windows)
    return (page_start, page_end) if 0 <= page_start < page_end <= page_len else None


def _source_in_window(
    page_html: str,
    window: tuple[int, int] | None,
    gold: str,
    extracted: str | None = None,
) -> tuple[int, int] | None:
    if window is None:
        return None
    start, end = window
    fragment = page_html[start:end]
    for source in dict.fromkeys((html_lib.escape(gold, quote=False), gold, extracted)):
        if not source or fragment.count(source) != 1:
            continue
        offset = fragment.index(source)
        return start + offset, start + offset + len(source)
    return None


def _record_hole(plan: Plan, field_path: str) -> Hole | None:
    leaf = field_path.rsplit(".", 1)[-1]
    direct = [hole for hole in plan.walk_holes() if hole.field == field_path]
    candidates = direct or [hole for hole in plan.walk_holes() if hole.field == leaf]
    return candidates[0] if len(candidates) == 1 else None


def _is_mutable_atomic_hole(hole: Hole) -> bool:
    return (
        hole.kind == "var"
        and hole.content_kind == "atomic"
        and hole.stored
        and hole.extract
        and not hole.embedded
        and not hole.volatile
        and not hole.opaque
    )


def _is_required_scalar_hole(hole: Hole) -> bool:
    return _is_mutable_atomic_hole(hole) and hole.presence >= 1.0


def _semantic_record_equal(plan: Plan, left: dict, right: dict) -> bool:
    if left.get("form") != right.get("form"):
        return False
    left_flat = flatten_record(left)
    right_flat = flatten_record(right)
    if left_flat.keys() != right_flat.keys():
        return False
    for field, left_values in left_flat.items():
        right_values = right_flat[field]
        hole = _record_hole(plan, field)
        if hole is None or hole.content_kind != "rich_html":
            if left_values != right_values:
                return False
            continue
        if len(left_values) != len(right_values):
            return False
        if any(
            _semantic_html_tokens(left_value) != _semantic_html_tokens(right_value)
            for left_value, right_value in zip(left_values, right_values, strict=True)
        ):
            return False
    return True


def _semantic_html_tokens(value: str) -> tuple[tuple[object, ...], ...]:
    """Normalize rich HTML without erasing meaningful text whitespace.

    Canonical anchor matching intentionally folds whitespace in ordinary text. That
    is too permissive for extracted rich values: a whitespace run inside a text
    node can change the value, while indentation between two tags is presentation
    only. Keep raw-text bodies opaque and normalize tag syntax by parsed name and
    attributes so this comparison is independent of attribute order or quoting.
    """

    tokens = tokenize(value)
    markup_kinds = {"open", "void", "close", "comment", "doctype"}
    normalized: list[tuple[object, ...]] = []
    for index, token in enumerate(tokens):
        if (
            token.kind == "text"
            and token.raw.isspace()
            and (
                index == 0
                or index == len(tokens) - 1
                or (
                    tokens[index - 1].kind in markup_kinds
                    and tokens[index + 1].kind in markup_kinds
                )
            )
        ):
            continue
        if token.kind in {"open", "void"}:
            attrs = tuple(sorted((name, attr_value) for name, attr_value, _quote in token.attrs))
            normalized.append((token.kind, token.name, attrs))
        elif token.kind == "close":
            normalized.append((token.kind, token.name))
        elif token.kind == "rawtext":
            normalized.append((token.kind, token.name, token.raw))
        elif token.kind == "comment":
            normalized.append((token.kind, re.sub(r">\s+<", "><", token.raw)))
        else:
            normalized.append((token.kind, token.raw))
    return tuple(normalized)


def _stable_structure_mutation(plan: Plan, page_html: str) -> str | None:
    page_tokens = tokenize(page_html)
    for literal in _template_literals(plan.template):
        if not plan.anchor_for(literal).canonical:
            continue
        tokens = [
            token
            for token in tokenize(literal)
            if token.kind in {"open", "void", "close"}
            and token.raw.endswith(">")
            and page_html.count(token.raw) == 1
        ]
        tokens.sort(key=lambda token: token.kind == "close")
        for token in tokens:
            mutated = _mutate_tag_name(token)
            if mutated is not None:
                return page_html.replace(token.raw, mutated, 1)
    for anchor in plan.dynamic_anchors.values():
        for expected in anchor.pattern:
            if not isinstance(expected, DynamicTagPattern):
                continue
            for token in page_tokens:
                if page_html.count(token.raw) != 1 or not _benchmark_dynamic_tag_matches(expected, token):
                    continue
                mutated = _mutate_tag_name(token)
                if mutated is not None:
                    return page_html.replace(token.raw, mutated, 1)
    return None


def _mutate_tag_name(token: Tok) -> str | None:
    matched = re.match(r"<\s*/?\s*([^\s/>]+)", token.raw)
    if matched is None:
        return None
    start, end = matched.span(1)
    return f"{token.raw[:start]}wa-mutated-{matched.group(1)}{token.raw[end:]}"


def _literal_attribute_mutation(template: Template | Plan, page_html: str, mode: str) -> str | None:
    source = template.template if isinstance(template, Plan) else template
    try:
        plan = template if isinstance(template, Plan) else compile_codec_html(to_codec_html(source), cache=False)
    except ValueError:
        plan = None
    if plan is not None:
        dynamic = _dynamic_attribute_mutation(plan, page_html, mode)
        if dynamic is not None:
            return dynamic
    for literal in _template_literals(source):
        for token in tokenize(literal):
            if (
                token.kind not in {"open", "void"}
                or not token.raw.endswith(">")
                or not token.attrs
                or token.raw not in page_html
            ):
                continue
            mutated = _mutate_tag(token, mode)
            if mutated is not None and mutated != token.raw:
                return page_html.replace(token.raw, mutated, 1)
    return None


def _dynamic_attribute_mutation(plan: Plan, page_html: str, mode: str) -> str | None:
    page_tokens = tokenize(page_html)
    for anchor in plan.dynamic_anchors.values():
        for expected in anchor.pattern:
            if not isinstance(expected, DynamicTagPattern):
                continue
            fixed_names = {attr.name for attr in expected.attrs if not attr.captures}
            for token in page_tokens:
                if not _benchmark_dynamic_tag_matches(expected, token):
                    continue
                mutated = _mutate_tag(token, mode, value_names=fixed_names if mode == "value" else None)
                if mutated is not None and mutated != token.raw:
                    return page_html.replace(token.raw, mutated, 1)
    return None


def _benchmark_dynamic_tag_matches(expected: DynamicTagPattern, token: Tok) -> bool:
    if token.kind != expected.kind or token.name != expected.name:
        return False
    if len({name for name, _value, _quote in token.attrs}) != len(token.attrs):
        return False
    values = {name: value for name, value, _quote in token.attrs}
    if set(values) != {attr.name for attr in expected.attrs}:
        return False
    for attr in expected.attrs:
        value = values[attr.name]
        if attr.pattern is None:
            if value != attr.fixed_value:
                return False
        elif attr.pattern.fullmatch(value) is None:
            return False
    return True


def _template_literals(template: Template) -> Iterable[str]:
    for part in template.parts:
        if isinstance(part, str):
            yield part
            continue
        for child in part.subtemplates():
            yield from _template_literals(child)


def _mutate_tag(token: Tok, mode: str, *, value_names: set[str] | None = None) -> str | None:
    attrs = list(token.attrs)
    if len({name for name, _value, _quote in attrs}) != len(attrs):
        return None
    if mode == "order":
        if len(attrs) < 2:
            return None
        attrs.reverse()
    elif mode == "quote":
        index = next(
            (
                i
                for i, (_name, value, quote) in enumerate(attrs)
                if quote and ("'" if quote == '"' else '"') not in value
            ),
            None,
        )
        if index is None:
            return None
        name, value, quote = attrs[index]
        attrs[index] = (name, value, "'" if quote == '"' else '"')
    elif mode == "unquoted":
        index = next(
            (
                i
                for i, (_name, value, quote) in enumerate(attrs)
                if quote and re.fullmatch(r"[^\s\"'=<>`]+", value)
            ),
            None,
        )
        if index is None:
            return None
        name, value, _quote = attrs[index]
        attrs[index] = (name, value, "")
    elif mode == "value":
        index = next(
            (
                i
                for i, (name, value, _quote) in enumerate(attrs)
                if value and (value_names is None or name in value_names)
            ),
            None,
        )
        if index is None:
            return None
        name, value, quote = attrs[index]
        attrs[index] = (name, value + "-wa-mutated", quote)
    else:
        raise ValueError(f"unknown attribute mutation mode: {mode}")
    name_match = re.match(r"<\s*([^\s/>]+)", token.raw)
    if name_match is None:
        return None
    closing = " />" if token.raw.rstrip().endswith("/>") else ">"
    serialized = " ".join(_serialize_attr(*attr) for attr in attrs)
    return f"<{name_match.group(1)} {serialized}{closing}"


def _serialize_attr(name: str, value: str, quote: str) -> str:
    if quote:
        return f"{name}={quote}{value}{quote}"
    return name if value == "" else f"{name}={value}"


def _summarize_swde(rows: list[dict[str, Any]]) -> dict[str, object]:
    completed = [row for row in rows if row.get("status") == "ok"]
    if not completed:
        return {"status": "no_completed_groups"}
    strategies = ("default", "maximal", "balanced", "supervised", "oracle_test_upper_bound")
    summary: dict[str, object] = {"status": "ok", "group_count": len(completed)}
    for strategy in strategies:
        selected = [row["selections"][strategy] for row in completed]
        test_page_count = sum(int(item["test"]["page_count"]) for item in selected)
        test_statuses: Counter[str] = Counter()
        for item in selected:
            test_statuses.update(item["test"]["status_counts"])
        round_trip_checked = sum(int(item["test"]["round_trip_checked"]) for item in selected)
        round_trip_passed = sum(int(item["test"]["round_trip_passed"]) for item in selected)
        field_tp = sum(int(item["test_fields"]["tp"]) for item in selected)
        field_fp = sum(int(item["test_fields"]["fp"]) for item in selected)
        field_fn = sum(int(item["test_fields"]["fn"]) for item in selected)
        extractable_tp = sum(int(item["test_extractable_fields"]["tp"]) for item in selected)
        extractable_fp = sum(int(item["test_extractable_fields"]["fp"]) for item in selected)
        extractable_fn = sum(int(item["test_extractable_fields"]["fn"]) for item in selected)
        template_sample_counts = [int(item["template"]["sample_count"]) for item in selected]
        template_literal_bytes = [int(item["template"]["literal_bytes"]) for item in selected]
        template_hole_counts = [int(item["template"]["hole_count"]) for item in selected]
        template_codec_bytes = [int(item["template"]["codec_bytes"]) for item in selected]
        round_trip_groups = [item for item in selected if int(item["test"]["round_trip_checked"]) > 0]
        summary[strategy] = {
            "test_page_count": test_page_count,
            "test_status_counts": dict(sorted(test_statuses.items())),
            "natural_ok_rate_pooled": test_statuses["ok"] / test_page_count if test_page_count else 0.0,
            "raw_induction_ok_rate_mean": statistics.fmean(
                float(item["raw_induction"]["ok_rate"]) for item in selected
            ),
            "induction_ok_rate_mean": statistics.fmean(float(item["induction"]["ok_rate"]) for item in selected),
            "natural_ok_rate_mean": statistics.fmean(float(item["test"]["ok_rate"]) for item in selected),
            "repair_signal_rate_mean": statistics.fmean(
                float(item["test"].get("repair_signal_rate", 0.0)) for item in selected
            ),
            "drift_items_per_page_mean": statistics.fmean(
                float(item["test"].get("drift_items_per_page", 0.0)) for item in selected
            ),
            "induction_ok_rate_mean": statistics.fmean(
                float(item["induction"]["ok_rate"]) for item in selected
            ),
            "sample_count_mean": statistics.fmean(template_sample_counts),
            "literal_bytes_mean": statistics.fmean(template_literal_bytes),
            "hole_count_mean": statistics.fmean(template_hole_counts),
            "codec_bytes_mean": statistics.fmean(template_codec_bytes),
            "field_micro_f1_mean": statistics.fmean(float(item["test_fields"]["micro_f1"]) for item in selected),
            "field_micro_f1_pooled": f1(field_tp, field_fp, field_fn),
            "field_counts": {"tp": field_tp, "fp": field_fp, "fn": field_fn},
            "field_macro_f1_mean": statistics.fmean(float(item["test_fields"]["macro_f1"]) for item in selected),
            "extractable_field_micro_f1_mean": statistics.fmean(
                float(item["test_extractable_fields"]["micro_f1"]) for item in selected
            ),
            "extractable_field_micro_f1_pooled": f1(extractable_tp, extractable_fp, extractable_fn),
            "extractable_field_counts": {
                "tp": extractable_tp,
                "fp": extractable_fp,
                "fn": extractable_fn,
            },
            "extractable_field_macro_f1_mean": statistics.fmean(
                float(item["test_extractable_fields"]["macro_f1"]) for item in selected
            ),
            "round_trip_rate_mean": (
                statistics.fmean(float(item["test"]["round_trip_rate"]) for item in round_trip_groups)
                if round_trip_groups else None
            ),
            "round_trip_eligible_rate_mean": statistics.fmean(
                float(item["test"].get("round_trip_eligible_rate", 0.0)) for item in selected
            ),
            "round_trip_rate_pooled": (
                round_trip_passed / round_trip_checked if round_trip_checked else None
            ),
            "round_trip_checked": round_trip_checked,
            "round_trip_passed": round_trip_passed,
            "extract_seconds_p95_mean": statistics.fmean(
                float(item["test"]["extract_seconds_p95"]) for item in selected
            ),
            "oracle_regret_mean": statistics.fmean(float(item["oracle_regret"]) for item in selected),
        }
    summary["induction_seconds_mean"] = statistics.fmean(
        float(row["template_generation"]["induction_seconds"]) for row in completed
    )
    summary["induction_pages_per_second_mean"] = statistics.fmean(
        float(row["template_generation"]["induction_pages_per_second"])
        for row in completed
        if row["template_generation"].get("induction_pages_per_second") is not None
    )
    summary["induction_peak_bytes_mean"] = statistics.fmean(
        int(row["template_generation"]["induction_tracemalloc_peak_bytes"] or 0)
        for row in completed
    )
    summary["profile_skipped_rate_mean"] = statistics.fmean(
        float(row["evidence_tools"]["profile_skipped_rate"]) for row in completed
    )
    total_candidates = sum(int(row["template_generation"]["compilable_candidate_count"]) for row in completed)
    total_generated = sum(int(row["template_generation"]["candidate_count"]) for row in completed)
    summary["candidate_self_consistency_rate"] = (
        sum(int(row["template_generation"]["self_consistent_candidate_count"]) for row in completed)
        / max(1, total_candidates)
    )
    summary["singleton_candidate_rate"] = (
        sum(int(row["template_generation"]["singleton_candidate_count"]) for row in completed)
        / max(1, total_generated)
    )
    summary["codec_fixed_point_rate"] = (
        sum(int(row["template_generation"]["codec_fixed_point_count"]) for row in completed) / max(1, total_candidates)
    )
    summary["codec_semantic_fixed_point_rate"] = (
        sum(int(row["template_generation"]["codec_semantic_fixed_point_count"]) for row in completed)
        / max(1, total_candidates)
    )
    summary["governance_pass_rate"] = (
        sum(int(row["template_generation"]["governance_passed_count"]) for row in completed) / max(1, total_candidates)
    )
    summary["conservative_coverage"] = sum(
        row["selections"]["conservative"].get("abstained") is not True for row in completed
    ) / len(completed)
    summary["mutation_tracks"] = {
        partition: _summarize_mutation_track(completed, partition=partition)
        for partition in ("induction", "test")
    }
    return summary


def _summarize_mutation_track(
    rows: list[dict[str, Any]],
    *,
    partition: str,
) -> dict[str, object]:
    tracks = [row["assert_mutation_tracks"][partition] for row in rows]
    baseline_pages = sum(int(track["baseline"]["page_count"]) for track in tracks)
    baseline_eligible = sum(int(track["baseline"]["baseline_eligible_count"]) for track in tracks)
    baseline_statuses: Counter[str] = Counter()
    for track in tracks:
        baseline_statuses.update(track["baseline"]["status_counts"])
    strict_rates = _aggregate_mutation_rates(
        tracks,
        numerator="strict_all_conditions_passed",
        denominator="total",
    )
    return {
        "baseline": {
            "page_count": baseline_pages,
            "baseline_eligible_count": baseline_eligible,
            "baseline_eligible_coverage": (
                baseline_eligible / baseline_pages if baseline_pages else 0.0
            ),
            "status_counts": dict(sorted(baseline_statuses.items())),
        },
        "strict_all_conditions_rates": strict_rates,
        "status_ok_rates": _aggregate_mutation_rates(
            tracks,
            numerator="status_ok_count",
            denominator="total",
        ),
        "detection_rates": _aggregate_mutation_rates(
            tracks,
            numerator="detection_count",
            denominator="total",
        ),
        "record_preservation_rates": _aggregate_mutation_rates(
            tracks,
            numerator="record_preserved",
            denominator="record_preservation_checked",
        ),
        "exact_record_preservation_rates": _aggregate_mutation_rates(
            tracks,
            numerator="exact_record_preserved",
            denominator="record_preservation_checked",
        ),
        "semantic_record_preservation_rates": _aggregate_mutation_rates(
            tracks,
            numerator="semantic_record_preserved",
            denominator="record_preservation_checked",
        ),
        "round_trip_rates": _aggregate_mutation_rates(
            tracks,
            numerator="round_trip_passed",
            denominator="round_trip_checked",
        ),
        "status_record_preservation_rates": _aggregate_mutation_rates(
            tracks,
            numerator="status_record_preservation_passed",
            denominator="total",
        ),
        "applicability": _aggregate_mutation_applicability(tracks),
    }


def _aggregate_mutation_rates(
    tracks: list[dict[str, Any]],
    *,
    numerator: str,
    denominator: str,
) -> dict[str, float | None]:
    counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for track in tracks:
        for kind, payload in track["mutations"].items():
            counts[kind][0] += int(payload[numerator])
            counts[kind][1] += int(payload[denominator])
    return {
        kind: passed / total if total else None
        for kind, (passed, total) in sorted(counts.items())
    }


def _aggregate_mutation_applicability(tracks: list[dict[str, Any]]) -> dict[str, dict[str, object]]:
    """Pool mutation applicability without turning uncovered samples into passes."""

    applicable_counts: Counter[str] = Counter()
    not_applicable_counts: Counter[str] = Counter()
    baseline_gated: set[str] = set()
    kinds: set[str] = set()
    for track in tracks:
        for kind, payload in track["mutations"].items():
            kinds.add(kind)
            applicable_counts[kind] += int(payload.get("applicable_count", payload.get("total", 0)))
            not_applicable_counts[kind] += int(payload.get("not_applicable_count", 0))
            if payload.get("baseline_gated", False):
                baseline_gated.add(kind)

    result: dict[str, dict[str, object]] = {}
    for kind in sorted(kinds):
        applicable = applicable_counts[kind]
        not_applicable = not_applicable_counts[kind]
        eligible = applicable + not_applicable
        result[kind] = {
            "baseline_gated": kind in baseline_gated,
            "total": applicable,
            "applicable_count": applicable,
            "not_applicable_count": not_applicable,
            "eligible_count": eligible,
            "coverage": applicable / eligible if eligible else None,
        }
    return result


def _summarize_dragnet(rows: list[dict[str, Any]]) -> dict[str, object]:
    completed = [row for row in rows if row.get("status") == "ok"]
    if not completed:
        return {"status": "no_completed_cases"}
    summary: dict[str, object] = {"status": "ok", "case_count": len(completed)}
    for strategy in ("identity", "evidence", "aggressive", "oracle_upper_bound"):
        items = [row["strategies"][strategy] for row in completed]
        content_tp = sum(int(item["roles"]["content_tp"]) for item in items)
        content_fn = sum(int(item["roles"]["content_fn"]) for item in items)
        noise_leaked = sum(int(item["roles"]["noise_leaked"]) for item in items)
        page_count = sum(int(item["roles"]["page_count"]) for item in items)
        complete_count = sum(
            int(item["roles"]["content_complete_without_noise_count"])
            for item in items
        )
        round_trip_checked = sum(int(item["natural"]["round_trip_checked"]) for item in items)
        round_trip_passed = sum(int(item["natural"]["round_trip_passed"]) for item in items)
        summary[strategy] = {
            "page_count": page_count,
            "natural_ok_rate_mean": statistics.fmean(float(item["natural"]["ok_rate"]) for item in items),
            "content_recall_mean": statistics.fmean(float(item["roles"]["content_recall"]) for item in items),
            "content_recall_pooled": content_tp / (content_tp + content_fn) if content_tp + content_fn else 0.0,
            "noise_leakage_rate_mean": statistics.fmean(float(item["roles"]["noise_leakage_rate"]) for item in items),
            "noise_leakage_rate_pooled": (
                noise_leaked / (noise_leaked + content_tp) if noise_leaked + content_tp else 0.0
            ),
            "role_counts": {
                "content_tp": content_tp,
                "content_fn": content_fn,
                "noise_leaked": noise_leaked,
            },
            "content_complete_without_noise_rate_mean": statistics.fmean(
                float(item["roles"]["content_complete_without_noise_rate"]) for item in items
            ),
            "content_complete_without_noise_rate_pooled": (
                complete_count / page_count if page_count else 0.0
            ),
            "content_complete_without_noise_count": complete_count,
            "volatile_f1_mean": statistics.fmean(float(item["volatile_selection"]["f1"]) for item in items),
            "round_trip_rate_mean": statistics.fmean(float(item["natural"]["round_trip_rate"]) for item in items),
            "round_trip_rate_pooled": (
                round_trip_passed / round_trip_checked if round_trip_checked else None
            ),
            "round_trip_checked": round_trip_checked,
            "round_trip_passed": round_trip_passed,
        }
    summary["evidence_oracle_regret_mean"] = statistics.fmean(
        float(row["evidence_oracle_regret"]) for row in completed
    )
    return summary


def _find_improvements(report: dict[str, Any]) -> list[dict[str, str]]:
    improvements: list[dict[str, str]] = []
    swde = report["datasets"]["swde"]["summary"]
    dragnet = report["datasets"]["dragnet"]["summary"]
    mixed = report["capabilities"]["mixed_template_selection"]
    if report.get("status") != "ok":
        reasons = ", ".join(report.get("status_reasons") or ("unspecified",))
        improvements.append(_improvement(
            "P0", "benchmark execution", f"Benchmark run status is {report.get('status')}: {reasons}.",
            "Resolve dataset, evaluation, or capability-probe failures before interpreting aggregate quality metrics.",
        ))
    if report["datasets"]["swde"]["completed_group_count"] < report["datasets"]["swde"]["loaded_group_count"]:
        improvements.append(_improvement(
            "P0", "real-page induction", "Some SWDE groups failed before producing a compilable codec.",
            "Bucket induction/compile failures and harden malformed-page or unanchored-iterator handling.",
        ))
    if swde.get("status") == "ok":
        maximal = swde.get("maximal") or swde.get("supervised")
        induction_ok_rate = float(maximal.get("induction_ok_rate_mean", 1.0) or 0.0)
        extractable_f1 = float(
            maximal.get("extractable_field_micro_f1_mean", maximal.get("field_micro_f1_mean", 0.0)) or 0.0
        )
        if float(swde.get("candidate_self_consistency_rate") or 0.0) < 1.0:
            improvements.append(_improvement(
                "P0", "induction self-consistency",
                (
                    f"Only {float(swde.get('candidate_self_consistency_rate') or 0.0):.1%} of candidates "
                    "preserve their certified induction matches before and after serialization."
                ),
                "Reject self-inconsistent candidates before serialization; fix iterator/optional boundary induction.",
            ))
        if float(swde.get("singleton_candidate_rate") or 0.0) > 0.50:
            improvements.append(_improvement(
                "P1", "candidate fragmentation",
                f"{float(swde['singleton_candidate_rate']):.1%} of generated candidates cover one induction page.",
                "Prefer verified no-iterator or local anchor-envelope candidates before splitting a structural cluster.",
            ))
        if float(swde.get("codec_fixed_point_rate") or 0.0) < 1.0:
            improvements.append(_improvement(
                "P0", "codec serialization fixed point",
                f"Real-page codec fixed-point rate is {float(swde['codec_fixed_point_rate']):.1%}.",
                (
                    "Diff real iterator/optional codecs across to_codec_html(from_codec_html(codec)) "
                    "and preserve control metadata exactly once."
                ),
            ))
        if float(swde.get("codec_semantic_fixed_point_rate") or 0.0) < 1.0:
            improvements.append(_improvement(
                "P0", "codec semantic fixed point",
                (
                    f"Only {float(swde.get('codec_semantic_fixed_point_rate') or 0.0):.1%} of candidates "
                    "preserve both codec text and hole semantics."
                ),
                "Uniformly escape literal marker syntax, including raw-text elements, and compare hole signatures.",
            ))
        if induction_ok_rate < 1.0:
            improvements.append(_improvement(
                "P0", "generated-page assertion",
                (
                    "The selected maximal template does not replay every page used to generate its "
                    f"cluster without assertion failure (ok rate={induction_ok_rate:.3f})."
                ),
                "Do not promote a template until all of its induction pages are drift-free and round-trip clean.",
            ))
        if float(maximal["natural_ok_rate_mean"]) < 0.95:
            improvements.append(_improvement(
                "P1", "heldout drift repair load",
                (
                    f"The maximal template accepts {float(maximal['natural_ok_rate_mean']):.3f} of heldout pages; "
                    f"the remaining pages are repair signals, not induction failures."
                ),
                "Summarize drift evidence, re-induce deterministically with repair pages, and verify historical pages before promotion.",
            ))
        if extractable_f1 < 0.80:
            improvements.append(_improvement(
                "P0", "structured field extraction",
                (
                    f"SWDE extractable field micro-F1 for the maximal template is "
                    f"{extractable_f1:.3f}."
                ),
                "Expose candidate fields with stable addresses and improve value-boundary/semantic rename selection.",
            ))
        round_trip_rate = maximal.get("round_trip_rate_pooled")
        if round_trip_rate is not None and float(round_trip_rate) < 1.0:
            improvements.append(_improvement(
                "P0", "round trip",
                f"Masked round-trip rate for accepted maximal pages is {float(round_trip_rate):.3f}.",
                "Inspect residual overlap/boundary failures before using codec records as archival substitutes.",
            ))
        if float(swde.get("profile_skipped_rate_mean") or 0.0) > 0.10:
            improvements.append(_improvement(
                "P0", "evidence survivor bias",
                (
                    "profile_codec_holes skipped "
                    f"{float(swde['profile_skipped_rate_mean']):.1%} of dev samples on average."
                ),
                "Make matched coverage a hard selector feature and report evidence over rejected samples separately.",
            ))
        mutation_tracks = swde.get("mutation_tracks", {})
        induction_mutations = mutation_tracks.get("induction", {})
        mutation_baseline = induction_mutations.get("baseline", swde.get("mutation_baseline", {}))
        mutation_baseline_coverage = mutation_baseline.get("baseline_eligible_coverage")
        if mutation_baseline_coverage is not None and float(mutation_baseline_coverage) < 0.95:
            improvements.append(_improvement(
                "P0", "mutation baseline coverage",
                (
                    "Only "
                    f"{float(mutation_baseline_coverage):.1%} of induction pages were baseline-ok and "
                    "eligible for same-template mutation scoring."
                ),
                "Fix natural-page generalization before interpreting conditional mutation rates as site-wide rates.",
            ))
        mutation_applicability = induction_mutations.get(
            "applicability",
            swde.get("mutation_applicability", {}),
        )
        for kind, label, recommendation in (
            (
                "data_change_should_ok",
                "data-change mutation applicability",
                "Ensure baseline records expose a gold-aligned mutable atomic value before scoring data changes.",
            ),
            (
                "required_value_empty_should_incomplete",
                "required-empty mutation applicability",
                "Ensure the induced codec exposes a required stored scalar hole before scoring required deletion.",
            ),
        ):
            applicability = mutation_applicability.get(kind)
            if not isinstance(applicability, dict):
                continue
            applicable_count = int(
                applicability.get("applicable_count", applicability.get("total", 0)) or 0
            )
            coverage = applicability.get("coverage")
            if applicable_count == 0:
                coverage_text = "n/a" if coverage is None else f"{float(coverage):.1%}"
                improvements.append(_improvement(
                    "P1",
                    label,
                    (
                        f"No applicable samples were generated (total=0; coverage={coverage_text}); this is "
                        "diagnostic when values are intentionally frozen or no required scalar exists."
                    ),
                    "Measure frozen-literal drift separately and add dynamic-hole cases without weakening stable anchors.",
                ))
            elif coverage is not None and float(coverage) < 0.95:
                improvements.append(_improvement(
                    "P1",
                    label,
                    (
                        f"Only {float(coverage):.1%} of eligible pages produced an applicable mutation "
                        f"(total={applicable_count}); frozen literals and absent required fields are expected "
                        "to be not applicable."
                    ),
                    "Report dynamic-hole coverage separately from frozen-literal drift; do not loosen stable anchors solely to increase applicability.",
                ))
        induction_rates = induction_mutations.get("strict_all_conditions_rates", swde.get("mutation_rates", {}))
        data_change = induction_rates.get("data_change_should_ok")
        if data_change is not None and float(data_change) < 0.95:
            improvements.append(_improvement(
                "P1", "data-vs-template classification",
                f"Only {float(data_change):.1%} of labeled value changes remained ok.",
                "Prevent stable-looking sample values from being frozen as literals; add mutation regression cases.",
            ))
        required_empty = induction_rates.get(
            "required_value_empty_should_incomplete"
        )
        if required_empty is not None and float(required_empty) < 0.95:
            improvements.append(_improvement(
                "P0", "required-value assertion",
                (
                    "Only "
                    f"{float(required_empty):.1%} of applicable required-value deletions became "
                    "extract_incomplete."
                ),
                "Preserve required scalar presence checks and reject records missing a required stored value.",
            ))
        semantic_attribute_rates = induction_mutations.get(
            "status_record_preservation_rates",
            swde.get("mutation_status_record_preservation_rates", swde.get("mutation_rates", {})),
        )
        for kind in ("attribute_order_should_ok", "attribute_quote_should_ok", "attribute_unquoted_should_ok"):
            rate = semantic_attribute_rates.get(kind)
            if rate is not None and float(rate) < 0.95:
                improvements.append(_improvement(
                    "P0", "semantic attribute matching",
                    (
                        f"Only {float(rate):.1%} of {kind.removesuffix('_should_ok')} mutations "
                        "remained ok with their baseline record preserved."
                    ),
                    "Keep exact matching as the fast path, then compare complete tag attributes by name/value.",
                ))
        stable_attribute = induction_mutations.get(
            "detection_rates",
            swde.get("mutation_detection_rates", swde.get("mutation_rates", {})),
        ).get("stable_attribute_should_detect")
        if stable_attribute is not None and float(stable_attribute) < 0.95:
            improvements.append(_improvement(
                "P0", "stable attribute assertion",
                f"Only {float(stable_attribute):.1%} of stable attribute changes were detected.",
                "Treat quote/order as syntax but continue asserting stable attribute names and values.",
            ))
    if mixed.get("status") == "ok" and float(mixed.get("routing_coverage_rate") or 0.0) < 1.0:
        improvements.append(_improvement(
            "P0", "unified form routing coverage",
            (
                f"Only {float(mixed.get('routing_coverage_rate') or 0.0):.1%} of mixed pages "
                "produced a valid direct oneof form discriminator."
            ),
            "Improve structural oneof boundaries without using field values as form evidence.",
        ))
    if mixed.get("status") == "ok" and float(mixed.get("form_ambiguity_rate") or 0.0) > 0:
        improvements.append(_improvement(
            "P1", "form routing ambiguity",
            (
                f"{float(mixed['form_ambiguity_rate']):.1%} of mixed pages selected forms "
                "whose training evidence tied across multiple route labels."
            ),
            "Refine structural form boundaries while preserving the unified codec and discriminator.",
        ))
    if mixed.get("status") in _MIXED_SELECTION_FAILURE_STATUSES:
        improvements.append(_improvement(
            "P0", "mixed-template evaluation",
            f"Mixed-template selection did not complete: {mixed.get('status')}.",
            "Keep the capability probe isolated, then diagnose its reported stage and error before expansion.",
        ))
    structure_only = mixed.get("structure_only") if isinstance(mixed, dict) else None
    if isinstance(structure_only, dict):
        if structure_only.get("status") in _MIXED_SELECTION_FAILURE_STATUSES:
            improvements.append(_improvement(
                "P0", "structure-only template selection",
                f"Structure-only selection did not complete: {structure_only.get('status')}.",
                "Diagnose the isolated structure-only track before relying on URL-independent routing.",
            ))
        elif structure_only.get("status") == "ok":
            structure_accuracy = float(structure_only.get("acceptable_form_accuracy") or 0.0)
            if structure_accuracy < 0.80:
                improvements.append(_improvement(
                    "P1", "structure-only template selection",
                    f"Structure-only acceptable form accuracy is {structure_accuracy:.1%}.",
                    "Improve structural form labels without hostname, site-ID, or field-value evidence.",
                ))
            hard_negative = structure_only.get("negative_routing", {}).get("same_vertical", {})
            hard_false_accept = hard_negative.get("false_accept_rate")
            if hard_false_accept is not None and float(hard_false_accept) > 0.10:
                improvements.append(_improvement(
                    "P1", "same-vertical routing discrimination",
                    f"Structure-only hard-negative false accept rate is {float(hard_false_accept):.1%}.",
                    "Penalize structurally generic candidates and add same-vertical anchor evidence.",
                ))
    oneof_governance = mixed.get("unified_oneof_governance") if isinstance(mixed, dict) else None
    if (
        isinstance(oneof_governance, dict)
        and oneof_governance.get("compile_passed") is True
        and oneof_governance.get("governance_passed") is False
    ):
        improvements.append(_improvement(
            "P0", "root-oneof governance mismatch",
            f"Unified oneof compiles but governance rejects it: {oneof_governance.get('governance_error')}",
            "Align prepare_codec_template root-anchor validation and per-form schema handling with Plan oneof support.",
        ))
    if dragnet.get("status") == "ok":
        evidence = dragnet["evidence"]
        if float(evidence["content_recall_mean"]) < 0.95:
            improvements.append(_improvement(
                "P1", "volatile false positives",
                f"Evidence policy retained {float(evidence['content_recall_mean']):.1%} of useful content.",
                "Add business-value hard negatives and require holdout preservation before marking volatile.",
            ))
        if float(evidence["noise_leakage_rate_mean"]) > 0.10:
            improvements.append(_improvement(
                "P1", "noise subtraction",
                (
                    f"Evidence policy leaked {float(evidence['noise_leakage_rate_mean']):.1%} "
                    "synthetic boilerplate values."
                ),
                "Add region-level diversity evidence for extract=false/assert-depth/opaque selection.",
            ))
        if float(dragnet.get("evidence_oracle_regret_mean") or 0.0) > 0.10:
            improvements.append(_improvement(
                "P1", "deterministic authoring policy",
                f"Evidence-to-oracle exact-selection regret is {float(dragnet['evidence_oracle_regret_mean']):.3f}.",
                "Score edits on dev holdouts instead of accepting profile flags independently.",
            ))
    if not improvements:
        improvements.append(_improvement(
            "P2", "benchmark coverage", "The smoke thresholds passed.",
            "Expand to all 80 SWDE sites, temporal WARC pages, JSON carriers, and controlled attr-order mutations.",
        ))
    return improvements


def _improvement(priority: str, area: str, evidence: str, recommendation: str) -> dict[str, str]:
    return {
        "priority": priority,
        "area": area,
        "evidence": evidence,
        "recommendation": recommendation,
    }


__all__ = ["run_codec_dataset_benchmark"]
