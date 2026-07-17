from __future__ import annotations

import copy
import hashlib
import importlib
import json
import math
import statistics
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from webarchiver.site_ai.codec_benchmark import _hole_signatures, _template_literal_bytes
from webarchiver.site_ai.codec_benchmark_datasets import BenchmarkPage, load_swde_groups
from webarchiver.site_ai.codec_benchmark_metrics import learn_field_mapping, score_field_mapping
from webarchiver.site_ai.codec_governance import prepare_codec_template
from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.induce import induce
from webarchiver.site_ai.template_tree.plan import compile_codec_html
from webarchiver.site_ai.template_tree.render import render
from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal, text_byte_len


Inducer = Callable[[list[dict[str, str]]], Iterable[Any]]
_IMPLEMENTATIONS = ("legacy", "production")
_PROFILE = "webarchiver-codec-induction-production-comparison-v4"


def run_codec_induction_benchmark(
    *,
    swde_root: str | Path,
    include_sites: Iterable[str],
    induction_counts: Iterable[int] = (2, 5, 10),
    seed: str = "webarchiver-codec-bench-v1",
    legacy_inducer: Inducer | None = None,
    production_inducer: Inducer | None = None,
) -> dict[str, Any]:
    """Compare legacy and production induction on identical SWDE prefixes.

    Only the inducer call is timed.  Codec compilation, assertions, field
    scoring, governance and round-trip checks deliberately remain outside the
    interval so semantic validation cannot distort the scaling comparison.
    """

    benchmark_started = time.perf_counter()
    counts = tuple(sorted(set(int(count) for count in induction_counts)))
    sites = tuple(include_sites)
    if not counts or counts[0] < 2:
        raise ValueError("induction counts must contain values >= 2")

    inducers: dict[str, Inducer | None] = {
        "legacy": legacy_inducer or _load_legacy_inducer(),
        "production": production_inducer or induce,
    }
    configuration = {
        "swde_root": str(Path(swde_root)),
        "include_sites": list(sites),
        "induction_counts": list(counts),
        "implementations": list(_IMPLEMENTATIONS),
        "timing_scope": "inducer_call_only",
        "semantic_validation_outside_timing": True,
        "execution_order": "input-fingerprint-counterbalanced",
        "memory_instrumentation": "disabled_for_wall_time_accuracy",
        "tracemalloc_enabled": False,
        "algorithm_contract_changed": True,
        "legacy_contract": "clustered_multi_codec",
        "production_contract": "unified_single_codec_with_forms",
        "comparison_gate": "independent_hard_gates",
        "codec_digest_equality_required": False,
    }
    missing = [name for name, implementation in inducers.items() if not callable(implementation)]
    if missing:
        elapsed = time.perf_counter() - benchmark_started
        return {
            "status": "failed",
            "profile": _PROFILE,
            "uses_real_llm": False,
            "llm_policy": "deterministic-induction-only",
            "seed": seed,
            "configuration": configuration,
            "errors": [{"kind": "implementation_unavailable", "implementation": name} for name in missing],
            "rows": [],
            "scaling": _scaling_summary([]),
            "summary": _summary([], requested_run_count=0, benchmark_wall_seconds=elapsed),
        }

    groups = load_swde_groups(
        swde_root,
        include_sites=sites,
        max_pages_per_site=counts[-1],
        seed=seed,
    )
    rows: list[dict[str, Any]] = []
    for group in groups:
        for count in counts:
            if len(group.pages) < count:
                rows.append({
                    "group": group.name,
                    "induction_count": count,
                    "status": "insufficient_pages",
                    "available_page_count": len(group.pages),
                })
                continue
            rows.append(
                _run_comparison(
                    group.name,
                    group.attributes,
                    group.pages[:count],
                    count=count,
                    inducers={name: implementation for name, implementation in inducers.items() if callable(implementation)},
                )
            )

    _annotate_adjacent_growth(rows)
    elapsed = time.perf_counter() - benchmark_started
    completed = [row for row in rows if row["status"] == "ok"]
    status = "failed" if not rows else "ok" if len(completed) == len(rows) else "partial"
    return {
        "status": status,
        "profile": _PROFILE,
        "uses_real_llm": False,
        "llm_policy": "deterministic-induction-only",
        "seed": seed,
        "configuration": configuration,
        "rows": rows,
        "scaling": _scaling_summary(rows),
        "summary": _summary(
            rows,
            requested_run_count=len(groups) * len(counts),
            benchmark_wall_seconds=elapsed,
        ),
    }


