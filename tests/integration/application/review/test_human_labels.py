from __future__ import annotations

import pytest

from sqlalchemy import Engine

from sqlalchemy.orm import sessionmaker

from aichiver.application.review.human_labels import HumanLabelError, HumanLabelService

from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    HumanLabel,
    SiteAiPackage,
)

from aichiver.url_identity import path_digest


@pytest.fixture
def db(postgres_database_engine: Engine):
    Session = sessionmaker(bind=postgres_database_engine, expire_on_commit=False)
    with Session() as session:
        session.add(SiteAiPackage(id=0, is_active=True))
        session.flush()
        session.add(ApexDomain(id=1, apex_hostname="example.com"))
        session.flush()
        session.add(FullDomain(id=1, apex_domain_id=1, subdomain=None))
        session.flush()
        session.add_all(
            [
                GetUrl(
                    id=1,
                    full_domain_id=1,
                    is_https=True,
                    path_digest=path_digest("/one"),
                    path="/one",
                ),
                GetUrl(
                    id=2,
                    full_domain_id=1,
                    is_https=True,
                    path_digest=path_digest("/two"),
                    path="/two",
                ),
            ]
        )
        session.flush()
        session.add_all([GetUrlState(url_id=1), GetUrlState(url_id=2)])
        session.commit()
        yield session


def test_queue_skips_labeled_subjects(db) -> None:
    service = HumanLabelService()
    first = service.queue(
        db,
        kind="link_importance",
        subject_kind="get_url",
        after_id=None,
        limit=10,
    )
    assert [item["id"] for item in first["items"]] == [1, 2]

    service.append(
        db,
        kind="link_importance",
        subject_kind="get_url",
        subject_id=1,
        label="important",
        note=None,
        reviewer="operator",
        evidence={"reason": "navigation"},
    )

    remaining = service.queue(
        db,
        kind="link_importance",
        subject_kind="get_url",
        after_id=None,
        limit=10,
    )
    assert [item["id"] for item in remaining["items"]] == [2]


def test_label_corrections_are_append_only_and_latest_is_stable_across_pages(
    db,
) -> None:
    service = HumanLabelService()
    first = service.append(
        db,
        kind="link_importance",
        subject_kind="get_url",
        subject_id=1,
        label="normal",
        note="first pass",
        reviewer="operator",
        evidence=None,
    )
    second = service.append(
        db,
        kind="link_importance",
        subject_kind="get_url",
        subject_id=1,
        label="important",
        note="corrected",
        reviewer="operator",
        evidence=None,
    )

    page = service.history(
        db,
        kind="link_importance",
        subject_kind="get_url",
        subject_id=1,
        before_id=second["id"],
        limit=1,
    )

    assert page["items"] == [first]
    assert page["latest"] == second
    assert db.query(HumanLabel).count() == 2


def test_label_subject_and_vocabulary_are_validated(db) -> None:
    service = HumanLabelService()
    with pytest.raises(HumanLabelError, match="label must be one of"):
        service.append(
            db,
            kind="link_importance",
            subject_kind="get_url",
            subject_id=1,
            label="excellent",
            note=None,
            reviewer=None,
            evidence=None,
        )
    with pytest.raises(HumanLabelError, match="subject kind"):
        service.queue(
            db,
            kind="link_importance",
            subject_kind="get_capture",
            after_id=None,
            limit=10,
        )
    with pytest.raises(LookupError, match="not found"):
        service.append(
            db,
            kind="link_importance",
            subject_kind="get_url",
            subject_id=3,
            label="normal",
            note=None,
            reviewer=None,
            evidence=None,
        )
