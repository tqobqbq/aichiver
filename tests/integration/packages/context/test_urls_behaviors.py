from __future__ import annotations

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from site_package_sdk import (
    DiscoveredLinkReference,
    LearningLineageSnapshot,
    LearningPrediction,
    UrlCandidate,
    UrlScoreConflict,
    UrlStateAccessError,
)

from aichiver.db.enums import UrlKind
from aichiver.db.models import ApexDomain, GetUrlState, SiteAiPackage
from aichiver.db.models.frontier import (
    FRONTIER_RANK_ADMITTED,
    FRONTIER_RANK_EXPLORED,
    FRONTIER_RANK_HOP,
    FRONTIER_RANK_TRUSTED,
)
from aichiver.db.url_persistence import find_get_url_by_identity, get_or_create_url
from aichiver.integer_limits import SIGNED_INT32_MAX
from aichiver.learning.policy import load_topic_learning_policy
from aichiver.packages.context.urls import DirectUrls
from aichiver.url_identity import canonical_wire_url

pytestmark = pytest.mark.integration

FRONTIER = load_topic_learning_policy().frontier


class _Registry:
    def __init__(self, decision) -> None:
        self._decision = decision
        self.calls: list[tuple[int, str]] = []

    def can_admit_many(self, *, package_id: int, urls: list[str]) -> list[object]:
        decisions = []
        for url in urls:
            canonical = canonical_wire_url(url)
            self.calls.append((package_id, canonical))
            decisions.append(self._decision(canonical))
        return decisions


class _Learning:
    def __init__(self, frontier=FRONTIER) -> None:
        self.frontier = frontier

    def status_lineage(self) -> LearningLineageSnapshot:
        return LearningLineageSnapshot(frontier=self.frontier)


class _Draw:
    def __init__(self, value: float) -> None:
        self.value = value

    def random(self) -> float:
        return self.value


def _direct_urls(
    db: Session,
    *,
    decision=lambda _url: True,
    learning: object | None = None,
    current_url_id: int | None = None,
    draw: float = 0.99,
) -> tuple[DirectUrls, _Registry]:
    registry = _Registry(decision)
    return (
        DirectUrls(
            db, packages=registry, learning=_Learning(None) if learning is None else learning,
            current_url_id=current_url_id, rng=_Draw(draw),
        ),
        registry,
    )


def _seed_default_package(db: Session, *other_ids: int) -> None:
    db.add_all(
        SiteAiPackage(
            id=package_id,
            current_commit_oid=None if package_id == 0 else "c" * 40,
        )
        for package_id in (0, *other_ids)
    )
    db.flush()


def _state(db: Session, url: str) -> GetUrlState | None:
    row = find_get_url_by_identity(db, url)
    return None if row is None else db.get(GetUrlState, int(row.id))


