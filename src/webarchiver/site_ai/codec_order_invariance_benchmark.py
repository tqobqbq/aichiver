from __future__ import annotations

import copy
import hashlib
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from webarchiver.site_ai.codec_benchmark import _hole_signatures
from webarchiver.site_ai.codec_benchmark_datasets import BenchmarkPage, load_swde_groups
from webarchiver.site_ai.codec_governance import prepare_codec_template
from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.induce import induce
from webarchiver.site_ai.template_tree.model import Template
from webarchiver.site_ai.template_tree.plan import compile_codec_html
from webarchiver.site_ai.template_tree.render import render
from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal, text_byte_len


Inducer = Callable[[list[dict[str, str]]], Iterable[Template]]
_PROFILE = "webarchiver-swde-codec-order-invariance-v1"
_ORDER_NAMES = ("original", "reverse", "seeded_shuffle")


def run_swde_codec_order_invariance_benchmark(
    *,
    swde_root: str,
    include_sites: Iterable[str] = (),
    induction_counts: Iterable[int] = (2, 5, 10),
    seed: str = "webarchiver-codec-order-v1",
    production_inducer: Inducer | None = None,
) -> dict[str, Any]:
    """Require production induction to emit identical codecs for three input orders."""

    started = time.perf_counter()
    counts = tuple(sorted(set(int(count) for count in induction_counts)))
    if not counts or counts[0] < 2:
        raise ValueError("induction counts must contain values >= 2")
    sites = tuple(str(site) for site in include_sites)
    groups = load_swde_groups(
        swde_root,
        include_sites=sites,
        max_pages_per_site=counts[-1],
        seed=seed,
    )
    inducer = production_inducer or induce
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
            rows.append(_run_case(group.name, group.pages[:count], seed=seed, inducer=inducer))

    reasons = _status_reasons(rows, groups_found=len(groups))
    return {
        "status": "ok" if rows and not reasons else "failed",
        "status_reasons": reasons,
        "profile": _PROFILE,
        "uses_real_llm": False,
        "llm_policy": "deterministic-production-induction-only",
        "network_used": False,
        "seed": seed,
        "configuration": {
            "swde_root": swde_root,
            "include_sites": list(sites),
            "induction_counts": list(counts),
            "orders": list(_ORDER_NAMES),
            "reference_order": "original",
            "exact_codec_sequence_bytes_required": True,
            "codec_sequence_digest": "sha256-with-count-and-length-framing",
            "timing_scope": "production_inducer_call_only",
            "unexpected_form_definition": (
                "a declared oneof arm selected by no input page, or a selected form label "
                "absent from that field's declared arms"
            ),
        },
        "rows": rows,
        "summary": _summary(rows, benchmark_seconds=time.perf_counter() - started),
    }


def _run_case(
    group: str,
    pages: tuple[BenchmarkPage, ...],
    *,
    seed: str,
    inducer: Inducer,
) -> dict[str, Any]:
    input_fingerprint = _page_set_fingerprint(pages)
    ordered_pages = _order_variants(pages, seed=seed, group=group)
    runs = [
        _run_order(
            group,
            name,
            ordered,
            expected_input_fingerprint=input_fingerprint,
            inducer=inducer,
        )
        for name, ordered in ordered_pages.items()
    ]
    reference = runs[0]
    reference_sequence = reference.get("_codec_sequence_bytes")
    reference_digest = _nested(reference, "codec_sequence", "sha256")
    for run in runs:
        sequence = run.get("_codec_sequence_bytes")
        digest = _nested(run, "codec_sequence", "sha256")
        byte_equal = sequence is not None and reference_sequence is not None and sequence == reference_sequence
        digest_equal = digest is not None and reference_digest is not None and digest == reference_digest
        exact = {
            "reference_order": "original",
            "sha256_equal": digest_equal,
            "byte_equal": byte_equal,
            "gate_passed": digest_equal and byte_equal,
        }
        run["exact_equality"] = exact
        hard_gates = run.get("hard_gates")
        if isinstance(hard_gates, dict):
            hard_gates["exact_codec_sequence_equality"] = exact["gate_passed"]
            hard_gates["all_passed"] = all(
                bool(value) for key, value in hard_gates.items() if key != "all_passed"
            )
            run["status"] = "ok" if hard_gates["all_passed"] else "failed_hard_gate"
        run.pop("_codec_sequence_bytes", None)

    exact_gate = all(bool(run["exact_equality"]["gate_passed"]) for run in runs)
    hard_gate = all(run.get("status") == "ok" for run in runs)
    return {
        "group": group,
        "induction_count": len(pages),
        "status": "ok" if exact_gate and hard_gate else "failed",
        "input_fingerprint_sha256": input_fingerprint,
        "input_page_ids": [page.page_id for page in pages],
        "orders": runs,
        "exact_equality": {
            "reference_order": "original",
            "all_sequence_sha256_equal": all(
                _nested(run, "exact_equality", "sha256_equal") is True for run in runs
            ),
            "all_sequence_bytes_equal": all(
                _nested(run, "exact_equality", "byte_equal") is True for run in runs
            ),
            "distinct_sequence_sha256s": sorted({
                str(digest)
                for run in runs
                if (digest := _nested(run, "codec_sequence", "sha256")) is not None
            }),
            "gate_passed": exact_gate,
        },
        "all_order_hard_gates_passed": hard_gate,
    }


