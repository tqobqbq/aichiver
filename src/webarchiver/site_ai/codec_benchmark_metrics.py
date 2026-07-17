from __future__ import annotations

import html as html_lib
import statistics
from dataclasses import dataclass
from typing import Iterable

from webarchiver.site_ai.codec_benchmark_datasets import BenchmarkPage


_MAPPING_STRATEGY = "per-field-exact-coverage-many-to-one-v1"
_MAPPING_EVIDENCE_SCORE_TYPE = "normalized-exact-value-coverage-required-1.0"
_OVERCAPTURE_EVIDENCE_SCORE_TYPE = "normalized-value-exact-or-min3-substring-coverage"


@dataclass(frozen=True, slots=True)
class FieldMapping:
    field_to_attribute: dict[str, str]
    pair_scores: dict[str, float]
    pair_coverages: dict[str, float]
    pair_exact_coverages: dict[str, float]
    pair_gold_coverages: dict[str, float]
    containment_candidates: dict[str, str]
    mapped_attribute_count: int


def flatten_record(record: dict) -> dict[str, tuple[str, ...]]:
    out: dict[str, list[str]] = {}

    def add(path: str, value: object) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if str(key).startswith("_") or (path and key == "form"):
                    continue
                add(f"{path}.{key}" if path else str(key), item)
            return
        if isinstance(value, list):
            for item in value:
                add(path, item)
            return
        if value is None:
            return
        out.setdefault(path, []).append(str(value))

    add("", record)
    return {path: tuple(values) for path, values in out.items() if path}


def learn_field_mapping(
    records: list[dict],
    pages: Iterable[BenchmarkPage],
    attributes: Iterable[str],
) -> FieldMapping:
    pages = list(pages)
    attributes = tuple(attributes)
    flattened = [flatten_record(record) for record in records]
    fields = sorted({field for row in flattened for field in row})
    pair_scores: dict[str, float] = {}
    pair_coverages: dict[str, float] = {}
    pair_exact_coverages: dict[str, float] = {}
    pair_gold_coverages: dict[str, float] = {}
    mapping: dict[str, str] = {}
    containment_candidates: dict[str, str] = {}
    for field in fields:
        exact_candidates: list[tuple[float, float, int, int, str]] = []
        containment: list[tuple[float, float, float, float, int, int, str]] = []
        for attribute in attributes:
            tp = fp = fn = exact_pages = 0
            related_predicted = predicted_total = related_gold = gold_total = 0
            for row, page in zip(flattened, pages, strict=True):
                predicted = _normalized_set(row.get(field, ()))
                expected = _normalized_set((page.gold_fields or {}).get(attribute, ()))
                tp += len(predicted & expected)
                fp += len(predicted - expected)
                fn += len(expected - predicted)
                exact_pages += int(predicted == expected and bool(expected))
                predicted_total += len(predicted)
                gold_total += len(expected)
                related_predicted += sum(
                    any(_mapping_values_related(value, gold) for gold in expected)
                    for value in predicted
                )
                related_gold += sum(
                    any(_mapping_values_related(value, gold) for value in predicted)
                    for gold in expected
                )
            score = f1(tp, fp, fn)
            exact_coverage = precision(tp, fp, fn)
            coverage = related_predicted / predicted_total if predicted_total else 0.0
            gold_coverage = related_gold / gold_total if gold_total else 0.0
            pair = f"{field}->{attribute}"
            pair_scores[pair] = score
            pair_coverages[pair] = coverage
            pair_exact_coverages[pair] = exact_coverage
            pair_gold_coverages[pair] = gold_coverage
            if exact_coverage == 1.0 and tp:
                exact_candidates.append((exact_coverage, score, tp, exact_pages, attribute))
            if related_predicted:
                containment.append(
                    (coverage, exact_coverage, gold_coverage, score, tp, exact_pages, attribute)
                )
        if exact_candidates:
            # Attribute-level FN may be supplied by sibling fields.  A field
            # may therefore cover only a subset, but every value it emits must
            # be an exact gold value before it participates in exact scoring.
            best_exact = sorted(
                exact_candidates,
                key=lambda item: (-item[0], -item[1], -item[2], -item[3], item[4]),
            )[0]
            mapping[field] = best_exact[4]
            continue
        if containment:
            best_containment = sorted(
                containment,
                key=lambda item: (
                    -item[0],
                    -item[1],
                    -item[2],
                    -item[3],
                    -item[4],
                    -item[5],
                    item[6],
                ),
            )[0]
            containment_candidates[field] = best_containment[6]
    return FieldMapping(
        field_to_attribute=mapping,
        pair_scores=pair_scores,
        pair_coverages=pair_coverages,
        pair_exact_coverages=pair_exact_coverages,
        pair_gold_coverages=pair_gold_coverages,
        containment_candidates=containment_candidates,
        mapped_attribute_count=len(set(mapping.values())),
    )