def test_submit_many_uses_target_admission_and_first_canonical_item(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db, 7)
    custom_apex = ApexDomain(
        apex_hostname="example.com",
        site_ai_package_id=7,
    )
    db.add(custom_apex)
    db.flush()

    existing = get_or_create_url(db, "https://www.example.com/existing")
    existing_state = db.get(GetUrlState, int(existing.id))
    assert existing_state is not None
    existing_state.score = 41
    existing_state.score_version = 9
    denied_existing = get_or_create_url(db, "https://www.example.com/denied")
    db.flush()

    urls, registry = _direct_urls(
        db,
        decision=lambda url: (
            "reject.invalid" not in url and not url.endswith("/denied")
        ),
    )
    results = urls.submit_many(
        [
            UrlCandidate("HTTPS://WWW.EXAMPLE.COM:443/new#source", score=11),
            UrlCandidate("https://www.example.com/new", score=101),
            UrlCandidate("https://www.example.com/existing", score=1),
            UrlCandidate("https://www.example.com/denied"),
            UrlCandidate("https://fresh.invalid/new", score=21),
            UrlCandidate("https://fresh.invalid/new#again"),
            UrlCandidate("https://reject.invalid/no"),
            UrlCandidate("https://reject.invalid/no#again"),
        ]
    )

    assert [result.outcome for result in results] == [
        "inserted",
        "duplicate",
        "existing",
        "rejected",
        "inserted",
        "duplicate",
        "rejected",
        "duplicate",
    ]
    assert results[1].duplicate_of == 0
    assert results[1].url_id == results[0].url_id
    assert results[5].duplicate_of == 4
    assert results[5].url_id == results[4].url_id
    assert results[7].duplicate_of == 6
    assert results[6].url_id is None
    assert results[7].url_id is None

    inserted = find_get_url_by_identity(db, "https://www.example.com/new")
    assert inserted is not None
    inserted_state = db.get(GetUrlState, int(inserted.id))
    assert inserted_state is not None
    assert (inserted_state.score, inserted_state.score_version) == (11, 0)
    # Explicit submissions queue behind links of trusted and admitted pages.
    assert (inserted_state.frontier_rank, inserted_state.best_parent_pct) == (FRONTIER_RANK_HOP, None)
    assert (existing_state.score, existing_state.score_version) == (41, 9)
    assert (
        find_get_url_by_identity(db, "https://www.example.com/denied")
        is denied_existing
    )
    denied_state = db.get(GetUrlState, int(denied_existing.id))
    assert denied_state is not None
    assert denied_state.suppression_reason is None

    assert (
        db.scalar(
            sa.select(ApexDomain).where(ApexDomain.apex_hostname == "fresh.invalid")
        )
        is not None
    )
    assert (
        db.scalar(
            sa.select(ApexDomain).where(ApexDomain.apex_hostname == "reject.invalid")
        )
        is None
    )
    # Each target package decides its own URLs; unknown apexes go to Package 0.
    assert [package_id for package_id, _url in registry.calls] == [7, 7, 7, 0, 0]


@pytest.mark.parametrize(
    ("package_active", "apex_waiting"),
    [(False, False), (True, True)],
)
def test_submit_many_keeps_discovery_when_target_is_waiting_or_modifying(
    direct_adapter_session: Session,
    *,
    package_active: bool,
    apex_waiting: bool,
) -> None:
    db = direct_adapter_session
    db.add_all(
        (
            SiteAiPackage(id=0),
            SiteAiPackage(
                id=7,
                current_commit_oid="c" * 40 if package_active else None,
            ),
        )
    )
    db.flush()
    db.add(
        ApexDomain(
            apex_hostname="updating.example",
            site_ai_package_id=7,
        )
    )
    db.flush()
    from tests.helpers.routing import binding
    from sqlalchemy import select
    if apex_waiting:
        binding(db, db.scalar(select(ApexDomain.id).where(ApexDomain.apex_hostname == "updating.example")))
    urls, registry = _direct_urls(db)

    urls.submit(UrlCandidate("https://updating.example/page"))

    assert registry.calls == ([(7, "https://updating.example/page")] if package_active else [])
    assert find_get_url_by_identity(db, "https://updating.example/page") is not None


def test_blacklisted_link_is_rejected_even_when_target_script_is_waiting(direct_adapter_session):
    from aichiver.db.models import ApexBlacklistEntry
    from aichiver.packages.context.packages import DirectPackages
    db = direct_adapter_session
    _seed_default_package(db)
    db.add(ApexDomain(id=101, apex_hostname='blocked.com'))
    db.flush()
    db.add(ApexBlacklistEntry(apex_domain_id=101))
    db.flush()
    urls, registry = _direct_urls(db)
    result = urls.submit(UrlCandidate('https://sub.blocked.com/page'))
    assert result.outcome == 'rejected'
    assert registry.calls == []
    assert not DirectPackages(db, admission=registry).can_admit_url('https://sub.blocked.com/page')
    assert find_get_url_by_identity(db, 'https://sub.blocked.com/page') is None
    allowed = urls.submit(UrlCandidate('https://allowed.com/page'))
    assert allowed.outcome == 'inserted'