def _run_order(
    group: str,
    order_name: str,
    pages: tuple[BenchmarkPage, ...],
    *,
    expected_input_fingerprint: str,
    inducer: Inducer,
) -> dict[str, Any]:
    started = time.perf_counter()
    induction_started = time.perf_counter()
    try:
        templates = tuple(inducer([{"html": page.html, "url": page.url} for page in pages]))
    except Exception as exc:
        induction_seconds = time.perf_counter() - induction_started
        return {
            "order": order_name,
            "status": "error",
            "group": group,
            "page_ids": [page.page_id for page in pages],
            "order_fingerprint_sha256": _page_order_fingerprint(pages),
            "input_set_fingerprint_sha256": _page_set_fingerprint(pages),
            "induction_seconds": induction_seconds,
            "seconds_per_page": induction_seconds / len(pages),
            "wall_seconds": time.perf_counter() - started,
            "error_type": type(exc).__name__,
            "error": str(exc),
        }
    induction_seconds = time.perf_counter() - induction_started

    try:
        artifacts = [_codec_artifact(template) for template in templates]
    except Exception as exc:
        return {
            "order": order_name,
            "status": "error",
            "group": group,
            "page_ids": [page.page_id for page in pages],
            "order_fingerprint_sha256": _page_order_fingerprint(pages),
            "input_set_fingerprint_sha256": _page_set_fingerprint(pages),
            "induction_seconds": induction_seconds,
            "seconds_per_page": induction_seconds / len(pages),
            "wall_seconds": time.perf_counter() - started,
            "template_count": len(templates),
            "error_type": type(exc).__name__,
            "error": str(exc),
        }

    canonical_codecs = tuple(artifact.pop("_canonical_codec") for artifact in artifacts)
    sequence_bytes = tuple(codec.encode("utf-8", errors="surrogatepass") for codec in canonical_codecs)
    same_input_set = _page_set_fingerprint(pages) == expected_input_fingerprint
    unified = len(templates) == 1
    page_metrics = _evaluate_pages(artifacts[0]["_plan"], templates[0], pages) if unified else None
    for artifact in artifacts:
        artifact.pop("_plan", None)
    all_fixed = bool(artifacts) and all(bool(artifact["text_fixed_point"]) for artifact in artifacts)
    all_semantic = bool(artifacts) and all(bool(artifact["semantic_fixed_point"]) for artifact in artifacts)
    all_governed = bool(artifacts) and all(bool(artifact["governance_passed"]) for artifact in artifacts)
    all_compiled = bool(artifacts) and all(bool(artifact["compile_passed"]) for artifact in artifacts)
    sample_count_matches = unified and int(artifacts[0]["sample_count"]) == len(pages)
    hard_gates = {
        "same_input_set": same_input_set,
        "unified_single_codec": unified,
        "sample_count_matches_input": sample_count_matches,
        "codec_text_fixed_point": all_fixed,
        "codec_semantic_fixed_point": all_semantic,
        "governance_passed": all_governed,
        "compile_passed": all_compiled,
        "generated_pages_zero_drift": bool(page_metrics and page_metrics["zero_drift_count"] == len(pages)),
        "masked_round_trip_all": bool(page_metrics and page_metrics["round_trip_passed"] == len(pages)),
        "no_unexpected_forms": bool(page_metrics and page_metrics["unexpected_form_count"] == 0),
        "exact_codec_sequence_equality": False,
        "all_passed": False,
    }
    return {
        "order": order_name,
        "status": "pending_exact_equality",
        "group": group,
        "page_ids": [page.page_id for page in pages],
        "order_fingerprint_sha256": _page_order_fingerprint(pages),
        "input_set_fingerprint_sha256": _page_set_fingerprint(pages),
        "induction_seconds": induction_seconds,
        "seconds_per_page": induction_seconds / len(pages),
        "wall_seconds": time.perf_counter() - started,
        "template_count": len(templates),
        "codec_sequence": {
            "count": len(sequence_bytes),
            "sha256": _codec_sequence_digest(sequence_bytes),
            "bytes_total": sum(len(codec) for codec in sequence_bytes),
            "codec_sha256s": [hashlib.sha256(codec).hexdigest() for codec in sequence_bytes],
            "codec_byte_counts": [len(codec) for codec in sequence_bytes],
        },
        "codec_artifacts": artifacts,
        "page_metrics": page_metrics,
        "hard_gates": hard_gates,
        "_codec_sequence_bytes": sequence_bytes,
    }


