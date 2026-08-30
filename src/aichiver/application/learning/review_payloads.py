"""Typed payload projections for topic review workflows."""

from __future__ import annotations

import re
import unicodedata

from aichiver.fixed_point import (
    normalize_one_hop_score,
    normalize_url_score,
    normalize_url_uncertainty,
)

HIGH_TOPIC_THRESHOLD = 50
UNCERTAIN_TOPIC_THRESHOLD = 50


def is_reviewable_url(state: object) -> bool:
    return not getattr(state, "suppression_reason", None)


def serialize_review_candidate(
    url: object,
    state: object,
    *,
    original_url: str,
    observed_capture_id: int | None = None,
    page_features: object | None = None,
    page_prediction: object | None = None,
) -> dict[str, object]:
    topic_score = int(getattr(state, "topic_score", 0) or 0)
    uncertainty_score = int(getattr(state, "uncertainty", 0) or 0)
    one_hop_score = getattr(state, "one_hop_score", None)
    evidence = _page_evidence(page_features)
    return {
        "url_id": getattr(url, "id"),
        "url": original_url,
        "observed_capture_id": (
            None if observed_capture_id is None else str(observed_capture_id)
        ),
        "topic_hit_score": topic_score,
        "topic_uncertainty_score": uncertainty_score,
        "priority_score": int(getattr(state, "score", 0) or 0),
        "review_reason": review_reason(topic_score=topic_score, uncertainty_score=uncertainty_score),
        "page_evidence": evidence,
        "evidence_complete": bool(
            page_features is not None
            and getattr(getattr(page_features, "vector", None), "has_sufficient_label_evidence", False)
        ),
        "page_direct_model": _page_prediction(page_prediction),
        "current_projection": {
            "d": normalize_url_score(topic_score),
            "e1": normalize_one_hop_score(
                None if one_hop_score is None else int(one_hop_score)
            ),
            "v": normalize_url_score(int(getattr(state, "score", 0) or 0)),
            "uncertainty": normalize_url_uncertainty(uncertainty_score),
        },
    }


def review_reason(*, topic_score: int, uncertainty_score: int) -> str:
    if topic_score >= HIGH_TOPIC_THRESHOLD:
        return "high-topic"
    if uncertainty_score >= UNCERTAIN_TOPIC_THRESHOLD:
        return "uncertain-topic"
    return "frontier-candidate"


def serialize_training_example(example: object) -> dict[str, object]:
    """Serialize one immutable page-model ``X/Y`` pair.

    The feature payload deliberately has no URL text or mutable frontier
    projection.  It is reconstructed exclusively from the blob stored beside
    the authoritative label.
    """

    features = getattr(example, "features")
    return {
        "label_id": int(getattr(example, "label_id")),
        "url_id": int(getattr(example, "url_id")),
        "label": _wire_value(getattr(example, "label")),
        "target": float(getattr(example, "target")),
        "sample_weight": float(getattr(example, "sample_weight")),
        "source": _wire_value(getattr(example, "source")),
        "features": {
            "schema_version": int(getattr(features, "schema_version")),
            "indices": list(getattr(features, "indices")),
            "readable_char_count": int(
                getattr(features, "readable_char_count")
            ),
            "token_count": int(getattr(features, "token_count")),
            "truncated": bool(getattr(features, "truncated")),
        },
    }


