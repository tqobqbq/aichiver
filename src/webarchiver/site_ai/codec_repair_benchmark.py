from __future__ import annotations

import hashlib
import json
import statistics
import time
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from webarchiver.site_ai.codec_benchmark_datasets import (
    BenchmarkGroup,
    BenchmarkPage,
    load_swde_groups,
)
from webarchiver.site_ai.codec_benchmark_metrics import percentile
from webarchiver.site_ai.drift_hints import drift_hint
from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.extract import AssertResult, assert_extract
from webarchiver.site_ai.template_tree.induce import induce
from webarchiver.site_ai.template_tree.model import Template
from webarchiver.site_ai.template_tree.plan import Plan, compile_codec_html
from webarchiver.site_ai.template_tree.render import render
from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal, text_byte_len


Inducer = Callable[[Iterable[dict[str, str]]], Iterable[Template]]
_PROFILE = "webarchiver-codec-repair-v2"


@dataclass(frozen=True, slots=True)
class _CodecArtifact:
    codec_html: str
    plan: Plan
    codec_sha256: str
    sample_count: int
    literal_bytes: int
    hole_count: int
    codec_bytes: int
    codec_fixed_point: bool
    codec_semantic_fixed_point: bool


@dataclass(frozen=True, slots=True)
class _State:
    codec: _CodecArtifact
    routing_field: str | None
    form_names: tuple[str, ...]

    @property
    def form_split(self) -> bool:
        return len(self.form_names) >= 2


def run_codec_repair_benchmark(
    *,
    swde_root: str | Path,
    include_sites: Iterable[str],
    initial_induction_count: int = 2,
    dev_count: int = 3,
    final_count: int = 2,
    page_limit: int | None = None,
    seed: str = "webarchiver-codec-bench-v1",
) -> dict[str, Any]:
    """Run deterministic drift-triggered re-induction over real SWDE pages.

    Final pages are the tail of the seed-stable loaded page sequence, so they do
    not move when the initial induction prefix changes. They never enter repair
    history. No model, network call, or probabilistic selector is used.
    """
    _validate_counts(initial_induction_count, dev_count, final_count, page_limit)
    started = time.perf_counter()
    sites = tuple(str(site) for site in include_sites)
    configuration = {
        "swde_root": str(Path(swde_root)),
        "include_sites": list(sites),
        "initial_induction_count": initial_induction_count,
        "dev_count": dev_count,
        "final_count": final_count,
        "page_limit": page_limit,
        "split_policy": "initial_and_dev_from_head_final_from_fixed_tail",
        "final_test_moves_with_initial_k": False,
        "codec_cardinality": "exactly_one_unified_codec",
        "repair_policy": "on_codec_or_form_drift_reinduce_all_history",
        "form_split_definition": "one_unified_codec_with_a_direct_root_scope_oneof",
        "form_uncovered_trigger": "direct_oneof_has_no_valid_form_discriminator",
        "form_preservation_gate": "all_existing_form_names",
        "historical_regression_gate": "zero",
        "codec_churn_metric": "serialized_edge_churn_common_prefix_suffix",
    }
    try:
        groups = load_swde_groups(
            swde_root,
            include_sites=list(sites),
            max_pages_per_site=page_limit,
            seed=seed,
        )
    except Exception as exc:
        return _failed_report(configuration, seed, started, exc)

    rows: list[dict[str, Any]] = []
    for group in groups:
        try:
            rows.append(run_codec_repair_group(
                group,
                initial_induction_count=initial_induction_count,
                dev_count=dev_count,
                final_count=final_count,
            ))
        except Exception as exc:
            rows.append({
                "group": group.name,
                "status": "error",
                "error_type": type(exc).__name__,
                "error": str(exc),
            })

    summary = _summarize(rows)
    if not rows:
        status = "failed"
    elif any(row["status"] == "error" for row in rows):
        status = "partial"
    elif any(row["status"] != "ok" for row in rows):
        status = "partial"
    else:
        status = "ok"
    return {
        "status": status,
        "profile": _PROFILE,
        "uses_real_llm": False,
        "llm_policy": "deterministic-induction-and-assertion-only",
        "seed": seed,
        "configuration": configuration,
        "groups": rows,
        "summary": {
            **summary,
            "benchmark_wall_seconds": time.perf_counter() - started,
        },
    }


