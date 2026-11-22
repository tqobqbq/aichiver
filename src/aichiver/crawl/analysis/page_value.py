"""Default page-model observation of a successful, substantive HTML page."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
import logging
from typing import TYPE_CHECKING

from selectolax.parser import HTMLParser

from aichiver.extract.document_text import looks_like_challenge
from aichiver.learning.topic.features import PageFeatureExtraction, extract_vocabulary_page_features
from site_package_sdk.state import LearningPrediction

if TYPE_CHECKING:
    from aichiver.packages.context.base import DirectOperationContext
    from site_package_sdk.learning import KeywordMatcherSnapshot
    from site_package_sdk.state import FetchedResponse

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PageObservation:
    """A fetched page's extraction and its own served prediction."""

    extraction: PageFeatureExtraction
    prediction: LearningPrediction


def observe_page_value(
    context: DirectOperationContext, response: FetchedResponse, document: str,
    matcher: KeywordMatcherSnapshot | None, *, tree: HTMLParser, observe=nullcontext,
) -> PageObservation | None:
    """Score the page, stage the estimate on its URL and return it for its links."""
    status = response.status_code
    if status is None or not 200 <= status < 300 or status in {204, 205}:
        return None
    if not document.strip() or looks_like_challenge(document):
        return None
    try:
        with observe("page_features"):
            extraction = extract_vocabulary_page_features(document, matcher, tree=tree)
    except Exception:
        _LOG.exception("Page feature extraction failed; continuing without a learning observation")
        return None
    with observe("page_prediction"):
        prediction = context.learning.observe_page(extraction)
    if prediction.available:
        with observe("page_staging"):
            context.stages.call("urls.stage_page_prediction",
                                lambda: context.urls.stage_page_prediction(prediction))
    return PageObservation(extraction, prediction)


__all__ = ["PageObservation", "observe_page_value"]