def score_field_mapping(
    records: list[dict],
    pages: Iterable[BenchmarkPage],
    mapping: FieldMapping,
    attributes: Iterable[str],
) -> dict[str, object]:
    pages = list(pages)
    flattened = [flatten_record(record) for record in records]
    attributes = tuple(attributes)
    totals = {attribute: [0, 0, 0] for attribute in attributes}
    exact_pages = 0
    predicted_value_count = 0
    mapped_value_count = 0
    duplicate_unmapped_value_count = 0
    novel_unmapped_value_count = 0
    cross_field_duplicate_value_count = 0
    cross_field_duplicate_group_count = 0
    cross_field_duplicate_page_count = 0
    cross_field_duplicate_fields: dict[tuple[str, ...], list[int]] = {}
    unmapped_field_counts: dict[str, list[int]] = {}
    for row, page in zip(flattened, pages, strict=True):
        predicted_by_attribute: dict[str, set[str]] = {}
        mapped_values: set[str] = set()
        fields_by_value: dict[str, list[str]] = {}
        for field, values in row.items():
            predicted_value_count += len(values)
            for value in _normalized_set(values):
                fields_by_value.setdefault(value, []).append(field)
            attribute = mapping.field_to_attribute.get(field)
            if attribute is not None:
                normalized = _normalized_set(values)
                predicted_by_attribute.setdefault(attribute, set()).update(normalized)
                mapped_values.update(normalized)
                mapped_value_count += len(values)
        duplicate_on_page = False
        for fields in fields_by_value.values():
            distinct_fields = tuple(sorted(set(fields)))
            if len(distinct_fields) < 2:
                continue
            duplicate_on_page = True
            redundant_count = len(distinct_fields) - 1
            cross_field_duplicate_group_count += 1
            cross_field_duplicate_value_count += redundant_count
            counts = cross_field_duplicate_fields.setdefault(distinct_fields, [0, 0])
            counts[0] += 1
            counts[1] += redundant_count
        cross_field_duplicate_page_count += int(duplicate_on_page)
        for field, values in row.items():
            if field in mapping.field_to_attribute:
                continue
            counts = unmapped_field_counts.setdefault(field, [0, 0, 0])
            for value in values:
                counts[0] += 1
                normalized = normalized_value(value)
                if normalized and normalized in mapped_values:
                    counts[1] += 1
                    duplicate_unmapped_value_count += 1
                else:
                    counts[2] += 1
                    novel_unmapped_value_count += 1
        page_exact = bool(attributes)
        for attribute in attributes:
            predicted = predicted_by_attribute.get(attribute, set())
            expected = _normalized_set((page.gold_fields or {}).get(attribute, ()))
            totals[attribute][0] += len(predicted & expected)
            totals[attribute][1] += len(predicted - expected)
            totals[attribute][2] += len(expected - predicted)
            page_exact = page_exact and predicted == expected
        exact_pages += int(page_exact)
    tp = sum(row[0] for row in totals.values())
    fp = sum(row[1] for row in totals.values())
    fn = sum(row[2] for row in totals.values())
    gold_unmapped_value_count = predicted_value_count - mapped_value_count
    gold_unmapped_value_rate = (
        gold_unmapped_value_count / predicted_value_count if predicted_value_count else 0.0
    )
    mapped_fields_by_attribute = {
        attribute: sorted(
            field
            for field, mapped_attribute in mapping.field_to_attribute.items()
            if mapped_attribute == attribute
        )
        for attribute in attributes
        if attribute in mapping.field_to_attribute.values()
    }
    per_attribute = {
        attribute: {
            "precision": precision(*counts),
            "recall": recall(*counts),
            "f1": f1(*counts),
            "tp": counts[0],
            "fp": counts[1],
            "fn": counts[2],
            "mapped_fields": mapped_fields_by_attribute.get(attribute, []),
        }
        for attribute, counts in totals.items()
    }
    return {
        "micro_precision": precision(tp, fp, fn),
        "micro_recall": recall(tp, fp, fn),
        "micro_f1": f1(tp, fp, fn),
        "macro_f1": statistics.fmean(row["f1"] for row in per_attribute.values()) if per_attribute else 0.0,
        "record_exact_rate": exact_pages / len(pages) if pages else 0.0,
        "record_exact_count": exact_pages,
        "page_count": len(pages),
        "attribute_count": len(attributes),
        "mapping_strategy": _MAPPING_STRATEGY,
        "mapping_evidence_score_type": _MAPPING_EVIDENCE_SCORE_TYPE,
        "mapping_evidence": {
            field: _mapping_evidence(field, attribute, mapping)
            for field, attribute in sorted(mapping.field_to_attribute.items())
        },
        "overcapture_candidate_count": len(mapping.containment_candidates),
        "overcapture_candidates": {
            field: _overcapture_evidence(field, attribute, mapping)
            for field, attribute in sorted(mapping.containment_candidates.items())
        },
        "mapped_field_count": len(mapping.field_to_attribute),
        "mapped_attribute_rate": mapping.mapped_attribute_count / len(attributes) if attributes else 0.0,
        "mapped_fields_by_attribute": mapped_fields_by_attribute,
        "gold_unmapped_value_count": gold_unmapped_value_count,
        "gold_unmapped_value_rate": gold_unmapped_value_rate,
        "duplicate_of_mapped_value_count": duplicate_unmapped_value_count,
        "duplicate_of_mapped_value_rate": (
            duplicate_unmapped_value_count / predicted_value_count if predicted_value_count else 0.0
        ),
        "novel_unmapped_value_count": novel_unmapped_value_count,
        "novel_unmapped_value_rate": (
            novel_unmapped_value_count / predicted_value_count if predicted_value_count else 0.0
        ),
        "cross_field_duplicate_value_count": cross_field_duplicate_value_count,
        "cross_field_duplicate_value_rate": (
            cross_field_duplicate_value_count / predicted_value_count if predicted_value_count else 0.0
        ),
        "cross_field_duplicate_group_count": cross_field_duplicate_group_count,
        "cross_field_duplicate_page_count": cross_field_duplicate_page_count,
        "cross_field_duplicate_page_rate": (
            cross_field_duplicate_page_count / len(pages) if pages else 0.0
        ),
        "cross_field_duplicate_fields": [
            {
                "fields": list(fields),
                "mapped_attributes": sorted(
                    {
                        mapping.field_to_attribute[field]
                        for field in fields
                        if field in mapping.field_to_attribute
                    }
                ),
                "unmapped_fields": [field for field in fields if field not in mapping.field_to_attribute],
                "duplicate_group_count": counts[0],
                "duplicate_value_count": counts[1],
            }
            for fields, counts in sorted(cross_field_duplicate_fields.items())
        ],
        "unmapped_fields": {
            field: _unmapped_field_summary(field, counts, mapping, predicted_value_count)
            for field, counts in sorted(unmapped_field_counts.items())
        },
        # Historical reports used this ambiguous name. Keep it as an exact alias while
        # new reports expose whether an unmapped value is duplicate or genuinely novel.
        "extra_value_rate": gold_unmapped_value_rate,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "predicted_value_count": predicted_value_count,
        "mapped_value_count": mapped_value_count,
        "per_attribute": per_attribute,
        "mapping": dict(sorted(mapping.field_to_attribute.items())),
    }