def test_score_cas_and_suppression_share_the_package_transaction(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    current = get_or_create_url(db, "https://example.com/current")
    other = get_or_create_url(db, "https://example.com/other")
    db.flush()

    urls, _registry = _direct_urls(db, current_url_id=int(current.id))
    states = urls.get_states([int(current.id), int(current.id)])
    assert states[0] == states[1]
    assert states[0].score_version == 0

    updated = urls.update_scores(int(current.id), expected_score_version=0, score=-7)
    assert (updated.score, updated.score_version) == (-7, 1)

    with pytest.raises(UrlScoreConflict) as caught:
        urls.update_scores(int(current.id), expected_score_version=0, score=1)
    assert caught.value.current == updated
    assert caught.value.expected_score_version == 0

    assert urls.update_scores(int(current.id), expected_score_version=1, score=10).score_version == 2

    urls.suppress(int(current.id), "runtime-blacklist")
    assert (
        db.scalar(
            sa.select(GetUrlState.suppression_reason).where(
                GetUrlState.url_id == int(current.id)
            )
        )
        == "runtime-blacklist"
    )

    urls.suppress(int(other.id), "other-policy")
    assert (
        db.scalar(
            sa.select(GetUrlState.suppression_reason).where(
                GetUrlState.url_id == int(other.id)
            )
        )
        == "other-policy"
    )
    urls.unsuppress(int(current.id))
    assert (
        db.scalar(
            sa.select(GetUrlState.suppression_reason).where(
                GetUrlState.url_id == int(current.id)
            )
        )
        is None
    )

    with pytest.raises(UrlStateAccessError, match="does not exist"):
        urls.get_states([SIGNED_INT32_MAX])
    with pytest.raises(UrlStateAccessError, match="does not exist"):
        urls.suppress(SIGNED_INT32_MAX, "missing")


def _link(url: str, value: float | None, percentile: float | None = None, **fields) -> DiscoveredLinkReference:
    return DiscoveredLinkReference(url, source=LearningPrediction(value, percentile), **fields)


def test_discovery_prunes_ordinary_parents_and_only_improves_rank_and_parent(direct_adapter_session: Session) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    url = "https://example.com/child"
    urls, _registry = _direct_urls(db, learning=_Learning())

    def discover(value: float, percentile: float) -> str:
        return urls.submit_discovered((_link(url, value, percentile),)).submissions[0].outcome

    assert discover(0.01, 0.9) == "rejected"
    assert _state(db, url) is None
    assert discover(0.01, 0.998) == "inserted"
    state = _state(db, url)
    assert (state.admitted, state.frontier_rank, state.best_parent_pct, state.admission_propensity) == (
        True, FRONTIER_RANK_ADMITTED, 998, 1000,
    )
    assert discover(0.5, 0.999) == "existing"
    db.refresh(state)
    assert (state.frontier_rank, state.best_parent_pct) == (FRONTIER_RANK_TRUSTED, 999)
    assert discover(0.01, 0.9) == "existing"
    db.refresh(state)
    assert (state.frontier_rank, state.best_parent_pct) == (FRONTIER_RANK_TRUSTED, 999)
    assert urls.take_frontier_counts() == {"pruned": 2, "percentile": 1, "trusted": 1}


def test_link_admission_uses_direct_probability_without_discovery_or_strength(direct_adapter_session: Session) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    urls, _ = _direct_urls(db, learning=_Learning())
    target = "https://example.com/child"
    low = LearningPrediction(FRONTIER.trust_value / 2, 0.1, strong=0.0, discovery=1.0)
    assert urls.submit_discovered((DiscoveredLinkReference(target, source=low),)).submissions[0].outcome == "rejected"
    trusted = LearningPrediction(FRONTIER.trust_value, 0.1, strong=0.0, discovery=0.0)
    assert trusted.expected_value < FRONTIER.trust_value
    assert urls.submit_discovered((DiscoveredLinkReference(target, source=trusted),)).submissions[0].outcome == "inserted"
    assert _state(db, target).frontier_rank == FRONTIER_RANK_TRUSTED


def test_links_of_a_page_linked_from_a_trusted_page_get_one_free_hop(direct_adapter_session: Session) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    trusted, _registry = _direct_urls(db, learning=_Learning())
    trusted.submit_discovered((_link("https://example.com/hub", 0.5, 0.9),))
    hub = _state(db, "https://example.com/hub")
    assert hub.frontier_rank == FRONTIER_RANK_TRUSTED
    # The hub itself is ordinary, yet a trusted page linked to it: its links pass once.
    urls, _registry = _direct_urls(db, learning=_Learning(), current_url_id=hub.url_id)
    urls.submit_discovered((_link("https://example.com/leaf", 0.01, 0.3),))
    leaf = _state(db, "https://example.com/leaf")
    assert (leaf.admitted, leaf.frontier_rank, leaf.best_parent_pct, leaf.admission_propensity) == (
        True, FRONTIER_RANK_HOP, 300, 1000,
    )
    assert urls.take_frontier_counts() == {"hop": 1}
    # The hop does not chain: the leaf's own ordinary links are pruned.
    beyond, _registry = _direct_urls(db, learning=_Learning(), current_url_id=leaf.url_id)
    assert beyond.submit_discovered((_link("https://example.com/far", 0.01, 0.3),)).submissions[0].outcome == "rejected"


def test_random_admission_is_revised_to_full_propensity_by_a_better_parent(direct_adapter_session: Session) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    url = "https://example.com/lucky"
    lucky, _registry = _direct_urls(db, learning=_Learning(), draw=0.0)
    lucky.submit_discovered((_link(url, 0.01, 0.3),))
    state = _state(db, url)
    assert (state.admitted, state.frontier_rank, state.best_parent_pct, state.admission_propensity) == (
        True, FRONTIER_RANK_EXPLORED, 300, 10,
    )
    urls, _registry = _direct_urls(db, learning=_Learning())
    urls.submit_discovered((_link(url, 0.01, 0.999),))
    db.refresh(state)
    assert (state.frontier_rank, state.best_parent_pct, state.admission_propensity) == (
        FRONTIER_RANK_ADMITTED, 999, 1000,
    )


def test_a_known_non_page_response_uses_its_own_bar(direct_adapter_session: Session) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    image = get_or_create_url(db, "https://example.com/image")
    state = db.get(GetUrlState, int(image.id))
    state.response_kind, state.admitted = UrlKind.ATTACHMENT, False
    db.flush()
    urls, _registry = _direct_urls(db, learning=_Learning())
    urls.submit_discovered((_link("https://example.com/image", 0.5, 0.9),))
    db.refresh(state)
    assert (state.admitted, state.best_parent_pct) == (False, 900)  # trusted, yet below the attachment bar
    urls.submit_discovered((_link("https://example.com/image", 0.01, 0.97),))
    db.refresh(state)
    assert (state.admitted, state.best_parent_pct) == (False, 970)  # high percentile, untrusted parent
    urls.submit_discovered((_link("https://example.com/image", 0.5, 0.97),))
    db.refresh(state)
    assert (state.admitted, state.best_parent_pct) == (True, 970)
    assert urls.take_frontier_counts() == {"non_page_rejected": 2, "non_page": 1}


def test_disabled_learning_admits_page_links_without_parent_evidence(direct_adapter_session: Session) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    urls, _registry = _direct_urls(db)
    result = urls.submit_discovered((
        _link("https://example.com/a", 0.01, 0.1),
        _link("https://example.com/b.css", 0.9, 0.99, kind=UrlKind.RESOURCE),
    ))
    assert [item.outcome for item in result.submissions] == ["inserted", "rejected"]
    state = _state(db, "https://example.com/a")
    assert (state.admitted, state.best_parent_pct, state.frontier_rank) == (True, None, FRONTIER_RANK_HOP)
    assert urls.take_frontier_counts() == {"disabled": 2}