def _load_legacy_inducer() -> Inducer | None:
    module = importlib.import_module("webarchiver.site_ai.template_tree.induce")
    implementation = getattr(module, "induce_legacy", None)
    return implementation if callable(implementation) else None


def _run_comparison(
    group: str,
    attributes: tuple[str, ...],
    pages: tuple[BenchmarkPage, ...],
    *,
    count: int,
    inducers: Mapping[str, Inducer],
) -> dict[str, Any]:
    fingerprint = _pages_fingerprint(pages)
    execution_order = list(_IMPLEMENTATIONS)
    if int(fingerprint[-1], 16) % 2:
        execution_order.reverse()
    executed: dict[str, dict[str, Any]] = {}
    for name in execution_order:
        executed[name] = _run_implementation(
            group,
            attributes,
            pages,
            count=count,
            name=name,
            inducer=inducers[name],
        )
    implementations = {name: executed[name] for name in _IMPLEMENTATIONS}
    comparison = _compare_implementations(implementations["legacy"], implementations["production"])
    if any(run["status"] == "error" for run in implementations.values()):
        status = "error"
    elif any(run["status"] != "ok" for run in implementations.values()):
        status = "failed_hard_gate"
    else:
        status = "ok"
    return {
        "group": group,
        "induction_count": count,
        "status": status,
        "input_fingerprint_sha256": fingerprint,
        "execution_order": execution_order,
        "implementations": implementations,
        "comparison": comparison,
    }


def _run_implementation(
    group: str,
    attributes: tuple[str, ...],
    pages: tuple[BenchmarkPage, ...],
    *,
    count: int,
    name: str,
    inducer: Inducer,
) -> dict[str, Any]:
    samples = [{"html": page.html, "url": page.url} for page in pages]
    started = time.perf_counter()
    try:
        templates = list(inducer(samples))
    except Exception as exc:
        induction_seconds = time.perf_counter() - started
        return {
            "implementation": name,
            "status": "error",
            "group": group,
            "induction_count": count,
            "induction_seconds": induction_seconds,
            "seconds_per_page": induction_seconds / count,
            "error_type": type(exc).__name__,
            "error": str(exc),
        }
    induction_seconds = time.perf_counter() - started
    candidates = [
        _evaluate_candidate(index, template, attributes=attributes, pages=pages)
        for index, template in enumerate(templates)
    ]
    valid = [candidate for candidate in candidates if candidate["status"] == "ok"]
    public_candidates = [_public_candidate(candidate) for candidate in candidates]
    base: dict[str, Any] = {
        "implementation": name,
        "group": group,
        "induction_count": count,
        "induction_seconds": induction_seconds,
        "seconds_per_page": induction_seconds / count,
        "pages_per_second": count / induction_seconds if induction_seconds else None,
        "candidate_count": len(candidates),
        "valid_candidate_count": len(valid),
        "candidates": public_candidates,
    }
    if not valid:
        return {**base, "status": "error", "error_type": "NoValidCandidate"}

    routing = _route_candidates(valid, pages, attributes)
    maximal = max(valid, key=_maximal_key)
    candidates_pass = len(valid) == len(candidates) and all(
        bool(candidate["fixed_point"])
        and bool(candidate["semantic_fixed_point"])
        and bool(candidate["governance_passed"])
        for candidate in valid
    )
    unified_single_codec = len(valid) == 1 and routing["strict_page_coverage_count"] == count
    production_contract_pass = name != "production" or (
        unified_single_codec and int(maximal["sample_count"]) == count
    )
    hard_pass = (
        candidates_pass
        and int(routing["generated_page_ok_count"]) == count
        and int(routing["round_trip_passed"]) == int(routing["round_trip_checked"]) == count
        and production_contract_pass
    )
    codec_summary = _codec_summary(candidates, maximal)
    return {
        **base,
        "status": "ok" if hard_pass else "failed_hard_gate",
        "maximal_candidate": int(maximal["candidate_index"]),
        "generated_page_ok_count": int(routing["generated_page_ok_count"]),
        "generated_pages_zero_drift": int(routing["generated_page_ok_count"]) == count,
        "round_trip_checked": int(routing["round_trip_checked"]),
        "round_trip_passed": int(routing["round_trip_passed"]),
        "strict_page_coverage_count": int(routing["strict_page_coverage_count"]),
        "strict_page_coverage_rate": float(routing["strict_page_coverage_rate"]),
        "single_candidate_strict_coverage_max": int(routing["single_candidate_strict_coverage_max"]),
        "route_split": bool(routing["route_split"]),
        "page_routes": routing["page_routes"],
        "candidate_coverage_counts": routing["candidate_coverage_counts"],
        "unified_single_codec": unified_single_codec,
        "sample_count_total": sum(int(candidate["sample_count"]) for candidate in valid),
        "form_count": sum(int(candidate["form_count"]) for candidate in valid),
        "form_names": [name for candidate in valid for name in candidate["form_names"]],
        "literal_bytes_total": sum(int(candidate["literal_bytes"]) for candidate in valid),
        "hole_count_total": sum(int(candidate["hole_count"]) for candidate in valid),
        "codec_bytes_total": sum(int(candidate["codec_bytes"]) for candidate in valid),
        "routed_in_sample_fields": routing["routed_in_sample_fields"],
        "maximal": _public_candidate(maximal),
        "codec_summary": codec_summary,
    }


