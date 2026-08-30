"""Default page-D observation from successful, substantive HTML content."""

from __future__ import annotations

from aichiver.capture.base import is_html_content_type
from aichiver.learning.topic.features import (
    PAGE_MAX_KEYWORD_CHARS,
    PAGE_MAX_KEYWORDS_PER_KIND,
    extract_page_features,
)
from aichiver.fixed_point import require_unit_interval, unit_to_url_score
from aichiver.page_reward import PageRewardObservation

from ..hooks import HookContractError
from ..learning import KeywordMatcherSnapshot
from ..state import FeatureVector, LearningPrediction, UrlProcessState
from .learning_status import (
    operation_keyword_matcher,
    operation_learning_snapshot,
    operation_predicts,
)


_CHALLENGE_HTML_MARKERS = (
    "/cdn-cgi/challenge-platform/",
    "cf-chl-",
    "g-recaptcha",
    "h-captcha",
    "turnstile-wrapper",
    "attention required! | cloudflare",
)
_CHALLENGE_TEXT_MARKERS = (
    "verify you are human",
    "checking your browser before accessing",
    "enable javascript and cookies to continue",
    "performing security verification",
)


def observe_page_value_hook(
    script: object,
    ctx: object,
    state: UrlProcessState,
) -> UrlProcessState:
    """Resolve D only for one valid content observation.

    Public ``page_reward`` is intentionally authoritative-only because the
    current operation result has no trust field.  A page-model prediction is
    still retained for source-link features, but it is never upgraded to a
    trust-1 direct training target.  Model/resolver unavailability fails open
    to no observation rather than inventing D=0.
    """

    del script
    if type(state) is not UrlProcessState:
        raise TypeError("page-value hook state must be UrlProcessState")
    document = _eligible_html_document(state)
    if document is None:
        return state
    snapshot = operation_learning_snapshot(getattr(ctx, "learning", None))
    if not operation_predicts(snapshot):
        return state
    matcher = operation_keyword_matcher(snapshot)
    approved_terms, negative_terms = _page_keyword_terms(matcher)
    try:
        extraction = extract_page_features(
            document,
            approved_terms=approved_terms,
            negative_terms=negative_terms,
        )
    except Exception:
        return state
    if not extraction.vector.has_sufficient_label_evidence:
        return state

    features = FeatureVector(extraction.vector.indices)
    state.page_features = features
    state.page_prediction = _predict_page(ctx, features)

    urls = getattr(ctx, "urls", None)
    stage = getattr(urls, "stage_page_reward_observation", None)
    if not callable(stage):
        return state
    observation = stage(state.page_prediction)
    if observation is None:
        return state
    if type(observation) is not PageRewardObservation:
        raise HookContractError(
            "page reward staging must return PageRewardObservation or None"
        )
    if observation.authoritative:
        state.page_reward = observation.value
    return state


def source_page_score(state: UrlProcessState) -> int | None:
    """Project authoritative D, then soft prediction, for link features only."""

    if type(state) is not UrlProcessState:
        raise TypeError("state must be UrlProcessState")
    if state.page_reward is not None:
        return unit_to_url_score(_unit_reward(state.page_reward))
    prediction = state.page_prediction
    if type(prediction) is LearningPrediction and prediction.available:
        return unit_to_url_score(float(prediction.expected_value))
    return None


def _eligible_html_document(state: UrlProcessState) -> str | None:
    response = state.response
    if response is None:
        raise HookContractError("page-value requires a response")
    status = response.status_code
    if status is None or not 200 <= status < 300 or status in {204, 205}:
        return None
    if not response.body or not is_html_content_type(response.content_type):
        return None
    document = state.decoded_text
    if state.document is None or document is None or not document.strip():
        return None
    if _looks_like_challenge(document):
        return None
    return document


def _predict_page(ctx: object, features: FeatureVector) -> LearningPrediction:
    learning = getattr(ctx, "learning", None)
    predict = getattr(learning, "predict_page", None)
    if not callable(predict):
        return LearningPrediction.unavailable()
    try:
        returned = predict(features)
    except Exception:
        return LearningPrediction.unavailable()
    return (
        returned
        if type(returned) is LearningPrediction
        else LearningPrediction.unavailable()
    )


def _page_keyword_terms(
    matcher: KeywordMatcherSnapshot | None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if matcher is None:
        return (), ()
    positive = tuple(
        term
        for term in (*matcher.primary_terms, *matcher.approved_terms)
        if len(term) <= PAGE_MAX_KEYWORD_CHARS
    )[:PAGE_MAX_KEYWORDS_PER_KIND]
    negative = tuple(
        term
        for term in matcher.negative_terms
        if len(term) <= PAGE_MAX_KEYWORD_CHARS
    )[:PAGE_MAX_KEYWORDS_PER_KIND]
    return positive, negative


def _looks_like_challenge(document: str) -> bool:
    bounded = document[:65_536].casefold()
    if any(marker in bounded for marker in _CHALLENGE_HTML_MARKERS):
        return True
    if len(bounded) > 16_384:
        return False
    return any(marker in bounded for marker in _CHALLENGE_TEXT_MARKERS)


def _unit_reward(value: object) -> float:
    try:
        return require_unit_interval(value, label="authoritative page reward")
    except (TypeError, ValueError) as exc:
        raise HookContractError(str(exc)) from exc


__all__ = ["observe_page_value_hook", "source_page_score"]
