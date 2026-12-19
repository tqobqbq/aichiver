"""Typed payload projections for topic review workflows."""

from __future__ import annotations

from aichiver.db.models import GetUrl, GetUrlState
from aichiver.fixed_point import normalize_url_score
from aichiver.learning.topic.features import PageFeatureExtraction
from site_package_sdk import LearningPrediction

HIGH_TOPIC_THRESHOLD = 50


def serialize_review_candidate(
    url: GetUrl,
    state: GetUrlState,
    *,
    original_url: str,
    observed_capture_id: int | None = None,
    page_features: PageFeatureExtraction | None = None,
    page_prediction: LearningPrediction | None = None,
) -> dict[str, object]:
    evidence = _page_evidence(page_features)
    return {
        "url_id": url.id,
        "url": original_url,
        "observed_capture_id": (
            None if observed_capture_id is None else str(observed_capture_id)
        ),
        "review_reason": "high-topic" if state.score >= HIGH_TOPIC_THRESHOLD else "frontier-candidate",
        "page_evidence": evidence,
        "evidence_complete": bool(
            page_features is not None
            and page_features.has_sufficient_label_evidence
        ),
        "page_model": _page_prediction(page_prediction),
        "current_projection": {
            "score": normalize_url_score(state.score),
            "page_percentile": None if state.page_pct is None else state.page_pct / 1000,
            "best_parent_percentile": None if state.best_parent_pct is None else state.best_parent_pct / 1000,
            "admission_propensity": state.admission_propensity / 1000,
        },
    }


def _page_evidence(features: PageFeatureExtraction | None) -> dict[str, object] | None:
    if features is None:
        return None
    dom = features.dom
    # Show the same link and navigation context as the labeler, within the existing preview limit.
    text = features.label_text or features.readable_text
    return {
        "readable_text": text[:12_000],
        "readable_text_truncated_for_review": len(text) > 12_000,
        "readable_char_count": features.readable_char_count,
        "token_count": features.token_count,
        "keyword_score": features.keyword_score,
        "extraction_truncated": features.truncated,
        "keyword_matches": [
            {
                "term": item.term,
                "kind": item.kind,
                "occurrences": item.occurrences,
            }
            for item in features.keyword_matches
        ],
        "dom": {
            "is_probably_readable": dom.is_probably_readable,
            "paragraph_count": dom.paragraph_count,
            "content_block_count": dom.content_block_count,
            "template_noise_ratio": dom.template_noise_ratio,
            "region_counts": dict(dom.region_counts),
            "language": dom.language,
        },
    }


def _page_prediction(prediction: LearningPrediction | None) -> dict[str, object] | None:
    if prediction is None or not prediction.available:
        return None
    return {
        "value": prediction.value,
        "strong": prediction.strong,
        "weak": prediction.weak,
        "discovery": prediction.discovery,
        "expected_value": prediction.expected_value,
        "percentile": prediction.percentile,
        "verify": prediction.verify,
        "acquisition": prediction.acquisition,
        "disagreement": prediction.disagreement,
    }