def run_codec_repair_group(
    group: BenchmarkGroup,
    *,
    initial_induction_count: int,
    dev_count: int,
    final_count: int,
    inducer: Inducer = induce,
) -> dict[str, Any]:
    """Run one ordered repair stream; exposed for deterministic fixture tests."""
    _validate_counts(initial_induction_count, dev_count, final_count, None)
    induction, dev, final = _fixed_tail_split(
        group,
        initial_induction_count=initial_induction_count,
        dev_count=dev_count,
        final_count=final_count,
    )
    history = list(induction)
    initial_started = time.perf_counter()
    state = _induce_state(history, inducer)
    initial_seconds = time.perf_counter() - initial_started
    initial_coverage = _coverage(state, history)
    if initial_coverage["uncovered_count"]:
        raise RuntimeError(
            "initial unified codec leaves "
            f"{initial_coverage['uncovered_count']} induction pages uncovered"
        )
    initial_state = state

    events: list[dict[str, Any]] = []
    for sequence, page in enumerate(dev, start=1):
        before = _evaluate_page(state, page, include_evidence=True)
        trigger = not bool(before["passes"])
        previous_history = tuple(history)
        history.append(page)
        event: dict[str, Any] = {
            "sequence": sequence,
            "page_id": page.page_id,
            "history_count_before": len(previous_history),
            "history_count_after": len(history),
            "status_before": before["status"],
            "round_trip_before": before["round_trip"],
            "passes_before": before["passes"],
            "selected_form_before": before["selected_form"],
            "form_uncovered_before": before["form_uncovered"],
            **_event_drift(before, "before"),
            "triggered": trigger,
            "trigger_reason": _trigger_reason(state, before) if trigger else None,
            "repair_attempted": trigger,
            "routing_field_before": state.routing_field,
            "form_names_before": list(state.form_names),
            "form_split_before": state.form_split,
        }
        if not trigger:
            event.update({
                "repair_success": None,
                "repair_wall_seconds": 0.0,
                "historical_regression_count": 0,
                "historical_regression_page_ids": [],
                "old_forms_preserved": None,
                "trigger_page_covered": True,
                "trigger_status_proposed": None,
                "trigger_round_trip_proposed": None,
                "selected_form_proposed": None,
                "form_uncovered_proposed": None,
                **_empty_event_drift("proposed"),
                "trigger_status_after": before["status"],
                "trigger_round_trip_after": before["round_trip"],
                "selected_form_after": before["selected_form"],
                "form_uncovered_after": before["form_uncovered"],
                **_event_drift(before, "after"),
                "routing_field_proposed": None,
                "routing_field_after": state.routing_field,
                "form_names_proposed": None,
                "form_names_after": list(state.form_names),
                "form_split_proposed": None,
                "form_split_after": state.form_split,
                "codec_churn": None,
            })
            events.append(event)
            continue

        repair_started = time.perf_counter()
        try:
            proposed = _induce_state(history, inducer)
            repair_seconds = time.perf_counter() - repair_started
            regressions = [
                old.page_id
                for old in previous_history
                if _page_is_covered(state, old) and not _page_is_covered(proposed, old)
            ]
            proposed_trigger = _evaluate_page(proposed, page, include_evidence=True)
            trigger_covered = bool(proposed_trigger["passes"])
            proposed_coverage = _coverage(proposed, history)
            old_forms_preserved = set(state.form_names) <= set(proposed.form_names)
            success = (
                not regressions
                and trigger_covered
                and not proposed_coverage["uncovered_count"]
                and old_forms_preserved
            )
            churn = _codec_churn(state, proposed)
            applied_state = proposed if success else state
            applied_trigger = _evaluate_page(applied_state, page, include_evidence=True)
            event.update({
                "repair_success": success,
                "repair_wall_seconds": repair_seconds,
                "historical_regression_count": len(regressions),
                "historical_regression_page_ids": regressions,
                "old_forms_preserved": old_forms_preserved,
                "trigger_page_covered": trigger_covered,
                "trigger_status_proposed": proposed_trigger["status"],
                "trigger_round_trip_proposed": proposed_trigger["round_trip"],
                "selected_form_proposed": proposed_trigger["selected_form"],
                "form_uncovered_proposed": proposed_trigger["form_uncovered"],
                **_event_drift(proposed_trigger, "proposed"),
                "trigger_status_after": applied_trigger["status"],
                "trigger_round_trip_after": applied_trigger["round_trip"],
                "selected_form_after": applied_trigger["selected_form"],
                "form_uncovered_after": applied_trigger["form_uncovered"],
                **_event_drift(applied_trigger, "after"),
                "proposed_history_uncovered_count": proposed_coverage["uncovered_count"],
                "proposed_history_uncovered_page_ids": proposed_coverage["uncovered_page_ids"],
                "proposed_history_form_uncovered_page_ids": (
                    proposed_coverage["form_uncovered_page_ids"]
                ),
                "routing_field_proposed": proposed.routing_field,
                "routing_field_after": applied_state.routing_field,
                "form_names_proposed": list(proposed.form_names),
                "form_names_after": list(applied_state.form_names),
                "form_split_proposed": proposed.form_split,
                "form_split_after": applied_state.form_split,
                "codec_churn": churn,
                "proposed_state": _state_summary(proposed, history),
            })
            if success:
                state = proposed
        except Exception as exc:
            repair_seconds = time.perf_counter() - repair_started
            event.update({
                "repair_success": False,
                "repair_wall_seconds": repair_seconds,
                "historical_regression_count": 0,
                "historical_regression_page_ids": [],
                "old_forms_preserved": None,
                "trigger_page_covered": False,
                "trigger_status_proposed": None,
                "trigger_round_trip_proposed": None,
                "selected_form_proposed": None,
                "form_uncovered_proposed": None,
                **_empty_event_drift("proposed"),
                "trigger_status_after": before["status"],
                "trigger_round_trip_after": before["round_trip"],
                "selected_form_after": before["selected_form"],
                "form_uncovered_after": before["form_uncovered"],
                **_event_drift(before, "after"),
                "routing_field_proposed": None,
                "routing_field_after": state.routing_field,
                "form_names_proposed": None,
                "form_names_after": list(state.form_names),
                "form_split_proposed": None,
                "form_split_after": state.form_split,
                "codec_churn": None,
                "repair_error_type": type(exc).__name__,
                "repair_error": str(exc),
            })
        events.append(event)

    final_before_results = [
        _evaluate_page(initial_state, page, include_evidence=True)
        for page in final
    ]
    final_results = [
        _evaluate_page(state, page, include_evidence=True)
        for page in final
    ]
    final_before = _evaluation_summary(initial_state, final, final_before_results)
    final_after = _evaluation_summary(state, final, final_results)
    final_comparison = _compare_evaluations(final, final_before_results, final_results)
    final_state_coverage = _coverage(state, history)
    final_statuses = Counter(final_after["status_counts"])
    attempts = sum(int(event["repair_attempted"]) for event in events)
    successes = sum(int(event["repair_success"] is True) for event in events)
    regressions = sum(int(event["historical_regression_count"]) for event in events)
    repair_seconds = [
        float(event["repair_wall_seconds"])
        for event in events
        if event["repair_attempted"]
    ]
    trigger_hints = [
        str(event["drift_hint_before"])
        for event in events
        if event["triggered"] and event["drift_hint_before"]
    ]
    final_hints = [
        str(result["drift_hint"])
        for result in final_results
        if result["drift_hint"]
    ]
    trigger_reasons = Counter(
        str(event["trigger_reason"])
        for event in events
        if event["triggered"] and event["trigger_reason"] is not None
    )
    form_split_observed = bool(
        initial_coverage["form_split_observed"]
        or final_state_coverage["form_split_observed"]
        or any(
            bool(event.get("proposed_state", {}).get("form_split_observed"))
            for event in events
        )
    )
    status = "ok" if attempts == successes and regressions == 0 else "repair_incomplete"
    return {
        "group": group.name,
        "status": status,
        "attributes": list(group.attributes),
        "input_fingerprint_sha256": _pages_fingerprint(group.pages),
        "split_manifest": _split_manifest(induction, dev, final),
        "initial": {
            "induction_wall_seconds": initial_seconds,
            **_state_summary_from_coverage(initial_coverage),
        },
        "events": events,
        "final_state": _state_summary_from_coverage(final_state_coverage),
        "final_test": {
            "untouched": True,
            "page_count": len(final),
            "before": final_before,
            "after": final_after,
            "comparison": final_comparison,
        },
        "metrics": {
            "dev_page_count": len(dev),
            "trigger_count": attempts,
            "trigger_rate": attempts / len(dev) if dev else 0.0,
            "repair_attempt_count": attempts,
            "repair_success_count": successes,
            "repair_success_rate": successes / attempts if attempts else None,
            "historical_regression_count": regressions,
            "zero_regression_repair_count": sum(
                int(
                    event["repair_success"] is True
                    and event["historical_regression_count"] == 0
                )
                for event in events
            ),
            "old_form_preservation_failure_count": sum(
                int(event.get("old_forms_preserved") is False)
                for event in events
            ),
            "trigger_reason_counts": dict(sorted(trigger_reasons.items())),
            "form_uncovered_trigger_count": trigger_reasons["form_uncovered"],
            "form_split_observed": form_split_observed,
            "repair_wall_seconds_total": sum(repair_seconds),
            "repair_wall_seconds_mean": statistics.fmean(repair_seconds) if repair_seconds else 0.0,
            "repair_wall_seconds_max": max(repair_seconds, default=0.0),
            **_hint_metrics("trigger_drift_hint", trigger_hints),
            **_hint_metrics("final_drift_hint", final_hints),
            "final_pass_count": final_after["pass_count"],
            "final_pass_rate": final_after["pass_rate"],
            "final_ok_count": final_statuses["ok"],
            "final_page_count": len(final),
            "final_ok_rate": final_statuses["ok"] / len(final) if final else 0.0,
            "final_round_trip_passed": final_after["round_trip_passed"],
            "final_round_trip_checked": final_after["round_trip_checked"],
            "final_round_trip_rate": final_after["round_trip_rate"],
            "final_form_count": final_after["form_count"],
            "final_form_names": final_after["form_names"],
            "final_form_split": final_after["form_split"],
            "final_form_split_observed": final_after["form_split_observed"],
            "final_page_form_eligible_count": final_after["page_form_eligible_count"],
            "final_page_form_coverage_count": final_after["page_form_coverage_count"],
            "final_page_form_coverage_rate": final_after["page_form_coverage_rate"],
            "final_form_coverage_count": final_after["form_coverage_count"],
            "final_form_coverage_rate": final_after["form_coverage_rate"],
            "final_form_selection_counts": final_after["form_selection_counts"],
            "final_form_uncovered_count": final_after["form_uncovered_count"],
            "final_improved_count": final_comparison["improved_count"],
            "final_regressed_count": final_comparison["regressed_count"],
            "final_net_improvement": final_comparison["net_improvement"],
        },
    }