def _route_candidates(
    candidates: list[dict[str, Any]],
    pages: tuple[BenchmarkPage, ...],
    attributes: tuple[str, ...],
) -> dict[str, Any]:
    coverage = {
        int(candidate["candidate_index"]): {"generated_page_ok_count": 0, "strict_page_coverage_count": 0}
        for candidate in candidates
    }
    page_routes: list[dict[str, Any]] = []
    routed_records: list[dict[str, Any]] = []
    generated_page_ok_count = strict_page_coverage_count = 0

    for page_index, page in enumerate(pages):
        ok = [
            candidate
            for candidate in candidates
            if candidate["page_results"][page_index]["status"] == "ok"
        ]
        strict = [
            candidate
            for candidate in ok
            if candidate["page_results"][page_index]["round_trip"] is True
        ]
        generated_page_ok_count += int(bool(ok))
        strict_page_coverage_count += int(bool(strict))
        for candidate in ok:
            coverage[int(candidate["candidate_index"])]["generated_page_ok_count"] += 1
        for candidate in strict:
            coverage[int(candidate["candidate_index"])]["strict_page_coverage_count"] += 1

        selected = max(strict or ok, key=_maximal_key) if strict or ok else None
        routed_records.append(selected["_records"][page_index] if selected is not None else {})
        page_routes.append({
            "page_id": page.page_id,
            "candidate_index": int(selected["candidate_index"]) if selected is not None else None,
            "route_kind": "strict" if strict else "status_only" if ok else "uncovered",
            "ok_candidate_count": len(ok),
            "strict_candidate_count": len(strict),
        })

    mapping = learn_field_mapping(routed_records, pages, attributes)
    fields = score_field_mapping(routed_records, pages, mapping, attributes)
    candidate_coverage_counts = [
        {"candidate_index": index, **counts}
        for index, counts in sorted(coverage.items())
    ]
    single_candidate_strict_coverage_max = max(
        (counts["strict_page_coverage_count"] for counts in coverage.values()),
        default=0,
    )
    page_count = len(pages)
    return {
        "generated_page_ok_count": generated_page_ok_count,
        "round_trip_checked": generated_page_ok_count,
        "round_trip_passed": strict_page_coverage_count,
        "strict_page_coverage_count": strict_page_coverage_count,
        "strict_page_coverage_rate": strict_page_coverage_count / page_count if page_count else 0.0,
        "single_candidate_strict_coverage_max": single_candidate_strict_coverage_max,
        "route_split": (
            strict_page_coverage_count == page_count
            and single_candidate_strict_coverage_max < page_count
        ),
        "page_routes": page_routes,
        "candidate_coverage_counts": candidate_coverage_counts,
        "routed_in_sample_fields": fields,
    }


def _public_candidate(candidate: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in candidate.items() if key != "_records"}