def _unmapped_field_summary(
    field: str,
    counts: list[int],
    mapping: FieldMapping,
    predicted_value_count: int,
) -> dict[str, object]:
    prefix = f"{field}->"
    candidates = [
        (score, pair[len(prefix):])
        for pair, score in mapping.pair_scores.items()
        if pair.startswith(prefix)
    ]
    best_score, best_attribute = max(candidates, default=(0.0, None))
    if best_score <= 0:
        best_attribute = None
    value_count, duplicate_count, novel_count = counts
    return {
        "value_count": value_count,
        "share_of_predicted_values": value_count / predicted_value_count if predicted_value_count else 0.0,
        "duplicate_of_mapped_value_count": duplicate_count,
        "novel_value_count": novel_count,
        "best_gold_attribute": best_attribute,
        "best_mapping_f1": best_score,
    }


def _mapping_evidence(
    field: str,
    attribute: str,
    mapping: FieldMapping,
) -> dict[str, object]:
    pair = f"{field}->{attribute}"
    exact_coverage = mapping.pair_exact_coverages[pair]
    return {
        "attribute": attribute,
        "evidence_type": "exact",
        "selection_score": exact_coverage,
        "selection_score_type": _MAPPING_EVIDENCE_SCORE_TYPE,
        "exact_value_coverage": exact_coverage,
        "gold_value_coverage": mapping.pair_gold_coverages[pair],
        "exact_f1": mapping.pair_scores[pair],
    }