def _validate_counts(initial: int, dev: int, final: int, page_limit: int | None) -> None:
    if initial < 2:
        raise ValueError("initial_induction_count must be >= 2")
    if dev < 0:
        raise ValueError("dev_count must be >= 0")
    if final < 1:
        raise ValueError("final_count must be >= 1")
    if page_limit is not None and page_limit < initial + dev + final:
        raise ValueError("page_limit must leave disjoint initial, dev, and final pages")


def _fixed_tail_split(
    group: BenchmarkGroup,
    *,
    initial_induction_count: int,
    dev_count: int,
    final_count: int,
) -> tuple[tuple[BenchmarkPage, ...], tuple[BenchmarkPage, ...], tuple[BenchmarkPage, ...]]:
    required = initial_induction_count + dev_count + final_count
    if len(group.pages) < required:
        raise ValueError(f"group {group.name} has {len(group.pages)} pages, requires {required}")
    induction = group.pages[:initial_induction_count]
    dev = group.pages[initial_induction_count:initial_induction_count + dev_count]
    final = group.pages[-final_count:]
    used_ids = [page.page_id for page in (*induction, *dev, *final)]
    if len(used_ids) != len(set(used_ids)):
        raise ValueError("fixed-tail split is not page-id disjoint")
    partitions = (("induction", induction), ("dev", dev), ("final", final))
    content_overlap = _cross_split_overlap(partitions, _content_sha256)
    if content_overlap:
        raise ValueError(f"fixed-tail split overlap by HTML content SHA-256: {content_overlap}")
    url_content_overlap = _cross_split_overlap(partitions, _url_content_sha256)
    if url_content_overlap:
        raise ValueError(f"fixed-tail split overlap by URL+content SHA-256: {url_content_overlap}")
    return induction, dev, final