def _evaluate_candidate(
    index: int,
    template: Any,
    *,
    attributes: tuple[str, ...],
    pages: tuple[BenchmarkPage, ...],
) -> dict[str, Any]:
    codec = to_codec_html(template)
    try:
        plan = compile_codec_html(codec, cache=False)
        reparsed = from_codec_html(codec)
        fixed_point = to_codec_html(reparsed) == codec
        semantic_fixed_point = fixed_point and _hole_signatures(template) == _hole_signatures(reparsed)
        prepare_codec_template(copy.deepcopy(template), apex_hostname=None)
    except Exception as exc:
        return {
            "candidate_index": index,
            "status": "error",
            "error_type": type(exc).__name__,
            "error": str(exc),
        }

    results = [assert_extract(plan, page.html) for page in pages]
    statuses = Counter(result.status for result in results)
    round_trip_checked = round_trip_passed = 0
    page_results: list[dict[str, Any]] = []
    for page, result in zip(pages, results, strict=True):
        round_trip = None
        if result.status == "ok":
            round_trip_checked += 1
            round_trip = residual_round_trip_equal(
                render(plan, result.extracted),
                page.html,
                result.residual,
                result.masks,
            )
            round_trip_passed += int(round_trip)
        page_results.append({
            "page_id": page.page_id,
            "status": result.status,
            "round_trip": round_trip,
        })
    records = [result.extracted for result in results]
    mapping = learn_field_mapping(records, pages, attributes)
    fields = score_field_mapping(records, pages, mapping, attributes)
    return {
        "candidate_index": index,
        "status": "ok",
        "codec_sha256": hashlib.sha256(codec.encode("utf-8", errors="surrogatepass")).hexdigest(),
        "sample_count": template.sample_count,
        "literal_bytes": _template_literal_bytes(template),
        "hole_count": len(list(plan.walk_holes())),
        "codec_bytes": text_byte_len(codec),
        "fixed_point": fixed_point,
        "semantic_fixed_point": semantic_fixed_point,
        "governance_passed": True,
        "status_counts": dict(sorted(statuses.items())),
        "generated_page_ok_count": statuses["ok"],
        "round_trip_checked": round_trip_checked,
        "round_trip_passed": round_trip_passed,
        "page_results": page_results,
        "form_count": sum(
            len(hole.arms or ()) for hole in plan.walk_holes() if hole.kind == "oneof"
        ),
        "form_names": [
            name
            for hole in plan.walk_holes()
            if hole.kind == "oneof"
            for name, _arm in hole.arms or ()
        ],
        "in_sample_fields": fields,
        "_records": records,
    }


def _codec_summary(candidates: list[dict[str, Any]], maximal: dict[str, Any]) -> dict[str, Any]:
    payloads = [_candidate_stability_payload(candidate) for candidate in candidates]
    encoded = [_canonical_json(payload) for payload in payloads]
    set_encoded = [
        _canonical_json({key: value for key, value in payload.items() if key != "candidate_index"})
        for payload in payloads
    ]
    maximal_fields = maximal.get("in_sample_fields") if isinstance(maximal.get("in_sample_fields"), dict) else {}
    return {
        "candidate_sequence_sha256": _digest_strings(encoded),
        "candidate_set_sha256": _digest_strings(sorted(set_encoded)),
        "candidate_codec_sha256s": [
            str(candidate["codec_sha256"])
            for candidate in candidates
            if candidate.get("status") == "ok" and candidate.get("codec_sha256")
        ],
        "maximal_codec_sha256": maximal["codec_sha256"],
        "maximal_shape": {
            "sample_count": maximal["sample_count"],
            "literal_bytes": maximal["literal_bytes"],
            "hole_count": maximal["hole_count"],
            "codec_bytes": maximal["codec_bytes"],
        },
        "maximal_field_metrics_sha256": _digest_strings([_canonical_json(maximal_fields)]),
    }


def _candidate_stability_payload(candidate: Mapping[str, Any]) -> dict[str, Any]:
    if candidate.get("status") != "ok":
        return {
            "candidate_index": candidate.get("candidate_index"),
            "status": candidate.get("status"),
            "error_type": candidate.get("error_type"),
            "error": candidate.get("error"),
        }
    keys = (
        "candidate_index",
        "status",
        "codec_sha256",
        "sample_count",
        "literal_bytes",
        "hole_count",
        "codec_bytes",
        "fixed_point",
        "semantic_fixed_point",
        "governance_passed",
        "status_counts",
        "generated_page_ok_count",
        "round_trip_checked",
        "round_trip_passed",
        "page_results",
        "form_count",
        "form_names",
        "in_sample_fields",
    )
    return {key: candidate.get(key) for key in keys}


