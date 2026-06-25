from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from webarchiver.application.topic_frontier_learning import TopicFrontierLearningService
from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import FrontierAttempt, TopicPageLabelRecord


def test_build_profile_derives_ranking_reward_and_candidate_action_rows() -> None:
    older_label = _label(1, url_id=10, label=TopicPageLabel.IRRELEVANT, created_at=_dt(0))
    latest_label = _label(2, url_id=10, label=TopicPageLabel.STRONG, created_at=_dt(1))
    attempt = _attempt(
        7,
        url_id=10,
        status="captured",
        result_json={
            "saved_information_summary": {"saved_record_count": 2, "structured_field_count": 1},
            "frontier_decision_audit": {
                "decision_kind": "runtime_queue_run_next",
                "status": "captured",
                "reason": "selected",
                "selected_url_id": 10,
                "selected_status": "queued",
                "decision_json": {
                    "selected": {
                        "url_id": 10,
                        "topic_hit_score": 82,
                        "topic_uncertainty_score": 72,
                        "suggested_priority": 91,
                    },
                    "candidate_snapshot": {
                        "profile": "compact-frontier-candidate-snapshot-v1",
                        "items": [
                            _candidate(10, frontier_id=100, status="queued", topic_score=82, uncertainty=72),
                            _candidate(11, frontier_id=101, status="blocked", topic_score=18, uncertainty=20),
                        ],
                    },
                    "logged_bandit_feedback": {
                        "behavior_policy_id": "frontier-best-first-v4",
                        "action_probability": 1.0,
                        "candidate_set_hash_prefix": "abc123ef",
                        "candidate_action_count": 2,
                    },
                    "action_probability": 1.0,
                    "selection_probability": 1.0,
                    "behavior_policy_id": "frontier-best-first-v4",
                },
                "counts_json": {},
                "result_json": {"status": "captured"},
            },
        },
    )
    db = _Db(
        {
            (FrontierAttempt,): [attempt],
            (TopicPageLabelRecord,): [latest_label, older_label],
        }
    )

    result = TopicFrontierLearningService().build_profile(db, limit=10)

    assert result["profile"] == "topic-frontier-learning-profile-v1"
    assert result["decision_count"] == 1
    assert result["ranking_row_count"] == 1
    assert result["reward_row_count"] == 1
    assert result["candidate_action_row_count"] == 2
    assert result["ranking_rows"] == [
        {
            "profile": "metarank-inspired-frontier-compact-ranking-row-v1",
            "decision_id": 7,
            "decision_day": "2026-01-01",
            "decision_kind": "runtime_queue_run_next",
            "selected_url_id": 10,
            "selected_status": "candidate_selectable",
            "behavior_policy_id": "frontier-best-first-v4",
            "action_probability_present": True,
            "candidate_set_hash_prefix": "abc123ef",
            "candidate_action_count": 2,
            "selection_mode": "uncertainty_exploration",
            "topic_score_bucket": "80-100",
            "topic_score_observed": True,
            "uncertainty_bucket": "50-74",
            "uncertainty_observed": True,
            "suggested_priority_bucket": "80-plus",
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
        }
    ]
    assert result["reward_rows"] == [
        {
            "profile": "feast-inspired-frontier-compact-reward-row-v1",
            "decision_id": 7,
            "selected_url_id": 10,
            "attempt_id": 7,
            "topic_label_id": 2,
            "logged_feedback_ready": True,
            "behavior_policy_id": "frontier-best-first-v4",
            "action_probability_present": True,
            "topic_label_bucket": "topic_strong",
            "capture_success_bucket": "capture_success",
            "saved_information_bucket": "saved_information_present",
            "reward_bucket": "positive_topic_reward",
            "reward_observed": True,
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
        }
    ]
    assert result["candidate_action_rows"][0] == {
        "profile": "open-bandit-metarank-inspired-frontier-compact-candidate-action-row-v1",
        "decision_id": 7,
        "selected_url_id": 10,
        "candidate_url_id": 10,
        "candidate_frontier_id": 100,
        "candidate_rank": 1,
        "candidate_status": "candidate_selectable",
        "selected": True,
        "candidate_set_hash_prefix": "abc123ef",
        "behavior_policy_id": "frontier-best-first-v4",
        "action_probability_present": True,
        "topic_score_bucket": "80-100",
        "uncertainty_bucket": "50-74",
        "suggested_priority_bucket": "80-plus",
        "suppression_bucket": "not_suppressed",
        "raw_url_persisted": False,
        "raw_page_text_persisted": False,
        "raw_branch_scope_key_persisted": False,
    }
    assert result["candidate_action_rows"][1]["selected"] is False
    assert result["candidate_action_rows"][1]["candidate_status"] == "candidate_blocked"
    assert "https://" not in str(result)
    assert db.queries == [(FrontierAttempt,), (TopicPageLabelRecord,)]


def test_build_profile_reports_missing_reward_without_selected_url() -> None:
    attempt = _attempt(
        8,
        url_id=20,
        status="failed",
        result_json={
            "frontier_decision_audit": {
                "decision_kind": "runtime_queue_run_next",
                "status": "failed",
                "decision_json": {},
                "counts_json": {},
                "result_json": {},
            },
        },
    )
    db = _Db({(FrontierAttempt,): [attempt]})

    result = TopicFrontierLearningService().build_profile(db)

    assert result["decision_count"] == 1
    assert result["ranking_rows"][0]["selected_url_id"] == 20
    assert result["reward_row_count"] == 1
    assert result["reward_rows"][0]["capture_success_bucket"] == "capture_unsuccessful"
    assert result["reward_rows"][0]["reward_bucket"] == "negative_capture_reward"
    assert db.queries == [(FrontierAttempt,), (TopicPageLabelRecord,)]


def test_build_profile_rejects_invalid_limit() -> None:
    with pytest.raises(ValueError, match="limit must be >= 1"):
        TopicFrontierLearningService().build_profile(_Db({}), limit=0)


def _attempt(attempt_id: int, *, url_id: int, status: str, result_json: dict[str, object]) -> FrontierAttempt:
    return FrontierAttempt(
        id=attempt_id,
        url_id=url_id,
        status=status,
        result_json=result_json,
        created_at=_dt(attempt_id),
        started_at=_dt(attempt_id),
    )


def _label(label_id: int, *, url_id: int, label: TopicPageLabel, created_at: datetime) -> TopicPageLabelRecord:
    return TopicPageLabelRecord(id=label_id, url_id=url_id, label=label, created_at=created_at)


def _candidate(
    url_id: int,
    *,
    frontier_id: int,
    status: str,
    topic_score: int,
    uncertainty: int,
) -> dict[str, object]:
    return {
        "frontier_id": frontier_id,
        "url_id": url_id,
        "url": f"https://example.com/{url_id}",
        "status": status,
        "suggested_priority": 90,
        "topic_hit_score": topic_score,
        "topic_uncertainty_score": uncertainty,
        "suppression_hint": None if status != "blocked" else "domain_blocked",
    }


def _dt(offset: int) -> datetime:
    return datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=offset)


class _Query:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows

    def filter(self, *_args):
        return self

    def order_by(self, *_args):
        return self

    def limit(self, _limit):
        return self

    def all(self):
        return self.rows


class _Db:
    def __init__(self, rows_by_query: dict[tuple[object, ...], list[object]]) -> None:
        self.rows_by_query = rows_by_query
        self.queries: list[tuple[object, ...]] = []

    def query(self, *models: object) -> _Query:
        self.queries.append(models)
        return _Query(self.rows_by_query.get(models, []))
