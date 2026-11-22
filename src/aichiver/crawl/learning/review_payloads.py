"""Typed payload projections for topic review workflows."""

from __future__ import annotations

from site_package_sdk import LearningPrediction

from aichiver.db.models import GetUrl, GetUrlState
from aichiver.fixed_point import normalize_url_score
from aichiver.learning.topic.features import PageFeatureExtraction

HIGH_TOPIC_THRESHOLD = 50
HIGH_EPISTEMIC_HUNDREDTHS = 100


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
        "review_reason": review_reason(score=state.score, epistemic=state.epistemic),
        "page_evidence": evidence,
        "evidence_complete": bool(
            page_features is not None
            and page_features.has_sufficient_label_evidence
        ),
        "page_model": _page_prediction(page_prediction),
        "current_projection": {
            "score": normalize_url_score(state.score),
            "epistemic": None if state.epistemic is None else state.epistemic / 100,
            "page_percentile": None if state.page_pct is None else state.page_pct / 1000,
            "best_parent_percentile": None if state.best_parent_pct is None else state.best_parent_pct / 1000,
            "admission_propensity": state.admission_propensity / 1000,
        },
    }


def review_reason(*, score: int, epistemic: int | None) -> str:
    if score >= HIGH_TOPIC_THRESHOLD:
        return "high-topic"
    if epistemic is not None and epistemic >= HIGH_EPISTEMIC_HUNDREDTHS:
        return "uncertain-topic"
    return "frontier-candidate"


def _page_evidence(features: PageFeatureExtraction | None) -> dict[str, object] | None:
    if features is None:
        return None
    dom = features.dom
    return {
        "readable_text": features.readable_text[:12_000],
        "readable_text_truncated_for_review": len(features.readable_text) > 12_000,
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
            "candidate_content_block_count": dom.candidate_content_block_count,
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
        "epistemic": prediction.epistemic,
        "information": prediction.information,
        "percentile": prediction.percentile,
        "verify": prediction.verify,
    }