def _compare_implementations(legacy: Mapping[str, Any], production: Mapping[str, Any]) -> dict[str, Any]:
    legacy_seconds = _positive_float(legacy.get("induction_seconds"))
    production_seconds = _positive_float(production.get("induction_seconds"))
    speedup = legacy_seconds / production_seconds if legacy_seconds and production_seconds else None
    hard_gates_passed = legacy.get("status") == "ok" and production.get("status") == "ok"
    legacy_quality = _quality_metrics(legacy)
    production_quality = _quality_metrics(production)
    legacy_digests = _candidate_codec_digests(legacy)
    production_digests = _candidate_codec_digests(production)
    delta = {
        key: _difference(production_quality.get(key), legacy_quality.get(key))
        for key in _QUALITY_DELTA_KEYS
    }
    return {
        "algorithm_contract_changed": True,
        "codec_digest_equality_required": False,
        "independent_hard_gates_passed": hard_gates_passed,
        "candidate_codec_digests_equal": (
            legacy_digests == production_digests
            if legacy_digests is not None and production_digests is not None
            else None
        ),
        "legacy_candidate_codec_sha256s": legacy_digests,
        "production_candidate_codec_sha256s": production_digests,
        "production_speedup_x": speedup,
        "production_seconds_saved": (
            legacy_seconds - production_seconds if legacy_seconds is not None and production_seconds is not None else None
        ),
        "quality": {
            "legacy": legacy_quality,
            "production": production_quality,
            "delta_production_minus_legacy": delta,
        },
    }


_QUALITY_DELTA_KEYS = (
    "candidate_count",
    "valid_candidate_count",
    "sample_count_total",
    "form_count",
    "strict_page_coverage_count",
    "strict_page_coverage_rate",
    "single_candidate_strict_coverage_max",
    "literal_bytes_total",
    "hole_count_total",
    "codec_bytes_total",
    "field_micro_precision",
    "field_micro_recall",
    "field_micro_f1",
    "field_macro_f1",
    "field_record_exact_rate",
    "field_mapped_attribute_rate",
    "field_mapped_field_count",
    "field_gold_unmapped_value_rate",
    "field_duplicate_of_mapped_value_rate",
    "field_novel_unmapped_value_rate",
    "field_cross_field_duplicate_value_rate",
    "field_cross_field_duplicate_page_rate",
    "field_overcapture_candidate_count",
    "field_extra_value_rate",
    "field_tp",
    "field_fp",
    "field_fn",
)


def _quality_metrics(run: Mapping[str, Any]) -> dict[str, Any]:
    fields = _field_metrics(run)
    return {
        "candidate_count": run.get("candidate_count"),
        "valid_candidate_count": run.get("valid_candidate_count"),
        "sample_count_total": run.get("sample_count_total"),
        "form_count": run.get("form_count"),
        "strict_page_coverage_count": run.get("strict_page_coverage_count"),
        "strict_page_coverage_rate": run.get("strict_page_coverage_rate"),
        "single_candidate_strict_coverage_max": run.get("single_candidate_strict_coverage_max"),
        "unified_single_codec": run.get("unified_single_codec"),
        "route_split": run.get("route_split"),
        "literal_bytes_total": run.get("literal_bytes_total"),
        "hole_count_total": run.get("hole_count_total"),
        "codec_bytes_total": run.get("codec_bytes_total"),
        "field_micro_precision": fields.get("micro_precision"),
        "field_micro_recall": fields.get("micro_recall"),
        "field_micro_f1": fields.get("micro_f1"),
        "field_macro_f1": fields.get("macro_f1"),
        "field_record_exact_rate": fields.get("record_exact_rate"),
        "field_mapped_attribute_rate": fields.get("mapped_attribute_rate"),
        "field_mapped_field_count": fields.get("mapped_field_count"),
        "field_gold_unmapped_value_rate": fields.get("gold_unmapped_value_rate"),
        "field_duplicate_of_mapped_value_rate": fields.get("duplicate_of_mapped_value_rate"),
        "field_novel_unmapped_value_rate": fields.get("novel_unmapped_value_rate"),
        "field_cross_field_duplicate_value_rate": fields.get("cross_field_duplicate_value_rate"),
        "field_cross_field_duplicate_page_rate": fields.get("cross_field_duplicate_page_rate"),
        "field_overcapture_candidate_count": fields.get("overcapture_candidate_count"),
        "field_extra_value_rate": fields.get("extra_value_rate"),
        "field_tp": fields.get("tp"),
        "field_fp": fields.get("fp"),
        "field_fn": fields.get("fn"),
    }


