from __future__ import annotations

import pytest

from site_package_sdk import UrlScoreConflict, UrlStateAccessError

from aichiver.application.learning.review import TopicReviewService

from aichiver.db.enums import TopicPageLabel

from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    SiteAiPackage,
)

from aichiver.integer_limits import SIGNED_INT32_MAX

from aichiver.site_ai.runtime.context.urls import DirectUrls

from aichiver.url_identity import path_digest


def test_human_label_version_fences_a_stale_package_score_writer(
    postgres_session_factory,
) -> None:
    with postgres_session_factory.begin() as setup:
        setup.add(SiteAiPackage(id=0, is_active=True))
        setup.flush()
        setup.add(ApexDomain(id=1, apex_hostname="example.com"))
        setup.flush()
        setup.add(FullDomain(id=1, apex_domain_id=1, subdomain=None))
        setup.flush()
        setup.add(
            GetUrl(
                id=10,
                full_domain_id=1,
                is_https=True,
                path_digest=path_digest("/topic"),
                path="/topic",
            )
        )
        setup.flush()
        setup.add(
            GetUrlState(
                url_id=10,
                score=70,
                topic_score=80,
                uncertainty=20,
                score_version=0,
            )
        )

    class Packages:
        @staticmethod
        def route_for_url(**_kwargs):
            raise AssertionError("score updates must not route package code")

    with (
        postgres_session_factory() as package_db,
        postgres_session_factory() as review_db,
    ):
        urls = DirectUrls(
            package_db,
            packages=Packages(),
            target_context_factory=lambda _identity: object(),
        )
        stale = urls.get_states((10,))[0]
        assert stale.score_version == 0

        TopicReviewService().record_page_label(
            review_db,
            url_id=10,
            label=TopicPageLabel.STRONG,
            reviewer="alice",
            evidence=None,
        )

        with pytest.raises(UrlScoreConflict) as conflict:
            urls.update_scores(
                10,
                expected_score_version=stale.score_version,
                score=1,
                topic_score=2,
                uncertainty=3,
            )
        package_db.rollback()

    assert conflict.value.current.score_version == 1
    with postgres_session_factory() as readback:
        state = readback.get(GetUrlState, 10)
        assert state is not None
        assert (state.score, state.topic_score, state.uncertainty) == (100, 100, 0)
    assert state.score_version == 1


def test_cli_score_reset_fails_atomically_at_version_limit(
    postgres_session_factory,
) -> None:
    with postgres_session_factory.begin() as setup:
        setup.add(SiteAiPackage(id=0, is_active=True))
        setup.flush()
        setup.add(ApexDomain(id=1, apex_hostname="example.com"))
        setup.flush()
        setup.add(FullDomain(id=1, apex_domain_id=1, subdomain=None))
        setup.flush()
        setup.add(
            GetUrl(
                id=10,
                full_domain_id=1,
                is_https=True,
                path_digest=path_digest("/topic"),
                path="/topic",
            )
        )
        setup.flush()
        setup.add(
            GetUrlState(
                url_id=10,
                score=70,
                topic_score=80,
                uncertainty=20,
                score_version=SIGNED_INT32_MAX,
            )
        )

    from aichiver.cli.workflow_commands import _reset_url_states

    with postgres_session_factory() as db:
        with pytest.raises(UrlStateAccessError, match="made no changes"):
            _reset_url_states(db)
        db.rollback()

    with postgres_session_factory() as readback:
        state = readback.get(GetUrlState, 10)
        assert state is not None
        assert (state.score, state.topic_score, state.uncertainty) == (70, 80, 20)
        assert state.score_version == SIGNED_INT32_MAX