def _cross_split_overlap(
    partitions: Sequence[tuple[str, Sequence[BenchmarkPage]]],
    identity: Callable[[BenchmarkPage], str],
) -> dict[str, list[str]]:
    owners: dict[str, set[str]] = {}
    for split_name, pages in partitions:
        for page in pages:
            owners.setdefault(identity(page), set()).add(split_name)
    return {
        digest: sorted(split_names)
        for digest, split_names in sorted(owners.items())
        if len(split_names) > 1
    }


def _induce_state(pages: Sequence[BenchmarkPage], inducer: Inducer) -> _State:
    samples = ({"html": page.html, "url": page.url} for page in pages)
    templates = tuple(inducer(samples))
    if len(templates) != 1:
        raise RuntimeError(
            "unified induction must return exactly one codec template; "
            f"received {len(templates)}"
        )
    codec = _codec_artifact(templates[0])
    if not codec.codec_fixed_point:
        raise RuntimeError("unified codec fixed-point failed")
    if not codec.codec_semantic_fixed_point:
        raise RuntimeError("unified codec semantic fixed-point failed")
    direct_oneofs = [hole for hole in codec.plan.template.holes() if hole.kind == "oneof"]
    if len(direct_oneofs) > 1:
        raise RuntimeError(
            "unified codec must expose at most one direct root-scope oneof; "
            f"received {len(direct_oneofs)}"
        )
    routing_hole = direct_oneofs[0] if direct_oneofs else None
    return _State(
        codec=codec,
        routing_field=routing_hole.field if routing_hole is not None else None,
        form_names=tuple(name for name, _arm in routing_hole.arms or ())
        if routing_hole is not None
        else (),
    )


def _codec_artifact(template: Template) -> _CodecArtifact:
    codec = to_codec_html(template)
    plan = compile_codec_html(codec, cache=False)
    reparsed = from_codec_html(codec)
    fixed_point = to_codec_html(reparsed) == codec
    return _CodecArtifact(
        codec_html=codec,
        plan=plan,
        codec_sha256=_sha256(codec),
        sample_count=plan.template.sample_count,
        literal_bytes=_literal_bytes(plan.template),
        hole_count=len(list(plan.walk_holes())),
        codec_bytes=text_byte_len(codec),
        codec_fixed_point=fixed_point,
        codec_semantic_fixed_point=(
            fixed_point and _hole_signatures(template) == _hole_signatures(reparsed)
        ),
    )


def _evaluate_page(
    state: _State,
    page: BenchmarkPage,
    *,
    include_evidence: bool = False,
) -> dict[str, Any]:
    result = assert_extract(state.codec.plan, page.html)
    round_trip = _result_round_trip(state.codec, result, page)
    selected_form = _selected_form(state, result)
    form_uncovered = _form_uncovered(state, result, selected_form)
    passes = result.status == "ok" and round_trip is True and not form_uncovered
    drift = (
        [item.to_json() for item in result.drift]
        if include_evidence
        else _drift_summary(result)
    )
    return {
        "status": result.status,
        "round_trip": round_trip,
        "passes": passes,
        "selected_form": selected_form,
        "form_uncovered": form_uncovered,
        "drift": drift,
        "drift_total": len(result.drift),
        "drift_hint": drift_hint(drift) if include_evidence else "",
    }


def _event_drift(evaluation: dict[str, Any], stage: str) -> dict[str, Any]:
    return {
        f"drift_{stage}": evaluation["drift"],
        f"drift_total_{stage}": evaluation["drift_total"],
        f"drift_hint_{stage}": evaluation["drift_hint"],
    }


