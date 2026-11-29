from __future__ import annotations

import pytest

from site_package_sdk import DiscoveredLinkReference, LearningPrediction

from aichiver.db.enums import UrlKind
from aichiver.db.models.frontier import (
    FRONTIER_RANK_ADMITTED, FRONTIER_RANK_EXPLORED, FRONTIER_RANK_HOP, FRONTIER_RANK_TRUSTED,
)
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.policy import load_topic_learning_policy
from aichiver.packages.context.urls import _Admission, _decide, _Existing, _merge

FRONTIER = load_topic_learning_policy().frontier  # admit 0.998, trust 0.10, exploration 0.01
MATCHER = KeywordMatcherSnapshot(version="v", primary_terms=("rosarium",))
UNSCORED = LearningPrediction.unavailable()


def _link(source, *, url="https://example.com/a", anchor="", kind=UrlKind.PAGE, dependency=False):
    if not isinstance(source, LearningPrediction):
        source = LearningPrediction(0.01, source)
    return DiscoveredLinkReference(url, kind=kind, source=source, anchor_text=anchor, presentation_dependency=dependency)


def _decide_page(source, *, hop=False, draw=0.99, **link):
    return _decide(FRONTIER, MATCHER, _link(source, **link), UrlKind.PAGE, hop, lambda: draw)


@pytest.mark.parametrize("source,reason,rank", [
    (LearningPrediction(0.10, 0.9), "trusted", FRONTIER_RANK_TRUSTED),
    (LearningPrediction(0.9, 1.0), "trusted", FRONTIER_RANK_TRUSTED),
    (LearningPrediction(0.09, 0.998), "percentile", FRONTIER_RANK_ADMITTED),
    (LearningPrediction(0.001, 1.0), "percentile", FRONTIER_RANK_ADMITTED),
])
def test_trusted_and_top_ranked_pages_pass_their_links(source, reason, rank) -> None:
    decision = _decide_page(source, hop=True, anchor="Rosarium")
    assert (decision.admitted, decision.reason, decision.rank, decision.propensity) == (True, reason, rank, 1000)
    assert decision.parent_pct == round(1000 * source.percentile)


def test_other_pages_admit_by_keyword_then_free_hop_then_exploration_else_prune() -> None:
    keyword = _decide_page(0.6, hop=True, anchor="Rosarium chapter list")
    assert (keyword.reason, keyword.rank) == ("keyword", FRONTIER_RANK_ADMITTED)
    assert _decide_page(0.3, url="https://example.com/rosarium/1").reason == "keyword"
    hop = _decide_page(0.6, hop=True, draw=0.0)
    assert (hop.admitted, hop.reason, hop.rank, hop.propensity) == (True, "hop", FRONTIER_RANK_HOP, 1000)
    explored = _decide_page(0.6, draw=0.009)
    assert (explored.admitted, explored.reason, explored.propensity, explored.rank) == (
        True, "random", 10, FRONTIER_RANK_EXPLORED)
    pruned = _decide_page(0.997, draw=0.01)
    assert (pruned.admitted, pruned.reason, pruned.parent_pct) == (False, "pruned", 997)


def test_unscored_pages_pass_links_only_by_keyword_hop_or_exploration() -> None:
    assert _decide_page(UNSCORED) == _Admission(False, "pruned")
    assert _decide_page(UNSCORED, hop=True) == _Admission(True, "hop")
    assert _decide_page(UNSCORED, anchor="rosarium").reason == "keyword"
    assert _decide_page(UNSCORED, draw=0.0).reason == "random"


def test_disabled_learning_admits_every_page_link() -> None:
    assert _decide(None, None, _link(0.1), UrlKind.PAGE, False, lambda: 0.99) == _Admission(True, "disabled")
    assert not _decide(None, None, _link(0.1), UrlKind.RESOURCE, False, lambda: 0.99).admitted


def test_dependencies_and_non_page_kinds_use_their_own_rules() -> None:
    assert _decide_page(LearningPrediction(0.9, 1.0), dependency=True).reason == "dependency_page"

    def decide(source, kind):
        return _decide(FRONTIER, MATCHER, _link(source, kind=kind), kind, True, lambda: 0)

    # Low-value pages must not flood non_page resources/attachments even at high cold-start percentiles.
    assert decide(0.995, UrlKind.RESOURCE) == _Admission(False, "non_page_rejected", 995, FRONTIER_RANK_HOP)
    assert decide(0.999, UrlKind.ATTACHMENT) == _Admission(False, "non_page_rejected", 999, FRONTIER_RANK_ADMITTED)
    resource = decide(LearningPrediction(0.15, 0.85), UrlKind.RESOURCE)
    assert (resource.admitted, resource.reason, resource.rank) == (True, "non_page", FRONTIER_RANK_TRUSTED)
    assert decide(LearningPrediction(0.5, 0.999), UrlKind.RESOURCE).rank == FRONTIER_RANK_TRUSTED
    assert decide(LearningPrediction(0.2, 0.96), UrlKind.ATTACHMENT) == _Admission(True, "non_page", 960, FRONTIER_RANK_TRUSTED)
    attachment = decide(LearningPrediction(0.2, 0.9), UrlKind.ATTACHMENT)
    assert (attachment.admitted, attachment.reason) == (False, "non_page_rejected")
    assert not decide(UNSCORED, UrlKind.RESOURCE).admitted


def test_merge_only_improves_parent_rank_and_admission() -> None:
    existing = _Existing(1, None, True, 700, FRONTIER_RANK_HOP, 10)
    assert _merge(existing, _Admission(False, "pruned", 600)) == {}
    assert _merge(existing, _Admission(False, "pruned", 750)) == {"best_parent_pct": 750}
    assert _merge(existing, _Admission(True, "trusted", 999, FRONTIER_RANK_TRUSTED)) == {
        "best_parent_pct": 999, "frontier_rank": FRONTIER_RANK_TRUSTED, "admission_propensity": 1000,
    }
    rejected = _Existing(1, None, False, None, FRONTIER_RANK_EXPLORED, 10)
    assert _merge(rejected, _Admission(True, "random", 600, FRONTIER_RANK_EXPLORED, 10)) == {
        "best_parent_pct": 600, "admitted": True, "admission_propensity": 10,
    }


@pytest.mark.parametrize("before,after,expected", [(None, 0, {"best_parent_pct": 0}), (0, 0, {}), (0, 1, {"best_parent_pct": 1})])
def test_zero_percentile_is_a_stored_observation(before, after, expected):
    current = _Existing(1, None, True, before, FRONTIER_RANK_ADMITTED, 10)
    assert _merge(current, _Admission(True, "random", after, FRONTIER_RANK_EXPLORED, 10)) == expected
    assert _merge(current, _Admission(True, "keyword", after, FRONTIER_RANK_ADMITTED, 1000)) == {
        **expected, "admission_propensity": 1000,
    }
