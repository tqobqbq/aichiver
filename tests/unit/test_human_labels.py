from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application.human_labels import HumanLabelError, HumanLabelService
from webarchiver.db.models import Base, GetUrl, HumanLabel


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        session.add_all(
            [
                GetUrl(
                    id=1,
                    full_domain_id=1,
                    scheme_code=1,
                    path="/one",
                    original_url="https://example.com/one",
                ),
                GetUrl(
                    id=2,
                    full_domain_id=1,
                    scheme_code=1,
                    path="/two",
                    original_url="https://example.com/two",
                ),
                GetUrl(
                    id=3,
                    full_domain_id=1,
                    scheme_code=1,
                    path="/deleted",
                    original_url="https://example.com/deleted",
                    is_deleted=True,
                ),
            ]
        )
        session.commit()
        yield session


def test_queue_skips_labeled_and_deleted_subjects(db) -> None:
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


def test_label_corrections_are_append_only_and_latest_is_stable_across_pages(db) -> None:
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