def _codec_artifact(template: Template) -> dict[str, Any]:
    serialized = to_codec_html(template)
    reparsed = from_codec_html(serialized)
    canonical = to_codec_html(reparsed)
    plan = compile_codec_html(serialized, cache=False)
    governance_error = None
    try:
        prepare_codec_template(copy.deepcopy(template), apex_hostname=None)
        governance_passed = True
    except Exception as exc:
        governance_passed = False
        governance_error = f"{type(exc).__name__}: {exc}"
    oneofs = [hole for hole in plan.walk_holes() if hole.kind == "oneof"]
    return {
        "codec_sha256": hashlib.sha256(canonical.encode("utf-8", errors="surrogatepass")).hexdigest(),
        "codec_bytes": text_byte_len(canonical),
        "sample_count": plan.template.sample_count,
        "hole_count": len(list(plan.walk_holes())),
        "oneof_count": len(oneofs),
        "form_count": sum(len(hole.arms or ()) for hole in oneofs),
        "text_fixed_point": canonical == serialized,
        "semantic_fixed_point": canonical == serialized and _hole_signatures(template) == _hole_signatures(reparsed),
        "governance_passed": governance_passed,
        "governance_error": governance_error,
        "compile_passed": True,
        "_canonical_codec": canonical,
        "_plan": plan,
    }


def _evaluate_pages(plan: Any, template: Template, pages: tuple[BenchmarkPage, ...]) -> dict[str, Any]:
    statuses: Counter[str] = Counter()
    drift_items = zero_drift = round_trip_checked = round_trip_passed = 0
    selected: defaultdict[tuple[str, str], int] = defaultdict(int)
    declared = {
        (hole.field, name)
        for hole in template.walk_holes()
        if hole.kind == "oneof"
        for name, _arm in hole.arms or ()
    }
    declared_fields: defaultdict[str, set[str]] = defaultdict(set)
    for field, name in declared:
        declared_fields[field].add(name)
    page_results: list[dict[str, Any]] = []
    for page in pages:
        result = assert_extract(plan, page.html)
        statuses[result.status] += 1
        drift_count = len(result.drift)
        drift_items += drift_count
        clean = result.status == "ok" and drift_count == 0
        zero_drift += int(clean)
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
            _collect_selected_forms(result.extracted, declared_fields, selected)
        page_results.append({
            "page_id": page.page_id,
            "status": result.status,
            "drift_count": drift_count,
            "masked_round_trip": round_trip,
        })

    unobserved = sorted(declared - set(selected))
    unknown = sorted(set(selected) - declared)
    unexpected = [
        {"field": field, "form": form, "reason": "declared_but_unobserved"}
        for field, form in unobserved
    ] + [
        {"field": field, "form": form, "reason": "selected_but_undeclared"}
        for field, form in unknown
    ]
    return {
        "page_count": len(pages),
        "status_counts": dict(sorted(statuses.items())),
        "zero_drift_count": zero_drift,
        "drift_item_count": drift_items,
        "round_trip_checked": round_trip_checked,
        "round_trip_passed": round_trip_passed,
        "declared_form_count": len(declared),
        "observed_form_count": len(set(selected) & declared),
        "unexpected_form_count": len(unexpected),
        "unexpected_forms": unexpected,
        "selected_form_counts": [
            {"field": field, "form": form, "page_count": count}
            for (field, form), count in sorted(selected.items())
        ],
        "page_results": page_results,
    }


def _collect_selected_forms(
    value: object,
    declared_fields: Mapping[str, set[str]],
    selected: defaultdict[tuple[str, str], int],
) -> None:
    if isinstance(value, dict):
        for field, child in value.items():
            if isinstance(child, dict) and field in declared_fields and isinstance(child.get("form"), str):
                selected[(field, str(child["form"]))] += 1
            _collect_selected_forms(child, declared_fields, selected)
    elif isinstance(value, list):
        for child in value:
            _collect_selected_forms(child, declared_fields, selected)