def _candidate_codec_digests(run: Mapping[str, Any]) -> list[str] | None:
    summary = run.get("codec_summary")
    digests = summary.get("candidate_codec_sha256s") if isinstance(summary, dict) else None
    return list(digests) if isinstance(digests, list) else None


def _annotate_adjacent_growth(rows: list[dict[str, Any]]) -> None:
    by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if isinstance(row.get("implementations"), dict):
            by_group[str(row["group"])].append(row)
    for group_rows in by_group.values():
        previous: dict[str, tuple[int, float, float]] = {}
        for row in sorted(group_rows, key=lambda item: int(item["induction_count"])):
            count = int(row["induction_count"])
            implementations = row["implementations"]
            for name in _IMPLEMENTATIONS:
                run = implementations.get(name)
                if not isinstance(run, dict) or run.get("status") != "ok":
                    continue
                seconds = float(run["induction_seconds"])
                seconds_per_page = float(run["seconds_per_page"])
                prior = previous.get(name)
                run["scaling"] = {
                    "previous_induction_count": prior[0] if prior else None,
                    "adjacent_k_ratio": count / prior[0] if prior else None,
                    "adjacent_k_growth_x": seconds / prior[1] if prior and prior[1] else None,
                    "adjacent_seconds_per_page_growth_x": (
                        seconds_per_page / prior[2] if prior and prior[2] else None
                    ),
                }
                previous[name] = (count, seconds, seconds_per_page)


def _scaling_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    implementations = {
        name: _implementation_scaling(rows, name)
        for name in _IMPLEMENTATIONS
    }
    paired = [row for row in rows if _paired_success(row)]
    eligible = paired
    by_k: list[dict[str, Any]] = []
    for count in sorted({int(row["induction_count"]) for row in eligible}):
        selected = [row for row in eligible if int(row["induction_count"]) == count]
        legacy_total = sum(float(row["implementations"]["legacy"]["induction_seconds"]) for row in selected)
        production_total = sum(float(row["implementations"]["production"]["induction_seconds"]) for row in selected)
        by_k.append({
            "induction_count": count,
            "site_count": len(selected),
            "legacy_seconds_total": legacy_total,
            "production_seconds_total": production_total,
            "production_speedup_x": legacy_total / production_total if production_total else None,
        })
    legacy_total = sum(float(row["implementations"]["legacy"]["induction_seconds"]) for row in eligible)
    production_total = sum(float(row["implementations"]["production"]["induction_seconds"]) for row in eligible)
    return {
        "implementations": implementations,
        "comparison": {
            "paired_run_count": len(paired),
            "hard_gate_eligible_run_count": len(eligible),
            "legacy_seconds_total": legacy_total,
            "production_seconds_total": production_total,
            "production_speedup_total_x": legacy_total / production_total if production_total else None,
            "by_k": by_k,
        },
    }


