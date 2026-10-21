"""Default page-D observation from successful, substantive HTML content."""

from __future__ import annotations

from aichiver.capture.base import is_html_content_type
from aichiver.extract.document_text import looks_like_challenge
from aichiver.learning.topic.features import extract_vocabulary_page_features
from aichiver.fixed_point import unit_to_url_score

from site_package_sdk.state import FeatureVector, LearningPrediction, UrlProcessState
from .learning_status import (
    operation_keyword_matcher,
    operation_learning_snapshot,
    operation_predicts,
)


def observe_page_value(
    context: object,
    state: UrlProcessState,
) -> UrlProcessState:
    """Resolve D only for one valid content observation.

    Public ``page_reward`` is intentionally authoritative-only because the
    current operation result has no trust field.  A page-model prediction is
    still retained for source-link features, but it is never upgraded to a
    trust-1 direct training target.  Model/resolver unavailability fails open
    to no observation rather than inventing D=0.
    """

    snapshot = operation_learning_snapshot(context.learning)
    if not operation_predicts(snapshot):
        return state
    document = _eligible_html_document(state)
    if document is None:
        return state
    try:
        extraction = extract_vocabulary_page_features(
            document, operation_keyword_matcher(snapshot),
        )
    except Exception:
        return state
    state.page_extraction = extraction
    if not extraction.vector.has_sufficient_label_evidence:
        return state

    features = FeatureVector(extraction.vector.indices)
    state.page_features = features
    state.page_prediction = _predict_page(context.learning, features)

    observation = context.stages.call("urls.stage_page_reward_observation",
                                    lambda: context.urls.stage_page_reward_observation(state.page_prediction))
    if observation is not None and observation.authoritative:
        state.page_reward = observation.value
    return state


def source_page_score(state: UrlProcessState) -> int | None:
    """Project authoritative D, then soft prediction, for link features only."""

    if state.page_reward is not None:
        return unit_to_url_score(state.page_reward)
    prediction = state.page_prediction
    if prediction is not None and prediction.available:
        return unit_to_url_score(prediction.expected_value)
    return None


def _eligible_html_document(state: UrlProcessState) -> str | None:
    response = state.response
    assert response is not None
    status = response.status_code
    if status is None or not 200 <= status < 300 or status in {204, 205}:
        return None
    if not response.body or not is_html_content_type(response.content_type):
        return None
    document = state.decoded_text
    if state.document is None or document is None or not document.strip():
        return None
    if looks_like_challenge(document):
        return None
    return document


def _predict_page(learning, features: FeatureVector) -> LearningPrediction:
    try:
        return learning.predict_page(features)
    except Exception:
        return LearningPrediction.unavailable()


__all__ = ["observe_page_value", "source_page_score"]