def training_dataset_evaluation_report(examples: list[dict[str, object]]) -> dict[str, object]:
    label_counts: dict[str, int] = {}
    source_counts: dict[str, int] = {}
    feature_count_totals: dict[str, int] = {}
    sample_weight_totals: dict[str, float] = {}
    truncated_count = 0
    for example in examples:
        label = str(example.get("label") or "unknown")
        source = str(example.get("source") or "unknown")
        features = example.get("features")
        if not isinstance(features, dict):
            features = {}
        indices = features.get("indices")
        if not isinstance(indices, list):
            indices = []
        label_counts[label] = label_counts.get(label, 0) + 1
        source_counts[source] = source_counts.get(source, 0) + 1
        feature_count_totals[label] = feature_count_totals.get(label, 0) + len(
            indices
        )
        sample_weight_totals[label] = sample_weight_totals.get(label, 0.0) + float(
            example.get("sample_weight") or 0.0
        )
        truncated_count += int(features.get("truncated") is True)
    return {
        "example_count": len(examples),
        "label_counts": dict(sorted(label_counts.items())),
        "source_counts": dict(sorted(source_counts.items())),
        "average_feature_count_by_label": _averages_by_label(
            feature_count_totals,
            label_counts,
        ),
        "average_sample_weight_by_label": {
            label: round(sample_weight_totals[label] / label_counts[label], 4)
            for label in sorted(label_counts)
        },
        "truncated_example_count": truncated_count,
    }


def serialize_term_candidate(candidate: object) -> dict[str, object]:
    status = getattr(candidate, "status", None)
    return {
        "id": getattr(candidate, "id"),
        "term": getattr(candidate, "term"),
        "status": status.value if hasattr(status, "value") else str(status),
        "evidence": getattr(candidate, "evidence_json", None) or {},
    }


def normalize_term_key(term: str | None) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", term or "")).strip().casefold()


def _averages_by_label(totals: dict[str, int], counts: dict[str, int]) -> dict[str, int]:
    return {label: round(totals[label] / counts[label]) for label in sorted(counts)}


def _wire_value(value: object) -> str:
    enum_value = getattr(value, "value", value)
    if not isinstance(enum_value, str):
        raise TypeError("wire value must be text")
    return enum_value


def _page_evidence(features: object | None) -> dict[str, object] | None:
    if features is None:
        return None
    vector = getattr(features, "vector")
    dom = getattr(features, "dom")
    return {
        "feature_schema_version": int(getattr(vector, "schema_version")),
        "readable_text": str(getattr(features, "readable_text"))[:12_000],
        "readable_text_truncated_for_review": len(
            str(getattr(features, "readable_text"))
        )
        > 12_000,
        "readable_char_count": int(getattr(vector, "readable_char_count")),
        "token_count": int(getattr(vector, "token_count")),
        "feature_count": len(getattr(vector, "indices")),
        "feature_vector_truncated": bool(getattr(vector, "truncated")),
        "keyword_matches": [
            {
                "term": item.term,
                "kind": item.kind,
                "occurrences": item.occurrences,
            }
            for item in getattr(features, "keyword_matches")
        ],
        "dom": {
            "is_probably_readable": bool(getattr(dom, "is_probably_readable")),
            "paragraph_count": int(getattr(dom, "paragraph_count")),
            "content_block_count": int(getattr(dom, "content_block_count")),
            "candidate_content_block_count": int(
                getattr(dom, "candidate_content_block_count")
            ),
            "template_noise_ratio": float(getattr(dom, "template_noise_ratio")),
            "region_counts": dict(getattr(dom, "region_counts")),
            "language": getattr(dom, "language"),
        },
    }


def _page_prediction(prediction: object | None) -> dict[str, object] | None:
    if prediction is None:
        return None
    mean = getattr(prediction, "mean_expected_value", None)
    if mean is None:
        mean = getattr(prediction, "expected_value", None)
    if mean is None:
        return None
    lineage = getattr(prediction, "lineage", None)
    if lineage is None:
        lineage = getattr(prediction, "model_lineage", None)
    return {
        "mean": float(mean),
        "trust": float(getattr(prediction, "trust")),
        "disagreement": _optional_float(
            getattr(prediction, "member_disagreement", None)
        ),
        "confidence": _optional_float(
            getattr(prediction, "model_confidence", None)
        ),
        "evidence_count": _optional_int(
            getattr(prediction, "evidence_count", None)
        ),
        "lineage": None if lineage is None else str(lineage),
        "served_update_counter": _optional_int(
            getattr(prediction, "served_update_counter", None)
        ),
    }


def _optional_float(value: object) -> float | None:
    return None if value is None else float(value)


def _optional_int(value: object) -> int | None:
    return None if value is None else int(value)