def _implementation_scaling(rows: list[dict[str, Any]], name: str) -> dict[str, Any]:
    successful = []
    for row in rows:
        implementations = row.get("implementations")
        run = implementations.get(name) if isinstance(implementations, dict) else None
        if isinstance(run, dict) and run.get("status") == "ok":
            successful.append((row, run))

    by_k: list[dict[str, Any]] = []
    previous: tuple[int, float, float] | None = None
    for count in sorted({int(row["induction_count"]) for row, _run in successful}):
        selected = [(row, run) for row, run in successful if int(row["induction_count"]) == count]
        seconds = sum(float(run["induction_seconds"]) for _row, run in selected)
        pages = sum(int(row["induction_count"]) for row, _run in selected)
        seconds_per_page = seconds / pages if pages else None
        entry = {
            "induction_count": count,
            "site_count": len(selected),
            "input_pages": pages,
            "elapsed_seconds_total": seconds,
            "seconds_per_page": seconds_per_page,
            "pages_per_second": pages / seconds if seconds else None,
            "previous_induction_count": previous[0] if previous else None,
            "adjacent_k_ratio": count / previous[0] if previous else None,
            "adjacent_k_growth_x": seconds / previous[1] if previous and previous[1] else None,
            "adjacent_seconds_per_page_growth_x": (
                seconds_per_page / previous[2] if previous and previous[2] and seconds_per_page is not None else None
            ),
        }
        by_k.append(entry)
        if seconds_per_page is not None:
            previous = (count, seconds, seconds_per_page)

    by_group: list[dict[str, Any]] = []
    for group in sorted({str(row["group"]) for row, _run in successful}):
        selected = sorted(
            [(row, run) for row, run in successful if str(row["group"]) == group],
            key=lambda item: int(item[0]["induction_count"]),
        )
        points = [(int(row["induction_count"]), float(run["induction_seconds"])) for row, run in selected]
        total_seconds = sum(seconds for _count, seconds in points)
        total_pages = sum(count for count, _seconds in points)
        by_group.append({
            "group": group,
            "run_count": len(selected),
            "induction_counts": [count for count, _seconds in points],
            "elapsed_seconds_total": total_seconds,
            "seconds_per_page": total_seconds / total_pages if total_pages else None,
            "power_law_slope": _power_law_slope(points),
            "adjacent_k_growth": [
                {
                    "induction_count": int(row["induction_count"]),
                    **dict(run.get("scaling") or {}),
                }
                for row, run in selected
                if isinstance(run.get("scaling"), dict) and run["scaling"].get("previous_induction_count") is not None
            ],
        })

    total_seconds = sum(float(run["induction_seconds"]) for _row, run in successful)
    total_pages = sum(int(row["induction_count"]) for row, _run in successful)
    group_slopes = [float(row["power_law_slope"]) for row in by_group if row["power_law_slope"] is not None]
    return {
        "completed_run_count": len(successful),
        "elapsed_seconds_total": total_seconds,
        "input_pages_total": total_pages,
        "seconds_per_page": total_seconds / total_pages if total_pages else None,
        "pages_per_second": total_pages / total_seconds if total_seconds else None,
        "power_law_slope_by_k_total": _power_law_slope(
            [(int(row["induction_count"]), float(row["elapsed_seconds_total"])) for row in by_k]
        ),
        "power_law_slope_site_mean": statistics.fmean(group_slopes) if group_slopes else None,
        "by_k": by_k,
        "by_group": by_group,
    }


def _summary(
    rows: list[dict[str, Any]],
    *,
    requested_run_count: int,
    benchmark_wall_seconds: float,
) -> dict[str, Any]:
    paired = [row for row in rows if _paired_success(row)]
    implementations = {name: _implementation_summary(rows, name) for name in _IMPLEMENTATIONS}
    legacy_total = sum(float(row["implementations"]["legacy"]["induction_seconds"]) for row in paired)
    production_total = sum(float(row["implementations"]["production"]["induction_seconds"]) for row in paired)
    return {
        "run_count": len(rows),
        "requested_run_count": requested_run_count,
        "comparison_ok_count": sum(row.get("status") == "ok" for row in rows),
        "hard_gate_paired_run_count": len(paired),
        "hard_gate_pair_rate": len(paired) / requested_run_count if requested_run_count else None,
        "benchmark_wall_seconds_total": benchmark_wall_seconds,
        "implementations": implementations,
        "production_speedup_total_x": legacy_total / production_total if production_total else None,
        "production_unified_run_rate": implementations["production"]["unified_single_codec_run_rate"],
    }