def _empty_event_drift(stage: str) -> dict[str, Any]:
    return {
        f"drift_{stage}": None,
        f"drift_total_{stage}": None,
        f"drift_hint_{stage}": None,
    }


def _selected_form(state: _State, result: AssertResult) -> str | None:
    if result.status != "ok" or state.routing_field is None:
        return None
    value = result.extracted.get(state.routing_field)
    if not isinstance(value, dict):
        return None
    form = value.get("form")
    return str(form) if form in state.form_names else None


def _form_uncovered(
    state: _State,
    result: AssertResult,
    selected_form: str | None,
) -> bool:
    if not state.form_names or selected_form is not None:
        return False
    if result.status == "ok":
        return True
    return any(
        item.field == state.routing_field
        and (
            (item.kind == "route" and item.reason == "no_form_anchor")
            or (item.kind == "oneof" and item.reason == "no_form_matched")
        )
        for item in result.drift
    )


def _trigger_reason(state: _State, evaluation: dict[str, Any]) -> str:
    if evaluation["form_uncovered"]:
        return "form_uncovered"
    scope = "form" if state.form_split else "codec"
    if evaluation["status"] != "ok":
        return f"{scope}_{evaluation['status']}"
    return f"{scope}_round_trip_failed"


def _evaluation_summary(
    state: _State,
    pages: Sequence[BenchmarkPage],
    results: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    statuses = Counter(str(result["status"]) for result in results)
    checked = sum(int(result["round_trip"] is not None) for result in results)
    passed = sum(int(result["round_trip"] is True) for result in results)
    pass_count = sum(int(result["passes"]) for result in results)
    selection_counts = Counter(
        str(result["selected_form"])
        for result in results
        if result["selected_form"] is not None
    )
    observed_forms = set(selection_counts)
    page_form_eligible_count = len(pages) if state.form_names else 0
    page_form_coverage_count = sum(selection_counts.values())
    form_uncovered_page_ids = [
        page.page_id
        for page, result in zip(pages, results, strict=True)
        if result["form_uncovered"]
    ]
    return {
        "ok_count": statuses["ok"],
        "ok_rate": statuses["ok"] / len(pages) if pages else 0.0,
        "pass_count": pass_count,
        "pass_rate": pass_count / len(pages) if pages else 0.0,
        "status_counts": dict(sorted(statuses.items())),
        "round_trip_checked": checked,
        "round_trip_passed": passed,
        "round_trip_rate": passed / checked if checked else None,
        "routing_field": state.routing_field,
        "form_split": state.form_split,
        "form_count": len(state.form_names),
        "form_names": list(state.form_names),
        "form_split_observed": state.form_split and len(observed_forms) >= 2,
        "page_form_eligible_count": page_form_eligible_count,
        "page_form_coverage_count": page_form_coverage_count,
        "page_form_coverage_rate": (
            page_form_coverage_count / page_form_eligible_count
            if page_form_eligible_count
            else None
        ),
        "form_coverage_count": len(observed_forms),
        "form_coverage_rate": (
            len(observed_forms) / len(state.form_names) if state.form_names else None
        ),
        "form_selection_counts": dict(sorted(selection_counts.items())),
        "form_uncovered_count": len(form_uncovered_page_ids),
        "form_uncovered_page_ids": form_uncovered_page_ids,
        "pages": [
            {"page_id": page.page_id, **result}
            for page, result in zip(pages, results, strict=True)
        ],
    }


def _compare_evaluations(
    pages: Sequence[BenchmarkPage],
    before: Sequence[dict[str, Any]],
    after: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    improved = []
    regressed = []
    transitions: Counter[str] = Counter()
    form_transitions: Counter[str] = Counter()
    for page, left, right in zip(pages, before, after, strict=True):
        transitions[f"{left['status']}->{right['status']}"] += 1
        left_form = left["selected_form"] or "<none>"
        right_form = right["selected_form"] or "<none>"
        form_transitions[f"{left_form}->{right_form}"] += 1
        if not left["passes"] and right["passes"]:
            improved.append(page.page_id)
        elif left["passes"] and not right["passes"]:
            regressed.append(page.page_id)
    return {
        "improved_count": len(improved),
        "improved_page_ids": improved,
        "regressed_count": len(regressed),
        "regressed_page_ids": regressed,
        "net_improvement": len(improved) - len(regressed),
        "status_transitions": dict(sorted(transitions.items())),
        "form_transitions": dict(sorted(form_transitions.items())),
        "form_uncovered_count_delta": sum(int(result["form_uncovered"]) for result in after)
        - sum(int(result["form_uncovered"]) for result in before),
        "ok_count_delta": sum(int(result["status"] == "ok") for result in after)
        - sum(int(result["status"] == "ok") for result in before),
        "round_trip_passed_delta": sum(int(result["round_trip"] is True) for result in after)
        - sum(int(result["round_trip"] is True) for result in before),
    }


def _page_is_covered(state: _State, page: BenchmarkPage) -> bool:
    return bool(_evaluate_page(state, page)["passes"])


def _result_round_trip(
    codec: _CodecArtifact,
    result: AssertResult,
    page: BenchmarkPage,
) -> bool | None:
    if result.status != "ok":
        return None
    try:
        rendered = render(codec.plan, result.extracted)
    except (KeyError, TypeError, ValueError):
        return False
    return residual_round_trip_equal(rendered, page.html, result.residual, result.masks)


def _coverage(state: _State, pages: Sequence[BenchmarkPage]) -> dict[str, Any]:
    evaluations = [_evaluate_page(state, page) for page in pages]
    uncovered = [
        page.page_id
        for page, evaluation in zip(pages, evaluations, strict=True)
        if not evaluation["passes"]
    ]
    form_uncovered = [
        page.page_id
        for page, evaluation in zip(pages, evaluations, strict=True)
        if evaluation["form_uncovered"]
    ]
    selection_counts = Counter(
        str(evaluation["selected_form"])
        for evaluation in evaluations
        if evaluation["selected_form"] is not None
    )
    observed_forms = set(selection_counts)
    page_form_eligible_count = len(pages) if state.form_names else 0
    page_form_coverage_count = sum(selection_counts.values())
    return {
        "state": state,
        "page_count": len(pages),
        "covered_count": len(pages) - len(uncovered),
        "uncovered_count": len(uncovered),
        "uncovered_page_ids": uncovered,
        "form_split": state.form_split,
        "form_split_observed": state.form_split and len(observed_forms) >= 2,
        "page_form_eligible_count": page_form_eligible_count,
        "page_form_coverage_count": page_form_coverage_count,
        "page_form_coverage_rate": (
            page_form_coverage_count / page_form_eligible_count
            if page_form_eligible_count
            else None
        ),
        "form_coverage_count": len(observed_forms),
        "form_coverage_rate": (
            len(observed_forms) / len(state.form_names) if state.form_names else None
        ),
        "form_selection_counts": dict(sorted(selection_counts.items())),
        "form_uncovered_page_ids": form_uncovered,
        "page_forms": [
            {"page_id": page.page_id, **evaluation}
            for page, evaluation in zip(pages, evaluations, strict=True)
        ],
    }


def _state_summary(state: _State, pages: Sequence[BenchmarkPage]) -> dict[str, Any]:
    return _state_summary_from_coverage(_coverage(state, pages))


def _state_summary_from_coverage(coverage: dict[str, Any]) -> dict[str, Any]:
    state: _State = coverage["state"]
    codec = state.codec
    return {
        "history_page_count": coverage["page_count"],
        "history_covered_count": coverage["covered_count"],
        "history_uncovered_count": coverage["uncovered_count"],
        "history_uncovered_page_ids": coverage["uncovered_page_ids"],
        "candidate_count": 1,
        "routing_field": state.routing_field,
        "form_split": state.form_split,
        "form_count": len(state.form_names),
        "form_names": list(state.form_names),
        "form_split_observed": coverage["form_split_observed"],
        "page_form_eligible_count": coverage["page_form_eligible_count"],
        "page_form_coverage_count": coverage["page_form_coverage_count"],
        "page_form_coverage_rate": coverage["page_form_coverage_rate"],
        "form_coverage_count": coverage["form_coverage_count"],
        "form_coverage_rate": coverage["form_coverage_rate"],
        "form_selection_counts": coverage["form_selection_counts"],
        "form_uncovered_page_ids": coverage["form_uncovered_page_ids"],
        "codec_sha256": codec.codec_sha256,
        "sample_count": codec.sample_count,
        "literal_bytes": codec.literal_bytes,
        "hole_count": codec.hole_count,
        "codec_bytes": codec.codec_bytes,
        "codec_fixed_point": codec.codec_fixed_point,
        "codec_semantic_fixed_point": codec.codec_semantic_fixed_point,
        "page_forms": coverage["page_forms"],
    }


def _codec_churn(before: _State, after: _State) -> dict[str, Any]:
    edge_churn = _edge_churn(before.codec.codec_html, after.codec.codec_html)
    before_forms = set(before.form_names)
    after_forms = set(after.form_names)
    return {
        "codec_changed": before.codec.codec_sha256 != after.codec.codec_sha256,
        "codec_sha256_before": before.codec.codec_sha256,
        "codec_sha256_after": after.codec.codec_sha256,
        "form_names_added": sorted(after_forms - before_forms),
        "form_names_removed": sorted(before_forms - after_forms),
        "form_count_before": len(before.form_names),
        "form_count_after": len(after.form_names),
        "form_count_delta": len(after.form_names) - len(before.form_names),
        **edge_churn,
        "codec_bytes_before": before.codec.codec_bytes,
        "codec_bytes_after": after.codec.codec_bytes,
        "codec_bytes_delta": after.codec.codec_bytes - before.codec.codec_bytes,
        "literal_bytes_before": before.codec.literal_bytes,
        "literal_bytes_after": after.codec.literal_bytes,
        "literal_bytes_delta": after.codec.literal_bytes - before.codec.literal_bytes,
        "hole_count_before": before.codec.hole_count,
        "hole_count_after": after.codec.hole_count,
    }


def _edge_churn(before: str, after: str) -> dict[str, int | float]:
    """Serialized edge churn: bytes outside the common prefix and suffix."""
    left = before.encode("utf-8", errors="surrogatepass")
    right = after.encode("utf-8", errors="surrogatepass")
    prefix = 0
    for left_byte, right_byte in zip(left, right):
        if left_byte != right_byte:
            break
        prefix += 1
    suffix = 0
    suffix_limit = min(len(left), len(right)) - prefix
    while suffix < suffix_limit and left[-1 - suffix] == right[-1 - suffix]:
        suffix += 1
    changed_before = len(left) - prefix - suffix
    changed_after = len(right) - prefix - suffix
    denominator = len(left) + len(right)
    churn_ratio = (changed_before + changed_after) / denominator if denominator else 0.0
    return {
        "serialized_edge_common_prefix_bytes": prefix,
        "serialized_edge_common_suffix_bytes": suffix,
        "serialized_edge_changed_bytes_before": changed_before,
        "serialized_edge_changed_bytes_after": changed_after,
        "serialized_edge_churn_ratio": churn_ratio,
    }


def _literal_bytes(template: Template) -> int:
    total = 0
    for part in template.parts:
        if isinstance(part, str):
            total += text_byte_len(part)
        else:
            total += sum(_literal_bytes(child) for child in part.subtemplates())
    return total


def _hole_signatures(template: Template) -> tuple[tuple[object, ...], ...]:
    rows: list[tuple[object, ...]] = []

    def visit(current: Template, path: tuple[str | int, ...]) -> None:
        ordinal = 0
        for part in current.parts:
            if isinstance(part, str):
                continue
            address = (*path, "hole", ordinal)
            effective_min = (
                part.min_count
                if part.min_count is not None
                else (part.count[0] if part.count else None)
            )
            rows.append((
                address,
                part.field,
                part.kind,
                part.content_kind,
                part.count,
                effective_min,
                part.max_count,
                round(part.presence, 3),
                json.dumps(part.derive, ensure_ascii=False, sort_keys=True)
                if part.derive is not None
                else None,
                part.embedded,
                json.dumps(part.embedded_align, ensure_ascii=False, sort_keys=True)
                if part.embedded_align
                else None,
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
            ordinal += 1

    visit(template, ())
    return tuple(rows)


def _drift_summary(result: AssertResult) -> list[dict[str, object]]:
    return [item.to_json() for item in result.drift[:5]]


def _hint_metrics(prefix: str, hints: Sequence[str]) -> dict[str, int | float]:
    lengths = [len(hint) for hint in hints]
    return {
        f"{prefix}_count": len(lengths),
        f"{prefix}_p50_chars": percentile(lengths, 0.5) if lengths else 0.0,
        f"{prefix}_p95_chars": percentile(lengths, 0.95) if lengths else 0.0,
        f"{prefix}_max_chars": max(lengths, default=0),
    }


def _split_manifest(
    induction: Sequence[BenchmarkPage],
    dev: Sequence[BenchmarkPage],
    final: Sequence[BenchmarkPage],
) -> dict[str, Any]:
    partitions = {
        "induction": list(induction),
        "dev": list(dev),
        "final": list(final),
    }
    return {
        "induction_page_ids": [page.page_id for page in induction],
        "dev_page_ids": [page.page_id for page in dev],
        "final_page_ids": [page.page_id for page in final],
        "final_test_untouched": True,
        "page_id_disjoint": len({page.page_id for page in (*induction, *dev, *final)})
        == len(induction) + len(dev) + len(final),
        "content_sha256_disjoint": not _cross_split_overlap(
            tuple(partitions.items()),
            _content_sha256,
        ),
        "url_content_sha256_disjoint": not _cross_split_overlap(
            tuple(partitions.items()),
            _url_content_sha256,
        ),
        "content_sha256s": {
            name: [_content_sha256(page) for page in pages]
            for name, pages in partitions.items()
        },
        "url_content_sha256s": {
            name: [_url_content_sha256(page) for page in pages]
            for name, pages in partitions.items()
        },
        "final_content_sha256s": [_content_sha256(page) for page in final],
    }


def _pages_fingerprint(pages: Sequence[BenchmarkPage]) -> str:
    return _digest(
        f"{page.page_id}\0{page.url}\0{_sha256(page.html)}"
        for page in pages
    )


def _digest(values: Iterable[str]) -> str:
    payload = "\n".join(values)
    return hashlib.sha256(payload.encode("utf-8", errors="surrogatepass")).hexdigest()


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", errors="surrogatepass")).hexdigest()


def _content_sha256(page: BenchmarkPage) -> str:
    return _sha256(page.html)


def _url_content_sha256(page: BenchmarkPage) -> str:
    return _sha256(f"{page.url}\0{page.html}")


def _summarize(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    completed = [row for row in rows if row.get("status") in {"ok", "repair_incomplete"}]
    metrics = [row["metrics"] for row in completed]
    final_statuses: Counter[str] = Counter()
    for row in completed:
        final_statuses.update(row["final_test"]["after"]["status_counts"])
    attempts = sum(int(metric["repair_attempt_count"]) for metric in metrics)
    successes = sum(int(metric["repair_success_count"]) for metric in metrics)
    final_pages = sum(int(metric["final_page_count"]) for metric in metrics)
    final_pass = sum(int(metric["final_pass_count"]) for metric in metrics)
    final_ok = sum(int(metric["final_ok_count"]) for metric in metrics)
    final_round_trip_checked = sum(int(metric["final_round_trip_checked"]) for metric in metrics)
    final_round_trip_passed = sum(int(metric["final_round_trip_passed"]) for metric in metrics)
    final_form_page_eligible = sum(
        int(metric["final_page_form_eligible_count"]) for metric in metrics
    )
    final_form_page_covered = sum(
        int(metric["final_page_form_coverage_count"]) for metric in metrics
    )
    final_form_declared = sum(int(metric["final_form_count"]) for metric in metrics)
    final_forms_covered = sum(int(metric["final_form_coverage_count"]) for metric in metrics)
    trigger_reasons: Counter[str] = Counter()
    final_form_selections: Counter[str] = Counter()
    for metric in metrics:
        trigger_reasons.update(metric["trigger_reason_counts"])
        final_form_selections.update(metric["final_form_selection_counts"])
    repair_seconds = sum(float(metric["repair_wall_seconds_total"]) for metric in metrics)
    trigger_hints = [
        str(event["drift_hint_before"])
        for row in completed
        for event in row["events"]
        if event["triggered"] and event["drift_hint_before"]
    ]
    final_hints = [
        str(page["drift_hint"])
        for row in completed
        for page in row["final_test"]["after"]["pages"]
        if page["drift_hint"]
    ]
    return {
        "requested_group_count": len(rows),
        "completed_group_count": len(completed),
        "ok_group_count": sum(int(row["status"] == "ok") for row in completed),
        "repair_incomplete_group_count": sum(
            int(row["status"] == "repair_incomplete") for row in completed
        ),
        "dev_page_count": sum(int(metric["dev_page_count"]) for metric in metrics),
        "trigger_count": attempts,
        "repair_attempt_count": attempts,
        "repair_success_count": successes,
        "repair_success_rate": successes / attempts if attempts else None,
        "historical_regression_count": sum(
            int(metric["historical_regression_count"]) for metric in metrics
        ),
        "old_form_preservation_failure_count": sum(
            int(metric["old_form_preservation_failure_count"]) for metric in metrics
        ),
        "trigger_reason_counts": dict(sorted(trigger_reasons.items())),
        "form_uncovered_trigger_count": trigger_reasons["form_uncovered"],
        "form_split_group_count": sum(
            int(metric["form_split_observed"]) for metric in metrics
        ),
        "final_form_split_group_count": sum(
            int(metric["final_form_split"]) for metric in metrics
        ),
        "repair_wall_seconds_total": repair_seconds,
        "repair_wall_seconds_per_attempt": repair_seconds / attempts if attempts else 0.0,
        **_hint_metrics("trigger_drift_hint", trigger_hints),
        **_hint_metrics("final_drift_hint", final_hints),
        "final_page_count": final_pages,
        "final_pass_count": final_pass,
        "final_pass_rate": final_pass / final_pages if final_pages else 0.0,
        "final_ok_count": final_ok,
        "final_ok_rate": final_ok / final_pages if final_pages else 0.0,
        "final_status_counts": dict(sorted(final_statuses.items())),
        "final_round_trip_checked": final_round_trip_checked,
        "final_round_trip_passed": final_round_trip_passed,
        "final_round_trip_rate": (
            final_round_trip_passed / final_round_trip_checked
            if final_round_trip_checked
            else None
        ),
        "final_page_form_eligible_count": final_form_page_eligible,
        "final_page_form_coverage_count": final_form_page_covered,
        "final_page_form_coverage_rate": (
            final_form_page_covered / final_form_page_eligible
            if final_form_page_eligible
            else None
        ),
        "final_form_declared_count": final_form_declared,
        "final_form_coverage_count": final_forms_covered,
        "final_form_coverage_rate": (
            final_forms_covered / final_form_declared if final_form_declared else None
        ),
        "final_form_selection_counts": dict(sorted(final_form_selections.items())),
        "final_form_uncovered_count": sum(
            int(metric["final_form_uncovered_count"]) for metric in metrics
        ),
        "final_improved_count": sum(int(metric["final_improved_count"]) for metric in metrics),
        "final_regressed_count": sum(int(metric["final_regressed_count"]) for metric in metrics),
        "final_net_improvement": sum(int(metric["final_net_improvement"]) for metric in metrics),
    }


def _failed_report(
    configuration: dict[str, Any],
    seed: str,
    started: float,
    exc: Exception,
) -> dict[str, Any]:
    return {
        "status": "failed",
        "profile": _PROFILE,
        "uses_real_llm": False,
        "llm_policy": "deterministic-induction-and-assertion-only",
        "seed": seed,
        "configuration": configuration,
        "groups": [],
        "errors": [{"error_type": type(exc).__name__, "error": str(exc)}],
        "summary": {
            "requested_group_count": 0,
            "completed_group_count": 0,
            "benchmark_wall_seconds": time.perf_counter() - started,
        },
    }
