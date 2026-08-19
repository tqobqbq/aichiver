from __future__ import annotations

from sqlalchemy.orm import Session

from site_package_sdk import UrlCandidate

from aichiver.db.models import SiteAiPackage

from aichiver.site_ai.extensions.blacklist import DirectUrlBlacklist

from aichiver.site_ai.runtime.context.urls import (
    DirectUrls,
    TargetApexIdentity,
)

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


def test_direct_adapters_postgresql_smoke(postgres_session: Session) -> None:
    db = postgres_session
    _seed_default_package(db)
    urls, _registry = _direct_urls(db)

    submitted = urls.submit(
        UrlCandidate(
            "https://postgres.example/path",
            score=3,
            topic_score=4,
            uncertainty=5,
        )
    )
    assert submitted.outcome == "inserted"
    assert submitted.url_id is not None
    state = urls.update_scores(
        submitted.url_id,
        expected_score_version=0,
        score=6,
        topic_score=7,
        uncertainty=8,
    )
    assert state.score_version == 1

    blacklist = DirectUrlBlacklist(db)
    blacklist.add(kind="host", pattern="postgres.example")
    assert blacklist.matches("https://sub.postgres.example/blocked") is True