def _implementation_summary(rows: list[dict[str, Any]], name: str) -> dict[str, Any]:
    runs: list[dict[str, Any]] = []
    for row in rows:
        implementations = row.get("implementations")
        run = implementations.get(name) if isinstance(implementations, dict) else None
        if isinstance(run, dict) and run.get("status") == "ok":
            runs.append(run)
    input_pages = sum(int(run["induction_count"]) for run in runs)
    generated_ok = sum(int(run["generated_page_ok_count"]) for run in runs)
    round_trip_checked = sum(int(run["round_trip_checked"]) for run in runs)
    round_trip_passed = sum(int(run["round_trip_passed"]) for run in runs)
    seconds = sum(float(run["induction_seconds"]) for run in runs)
    micro_f1 = [float(_field_metrics(run).get("micro_f1") or 0.0) for run in runs]
    strict_coverage = sum(int(run["strict_page_coverage_count"]) for run in runs)
    candidate_counts = [int(run["candidate_count"]) for run in runs]
    form_counts = [int(run["form_count"]) for run in runs]
    return {
        "completed_run_count": len(runs),
        "elapsed_seconds_total": seconds,
        "input_pages_total": input_pages,
        "seconds_per_page": seconds / input_pages if input_pages else None,
        "generated_page_zero_drift_run_rate": (
            sum(bool(run["generated_pages_zero_drift"]) for run in runs) / len(runs) if runs else None
        ),
        "generated_page_ok_rate": generated_ok / input_pages if input_pages else None,
        "round_trip_rate": round_trip_passed / round_trip_checked if round_trip_checked else None,
        "strict_page_coverage_rate": strict_coverage / input_pages if input_pages else None,
        "candidate_count_mean": statistics.fmean(candidate_counts) if candidate_counts else None,
        "form_count_mean": statistics.fmean(form_counts) if form_counts else None,
        "route_split_run_rate": sum(bool(run["route_split"]) for run in runs) / len(runs) if runs else None,
        "unified_single_codec_run_rate": (
            sum(bool(run["unified_single_codec"]) for run in runs) / len(runs) if runs else None
        ),
        "literal_bytes_total": sum(int(run["literal_bytes_total"]) for run in runs),
        "hole_count_total": sum(int(run["hole_count_total"]) for run in runs),
        "codec_bytes_total": sum(int(run["codec_bytes_total"]) for run in runs),
        "in_sample_field_micro_f1_mean": statistics.fmean(micro_f1) if micro_f1 else None,
    }


def _paired_success(row: Mapping[str, Any]) -> bool:
    implementations = row.get("implementations")
    if not isinstance(implementations, dict):
        return False
    return all(
        isinstance(implementations.get(name), dict) and implementations[name].get("status") == "ok"
        for name in _IMPLEMENTATIONS
    )


def _power_law_slope(points: Iterable[tuple[int, float]]) -> float | None:
    logged = [(math.log(float(count)), math.log(float(seconds))) for count, seconds in points if count > 0 and seconds > 0]
    if len(logged) < 2:
        return None
    mean_x = statistics.fmean(x for x, _y in logged)
    mean_y = statistics.fmean(y for _x, y in logged)
    denominator = sum((x - mean_x) ** 2 for x, _y in logged)
    if denominator == 0:
        return None
    return sum((x - mean_x) * (y - mean_y) for x, y in logged) / denominator


def _field_metrics(run: Mapping[str, Any]) -> Mapping[str, Any]:
    fields = run.get("routed_in_sample_fields")
    return fields if isinstance(fields, dict) else {}


def _difference(right: object, left: object) -> float | None:
    if isinstance(right, (int, float)) and isinstance(left, (int, float)):
        return float(right) - float(left)
    return None


def _positive_float(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and value > 0 else None


def _maximal_key(candidate: Mapping[str, object]) -> tuple[int, ...]:
    return (
        int(candidate["sample_count"]),
        int(candidate["literal_bytes"]),
        -int(candidate["hole_count"]),
        -int(candidate["codec_bytes"]),
        -int(candidate["candidate_index"]),
    )


def _pages_fingerprint(pages: tuple[BenchmarkPage, ...]) -> str:
    digest = hashlib.sha256()
    for page in pages:
        digest.update(page.page_id.encode("utf-8"))
        digest.update(b"\0")
        digest.update(page.html.encode("utf-8", errors="surrogatepass"))
        digest.update(b"\0")
    return digest.hexdigest()


def _canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def _digest_strings(values: Iterable[str]) -> str:
    digest = hashlib.sha256()
    for value in values:
        digest.update(value.encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


__all__ = ["run_codec_induction_benchmark"]