def _overcapture_evidence(
    field: str,
    attribute: str,
    mapping: FieldMapping,
) -> dict[str, object]:
    pair = f"{field}->{attribute}"
    exact_coverage = mapping.pair_exact_coverages[pair]
    return {
        "attribute": attribute,
        "evidence_type": "mixed-exact-and-overcapture" if exact_coverage else "containment",
        "classification": "gold-related-overcapture-not-in-exact-scoring",
        "containment_coverage": mapping.pair_coverages[pair],
        "containment_score_type": _OVERCAPTURE_EVIDENCE_SCORE_TYPE,
        "exact_value_coverage": exact_coverage,
        "gold_value_coverage": mapping.pair_gold_coverages[pair],
        "exact_f1": mapping.pair_scores[pair],
    }


def score_roles(records: list[dict], pages: Iterable[BenchmarkPage]) -> dict[str, float | int]:
    pages = list(pages)
    content_tp = content_fn = noise_leaked = predicted_total = 0
    content_complete_without_noise_pages = 0
    for record, page in zip(records, pages, strict=True):
        predicted = _normalized_set(value for values in flatten_record(record).values() for value in values)
        content = _normalized_set((page.roles or {}).get("content", ()))
        noise = _normalized_set((page.roles or {}).get("noise", ()))
        content_tp += len(predicted & content)
        content_fn += len(content - predicted)
        noise_leaked += len(predicted & noise)
        predicted_total += len(predicted)
        content_complete_without_noise_pages += int(content <= predicted and not (predicted & noise))
    content_precision_denominator = max(1, content_tp + noise_leaked)
    return {
        "content_recall": content_tp / max(1, content_tp + content_fn),
        "content_precision_against_noise": content_tp / content_precision_denominator,
        "noise_leakage_rate": noise_leaked / max(1, noise_leaked + content_tp),
        "content_complete_without_noise_rate": (
            content_complete_without_noise_pages / len(pages) if pages else 0.0
        ),
        "content_complete_without_noise_count": content_complete_without_noise_pages,
        "page_count": len(pages),
        "content_precision_denominator": content_tp + noise_leaked,
        "content_tp": content_tp,
        "content_fn": content_fn,
        "noise_leaked": noise_leaked,
        "predicted_value_count": predicted_total,
    }


def precision(tp: int, fp: int, _fn: int) -> float:
    return tp / (tp + fp) if tp + fp else 0.0


def recall(tp: int, _fp: int, fn: int) -> float:
    return tp / (tp + fn) if tp + fn else 0.0


def f1(tp: int, fp: int, fn: int) -> float:
    p = precision(tp, fp, fn)
    r = recall(tp, fp, fn)
    return 2 * p * r / (p + r) if p + r else 0.0


def percentile(values: Iterable[float], fraction: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = max(0, min(len(ordered) - 1, round((len(ordered) - 1) * fraction)))
    return ordered[index]


def normalized_value(value: object) -> str:
    return " ".join(html_lib.unescape(str(value)).casefold().split())


def _mapping_values_related(predicted: str, expected: str) -> bool:
    if predicted == expected:
        return True
    shorter, longer = sorted((predicted, expected), key=len)
    return len(shorter) >= 3 and shorter in longer


def _normalized_set(values: Iterable[object]) -> set[str]:
    return {normalized for value in values if (normalized := normalized_value(value))}


__all__ = [
    "FieldMapping",
    "f1",
    "flatten_record",
    "learn_field_mapping",
    "normalized_value",
    "percentile",
    "score_field_mapping",
    "score_roles",
]