def _order_variants(
    pages: tuple[BenchmarkPage, ...],
    *,
    seed: str,
    group: str,
) -> dict[str, tuple[BenchmarkPage, ...]]:
    shuffled = tuple(sorted(
        pages,
        key=lambda page: (
            _seeded_page_key(seed, group, page),
            page.page_id,
            _page_identity_digest(page),
        ),
    ))
    return {
        "original": pages,
        "reverse": tuple(reversed(pages)),
        "seeded_shuffle": shuffled,
    }


def _seeded_page_key(seed: str, group: str, page: BenchmarkPage) -> bytes:
    digest = hashlib.sha256()
    _digest_field(digest, seed)
    _digest_field(digest, group)
    _digest_field(digest, page.page_id)
    digest.update(bytes.fromhex(_page_identity_digest(page)))
    return digest.digest()


def _page_set_fingerprint(pages: Sequence[BenchmarkPage]) -> str:
    identities = sorted(bytes.fromhex(_page_identity_digest(page)) for page in pages)
    return _framed_digest(identities, domain=b"webarchiver-swde-page-set-v1")


def _page_order_fingerprint(pages: Sequence[BenchmarkPage]) -> str:
    identities = [bytes.fromhex(_page_identity_digest(page)) for page in pages]
    return _framed_digest(identities, domain=b"webarchiver-swde-page-order-v1")


def _page_identity_digest(page: BenchmarkPage) -> str:
    digest = hashlib.sha256()
    _digest_field(digest, page.dataset)
    _digest_field(digest, page.group)
    _digest_field(digest, page.page_id)
    _digest_field(digest, page.url)
    _digest_field(digest, page.html)
    return digest.hexdigest()


def _codec_sequence_digest(codecs: Sequence[bytes]) -> str:
    return _framed_digest(codecs, domain=b"webarchiver-canonical-codec-sequence-v1")


def _framed_digest(values: Sequence[bytes], *, domain: bytes) -> str:
    digest = hashlib.sha256()
    digest.update(domain)
    digest.update(len(values).to_bytes(8, "big"))
    for value in values:
        digest.update(len(value).to_bytes(8, "big"))
        digest.update(value)
    return digest.hexdigest()


def _digest_field(digest: Any, value: str) -> None:
    encoded = value.encode("utf-8", errors="surrogatepass")
    digest.update(len(encoded).to_bytes(8, "big"))
    digest.update(encoded)


def _nested(mapping: Mapping[str, Any], outer: str, inner: str) -> object | None:
    value = mapping.get(outer)
    return value.get(inner) if isinstance(value, dict) else None


def _status_reasons(rows: Sequence[Mapping[str, Any]], *, groups_found: int) -> list[str]:
    if groups_found == 0:
        return ["no_swde_groups_selected"]
    reasons: list[str] = []
    for row in rows:
        if row.get("status") == "ok":
            continue
        label = f"{row.get('group')}@{row.get('induction_count')}"
        if row.get("status") == "insufficient_pages":
            reasons.append(f"{label}:insufficient_pages")
            continue
        if _nested(row, "exact_equality", "gate_passed") is not True:
            reasons.append(f"{label}:codec_sequence_order_dependent")
        for run in row.get("orders", ()):
            if not isinstance(run, dict) or run.get("status") == "ok":
                continue
            failed = run.get("hard_gates")
            failed_names = [
                key for key, value in failed.items() if key != "all_passed" and not value
            ] if isinstance(failed, dict) else [str(run.get("error_type") or "run_error")]
            reasons.append(f"{label}:{run.get('order')}:{','.join(failed_names)}")
    return reasons


def _summary(rows: Sequence[Mapping[str, Any]], *, benchmark_seconds: float) -> dict[str, Any]:
    orders = [
        run
        for row in rows
        for run in row.get("orders", ())
        if isinstance(run, dict)
    ]
    requested_order_runs = len(rows) * len(_ORDER_NAMES)
    return {
        "row_count": len(rows),
        "ok_row_count": sum(row.get("status") == "ok" for row in rows),
        "exact_equality_passed_row_count": sum(
            _nested(row, "exact_equality", "gate_passed") is True for row in rows
        ),
        "requested_order_run_count": requested_order_runs,
        "completed_order_run_count": len(orders),
        "hard_gate_passed_order_run_count": sum(run.get("status") == "ok" for run in orders),
        "induction_seconds_total": sum(
            float(run.get("induction_seconds") or 0.0) for run in orders
        ),
        "benchmark_wall_seconds_total": benchmark_seconds,
    }


__all__ = ["run_swde_codec_order_invariance_benchmark"]
