from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from sqlalchemy import Engine
from sqlalchemy.orm import sessionmaker

from webarchiver.api import routes_human_labels
from webarchiver.api.routes_human_labels import (
    _subject_id_from_json,
    _subject_id_from_query,
)
from webarchiver.application import human_labels as human_labels_module
from webarchiver.application.human_labels import HumanLabelError, HumanLabelService
from webarchiver.capture_identity import pack_capture_id
from webarchiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    HumanLabel,
    SiteAiPackage,
)
from webarchiver.replay.capture_lookup import ReplayGraphError, ReplaySelection
from webarchiver.url_identity import path_digest
from webarchiver.time import PROJECT_EPOCH_UTC, unix_seconds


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


def test_capture_review_subject_omits_unpersisted_completion_status() -> None:
    capture_id = pack_capture_id(100, 0, 1)
    capture = SimpleNamespace(
        id=capture_id,
        url_id=3,
        final_url_override=None,
        http_status=200,
    )
    selection = ReplaySelection(
        kind="get",
        capture=capture,
        url=SimpleNamespace(),
        artifact=SimpleNamespace(),
        original_url="https://example.com/page",
        capture_second=unix_seconds(PROJECT_EPOCH_UTC) + 100,
        response_content_type="text/html",
    )

    assert HumanLabelService._subject(
        "get_capture",
        selection,
    ) == {
        "id": str(capture_id),
        "url": "https://example.com/page",
        "http_status": 200,
        "finished_at": unix_seconds(PROJECT_EPOCH_UTC) + 100,
    }


def test_capture_label_inputs_parse_lossless_decimal_strings_only() -> None:
    capture_id = pack_capture_id(2_097_152, 0, 1)

    assert _subject_id_from_json("get_capture", "9007199254740993") == capture_id
    assert _subject_id_from_query("post_capture", "9007199254740993") == capture_id
    with pytest.raises(HumanLabelError, match="decimal string"):
        _subject_id_from_json("get_capture", capture_id)


def test_capture_queue_uses_one_verified_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_id = pack_capture_id(100, 0, 1)
    second_id = pack_capture_id(101, 0, 1)
    labeled_query = MagicMock()
    labeled_query.filter.return_value = labeled_query
    candidate_query = MagicMock()
    candidate_query.options.return_value = candidate_query
    candidate_query.filter.return_value = candidate_query
    candidate_query.order_by.return_value = candidate_query
    candidate_query.limit.return_value = candidate_query
    candidate_query.all.return_value = [
        SimpleNamespace(id=first_id),
        SimpleNamespace(id=second_id),
    ]
    db = MagicMock()
    db.query.side_effect = [labeled_query, candidate_query]
    selections = [
        ReplaySelection(
            kind="get",
            capture=SimpleNamespace(
                id=capture_id,
                final_url_override=None,
                http_status=200,
            ),
            url=SimpleNamespace(),
            artifact=SimpleNamespace(),
            original_url=f"https://example.com/{index}",
            capture_second=unix_seconds(PROJECT_EPOCH_UTC) + 100 + index,
            response_content_type="text/html",
        )
        for index, capture_id in enumerate((first_id, second_id))
    ]
    loader = MagicMock(return_value=selections)
    monkeypatch.setattr(human_labels_module, "capture_selections", loader)

    result = HumanLabelService().queue(
        db,
        kind="capture_quality",
        subject_kind="get_capture",
        after_id=None,
        limit=1,
    )

    assert [item["id"] for item in result["items"]] == [str(first_id)]
    assert result["has_more"] is True
    assert result["next_cursor"] == str(first_id)
    loader.assert_called_once_with(
        db,
        capture_kind="get",
        capture_ids=[first_id, second_id],
    )


def test_capture_subject_with_unsupported_slot_is_a_validation_error() -> None:
    foreign_slot_id = pack_capture_id(100, 1, 1)

    with pytest.raises(HumanLabelError, match="subject_id is invalid"):
        HumanLabelService().append(
            MagicMock(),
            kind="capture_quality",
            subject_kind="get_capture",
            subject_id=foreign_slot_id,
            label="good",
            note=None,
            reviewer=None,
            evidence=None,
        )


def test_capture_queue_rejects_unsupported_cursor_slot_as_400() -> None:
    foreign_slot_id = pack_capture_id(100, 1, 1)

    with pytest.raises(HTTPException) as exc_info:
        routes_human_labels.label_queue(
            kind="capture_quality",
            subject_kind="get_capture",
            after_id=str(foreign_slot_id),
            limit=20,
            db=MagicMock(),
        )

    assert exc_info.value.status_code == 400
    assert "after_id is invalid" in str(exc_info.value.detail)


@pytest.mark.parametrize(
    ("service_method", "invoke"),
    [
        (
            "queue",
            lambda capture_id, db: routes_human_labels.label_queue(
                kind="capture_quality",
                subject_kind="get_capture",
                after_id=None,
                limit=20,
                db=db,
            ),
        ),
        (
            "append",
            lambda capture_id, db: routes_human_labels.append_label(
                {
                    "kind": "capture_quality",
                    "subject_kind": "get_capture",
                    "subject_id": str(capture_id),
                    "label": "good",
                },
                db=db,
            ),
        ),
        (
            "history",
            lambda capture_id, db: routes_human_labels.label_history(
                kind="capture_quality",
                subject_kind="get_capture",
                subject_id=str(capture_id),
                before_id=None,
                limit=50,
                db=db,
            ),
        ),
    ],
)
def test_human_label_capture_graph_failures_map_to_503(
    monkeypatch: pytest.MonkeyPatch,
    service_method: str,
    invoke,
) -> None:
    capture_id = pack_capture_id(100, 0, 1)
    monkeypatch.setattr(
        routes_human_labels.human_label_service,
        service_method,
        MagicMock(side_effect=ReplayGraphError("incomplete Capture graph")),
    )

    with pytest.raises(HTTPException) as exc_info:
        invoke(capture_id, MagicMock())

    assert exc_info.value.status_code == 503
    assert exc_info.value.detail["reason"] == "capture_graph_invalid"
