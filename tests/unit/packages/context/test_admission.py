from __future__ import annotations

import pytest

from site_package_sdk import DiscoveredLinkReference

from aichiver.db.enums import UrlKind
from aichiver.db.models.frontier import FRONTIER_RANK_T2, FRONTIER_RANK_T3
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.policy import load_topic_learning_policy
from aichiver.packages.context.urls import _Admission, _decide, _Existing, _merge, _tier_name

FRONTIER = load_topic_learning_policy().frontier  # t1 0.995, t3 0.5, prune 0.8, random 0.05
MATCHER = KeywordMatcherSnapshot(version="v", primary_terms=("rosarium",))


def _link(pct, *, url="https://example.com/a", anchor="", kind=UrlKind.PAGE, dependency=False):
    return DiscoveredLinkReference(url, kind=kind, source_percentile=pct, anchor_text=anchor,
                                   presentation_dependency=dependency)


def _decide_page(pct, *, draw=0.99, **link):
    return _decide(FRONTIER, MATCHER, _link(pct, **link), UrlKind.PAGE, lambda: draw)


@pytest.mark.parametrize("pct,reason,rank", [
    (0.999, "percentile", 1),
    (0.995, "percentile", 5),
    (0.9, "percentile", FRONTIER_RANK_T2),
    (0.8, "percentile", FRONTIER_RANK_T2),
])
def test_high_parents_admit_by_percentile_into_their_tier(pct, reason, rank) -> None:
    decision = _decide_page(pct)
    assert (decision.admitted, decision.reason, decision.rank, decision.propensity) == (True, reason, rank, 1000)
    assert decision.parent_pct == round(1000 * pct)


def test_low_parents_admit_by_keyword_then_random_draw_else_prune() -> None:
    assert _decide_page(0.6, anchor="Rosarium chapter list").reason == "keyword"
    assert _decide_page(0.3, url="https://example.com/rosarium/1").rank == FRONTIER_RANK_T3
    random = _decide_page(0.6, draw=0.01)
    assert (random.admitted, random.reason, random.propensity, random.rank) == (True, "random", 50, FRONTIER_RANK_T2)
    pruned = _decide_page(0.6, draw=0.05)
    assert (pruned.admitted, pruned.reason, pruned.parent_pct) == (False, "pruned", 600)


def test_cold_and_disabled_learning_admit_every_page_link() -> None:
    assert _decide_page(None) == _Admission(True, "cold")
    assert _decide(None, None, _link(0.1), UrlKind.PAGE, lambda: 0.99) == _Admission(True, "disabled")
    assert not _decide(None, None, _link(0.1), UrlKind.RESOURCE, lambda: 0.99).admitted


def test_dependencies_and_non_page_kinds_use_their_own_rules() -> None:
    assert _decide_page(0.99, dependency=True).reason == "dependency_page"
    resource = _decide(FRONTIER, MATCHER, _link(0.85, kind=UrlKind.RESOURCE), UrlKind.RESOURCE, lambda: 0)
    assert (resource.admitted, resource.reason) == (True, "non_page")
    attachment = _decide(FRONTIER, MATCHER, _link(0.9, kind=UrlKind.ATTACHMENT), UrlKind.ATTACHMENT, lambda: 0)
    assert (attachment.admitted, attachment.reason) == (False, "non_page_rejected")
    assert not _decide(FRONTIER, MATCHER, _link(None, kind=UrlKind.RESOURCE), UrlKind.RESOURCE, lambda: 0).admitted


def test_merge_only_improves_parent_rank_and_admission() -> None:
    existing = _Existing(1, None, True, 700, FRONTIER_RANK_T2, 50)
    assert _merge(existing, _Admission(False, "pruned", 600)) == {}
    assert _merge(existing, _Admission(False, "pruned", 750)) == {"best_parent_pct": 750}
    assert _merge(existing, _Admission(True, "percentile", 999, 1)) == {
        "best_parent_pct": 999, "frontier_rank": 1, "admission_propensity": 1000,
    }
    rejected = _Existing(1, None, False, None, FRONTIER_RANK_T3, 50)
    assert _merge(rejected, _Admission(True, "random", 600, FRONTIER_RANK_T2, 50)) == {
        "best_parent_pct": 600, "frontier_rank": FRONTIER_RANK_T2, "admitted": True, "admission_propensity": 50,
    }


@pytest.mark.parametrize("before,after,expected", [(None, 0, {"best_parent_pct": 0}), (0, 0, {}), (0, 1, {"best_parent_pct": 1})])
def test_zero_percentile_is_a_stored_observation(before, after, expected):
    current = _Existing(1, None, True, before, FRONTIER_RANK_T2, 50)
    assert _merge(current, _Admission(True, "random", after, FRONTIER_RANK_T2, 50)) == expected
    assert _merge(current, _Admission(True, "keyword", after, FRONTIER_RANK_T2, 1000)) == {
        **expected, "admission_propensity": 1000,
    }


@pytest.mark.parametrize("rank,name", [(0, "tier_t1"), (FRONTIER_RANK_T2, "tier_t2"), (FRONTIER_RANK_T3, "tier_t3")])
def test_tier_names(rank, name) -> None:
    assert _tier_name(rank) == name
