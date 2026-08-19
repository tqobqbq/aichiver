from __future__ import annotations

import pytest

import sqlalchemy as sa

from sqlalchemy.orm import Session

from site_package_sdk import UrlCandidate, UrlScoreConflict, UrlStateAccessError

from aichiver.db.models import ApexDomain, GetUrlState, SiteAiPackage

from aichiver.integer_limits import SIGNED_INT32_MAX

from aichiver.site_ai.runtime.context.urls import (
    DirectUrls,
    TargetApexIdentity,
)

from aichiver.site_ai.runtime.package_registry import (
    PackageContractError,
    PackageSnapshotError,
)

from aichiver.storage.shared import find_get_url_by_identity, get_or_create_url

from aichiver.url_identity import canonical_wire_url


class _Handler:
    def __init__(self, decision) -> None:
        self._decision = decision

    def can_admit_url(self, url: str):
        return self._decision(url)


class _Registry:
    def __init__(self, decision) -> None:
        self._decision = decision
        self.calls: list[tuple[int, TargetApexIdentity, str]] = []

    def route_for_url(self, *, package_id: int, ctx: object, url: str):
        assert isinstance(ctx, TargetApexIdentity)
        canonical = canonical_wire_url(url)
        self.calls.append((package_id, ctx, canonical))
        return object(), canonical, _Handler(self._decision)


def _direct_urls(
    db: Session,
    *,
    decision=lambda _url: True,
    current_url_id: int | None = None,
) -> tuple[DirectUrls, _Registry]:
    registry = _Registry(decision)
    return (
        DirectUrls(
            db,
            packages=registry,
            target_context_factory=lambda identity: identity,
            current_url_id=current_url_id,
        ),
        registry,
    )


def _seed_default_package(db: Session, *other_ids: int) -> None:
    db.add_all(
        SiteAiPackage(id=package_id, is_active=True) for package_id in (0, *other_ids)
    )
    db.flush()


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
    existing_state.topic_score = 42
    existing_state.uncertainty = 43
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
            UrlCandidate(
                "HTTPS://WWW.EXAMPLE.COM:443/new#source",
                score=11,
                topic_score=12,
                uncertainty=13,
            ),
            UrlCandidate(
                "https://www.example.com/new",
                score=101,
                topic_score=102,
                uncertainty=103,
            ),
            UrlCandidate(
                "https://www.example.com/existing",
                score=1,
                topic_score=2,
                uncertainty=3,
            ),
            UrlCandidate("https://www.example.com/denied"),
            UrlCandidate(
                "https://fresh.invalid/new",
                score=21,
                topic_score=22,
                uncertainty=23,
            ),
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
    assert (
        inserted_state.score,
        inserted_state.topic_score,
        inserted_state.uncertainty,
        inserted_state.score_version,
    ) == (11, 12, 13, 0)
    assert (
        existing_state.score,
        existing_state.topic_score,
        existing_state.uncertainty,
        existing_state.score_version,
    ) == (41, 42, 43, 9)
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
    assert [(call[0], call[1].apex_domain_id) for call in registry.calls] == [
        (7, int(custom_apex.id)),
        (7, int(custom_apex.id)),
        (7, int(custom_apex.id)),
        (0, None),
        (0, None),
    ]


def test_submit_many_rejects_non_boolean_admission_without_creating_identity(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    urls, _registry = _direct_urls(db, decision=lambda _url: 1)

    with pytest.raises(PackageContractError, match="exact bool"):
        urls.submit(UrlCandidate("https://not-created.invalid/path"))

    assert db.scalar(sa.select(sa.func.count(ApexDomain.id))) == 0


@pytest.mark.parametrize(
    ("package_active", "apex_waiting"),
    [(False, False), (True, True)],
)
def test_submit_many_blocks_an_unavailable_target_binding(
    direct_adapter_session: Session,
    *,
    package_active: bool,
    apex_waiting: bool,
) -> None:
    db = direct_adapter_session
    db.add_all(
        (
            SiteAiPackage(id=0, is_active=True),
            SiteAiPackage(id=7, is_active=package_active),
            ApexDomain(
                apex_hostname="updating.example",
                site_ai_package_id=7,
                site_ai_package_waiting=apex_waiting,
            ),
        )
    )
    db.flush()
    urls, registry = _direct_urls(db)

    with pytest.raises(PackageSnapshotError, match="current package is unavailable"):
        urls.submit(UrlCandidate("https://updating.example/page"))

    assert registry.calls == []
    assert find_get_url_by_identity(db, "https://updating.example/page") is None


def test_score_cas_and_suppression_overlay_are_transaction_bound(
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

    updated = urls.update_scores(
        int(current.id),
        expected_score_version=0,
        score=-7,
        topic_score=8,
        uncertainty=9,
    )
    assert (updated.score, updated.topic_score, updated.uncertainty) == (-7, 8, 9)
    assert updated.score_version == 1

    with pytest.raises(UrlScoreConflict) as caught:
        urls.update_scores(
            int(current.id),
            expected_score_version=0,
            score=1,
            topic_score=1,
            uncertainty=1,
        )
    assert caught.value.current == updated
    assert caught.value.expected_score_version == 0

    db.execute(
        sa.update(GetUrlState)
        .where(GetUrlState.url_id == int(current.id))
        .values(score_version=SIGNED_INT32_MAX)
    )
    with pytest.raises(UrlStateAccessError, match="exhausted"):
        urls.update_scores(
            int(current.id),
            expected_score_version=SIGNED_INT32_MAX,
            score=3,
            topic_score=4,
            uncertainty=5,
        )
    assert (
        db.scalar(
            sa.select(GetUrlState.score_version).where(
                GetUrlState.url_id == int(current.id)
            )
        )
        == SIGNED_INT32_MAX
    )

    urls.suppress(int(current.id), "runtime-blacklist")
    assert urls.suppression_change.changed is True
    assert urls.suppression_change.value == "runtime-blacklist"
    assert (
        db.scalar(
            sa.select(GetUrlState.suppression_reason).where(
                GetUrlState.url_id == int(current.id)
            )
        )
        is None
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
    assert urls.suppression_change.changed is True
    assert urls.suppression_change.value is None

    with pytest.raises(UrlStateAccessError, match="does not exist"):
        urls.get_states([SIGNED_INT32_MAX])
    with pytest.raises(UrlStateAccessError, match="PostgreSQL INTEGER"):
        urls.get_states([True])
    with pytest.raises(UrlStateAccessError, match="does not exist"):
        urls.suppress(SIGNED_INT32_MAX, "missing")
