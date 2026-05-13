from __future__ import annotations

from unittest.mock import Mock

from webarchiver.db.enums import TopicPageLabel
from webarchiver.topic_review import TopicReviewService


def test_record_page_label_is_append_only() -> None:
    db = Mock()
    service = TopicReviewService()

    service.record_page_label(
        db,
        url_id=11,
        label=TopicPageLabel.STRONG,
        reviewer="operator",
        evidence={"reason": "canonical alias in title"},
    )

    added = db.add.call_args.args[0]
    assert added.url_id == 11
    assert added.label == TopicPageLabel.STRONG
    assert added.reviewer == "operator"
    assert added.evidence_json == {"reason": "canonical alias in title"}


def test_export_training_example_captures_link_and_label() -> None:
    db = Mock()
    service = TopicReviewService()

    service.export_training_example(
        db,
        url_id=12,
        source_url="https://example.com/post/1",
        target_url="https://other.example.org/topic/maria-sama",
        label="weak",
        features={"anchor_text": "マリみて", "dom_region": "main"},
    )

    added = db.add.call_args.args[0]
    assert added.url_id == 12
    assert added.label == "weak"
    assert added.features_json["anchor_text"] == "マリみて"
