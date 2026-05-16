from __future__ import annotations

from datetime import UTC, datetime

from scripts.system.baseline_script_base import ensure_topic_frontier_state
from webarchiver.db.models import TopicFrontierState


class _FakeQuery:
    def __init__(self, model, rows_by_model) -> None:
        self._model = model
        self._rows_by_model = rows_by_model
        self._filters = []

    def filter(self, *expressions):
        self._filters.extend(expressions)
        return self

    def one_or_none(self):
        rows = self._rows_by_model[self._model]
        matches = [row for row in rows if all(_matches_expression(row, expression) for expression in self._filters)]
        if not matches:
            return None
        if len(matches) > 1:
            raise AssertionError(f"Expected one row for {self._model.__name__}, found {len(matches)}")
        return matches[0]


class _FakeDb:
    def __init__(self, rows_by_model) -> None:
        self._rows_by_model = rows_by_model
        self.added: list[object] = []

    def query(self, model):
        if model not in self._rows_by_model:
            raise AssertionError(f"Unexpected model query: {model}")
        return _FakeQuery(model, self._rows_by_model)

    def add(self, row) -> None:
        if getattr(row, "id", None) is None:
            row.id = len(self._rows_by_model[type(row)]) + 1
        self._rows_by_model[type(row)].append(row)
        self.added.append(row)


def _matches_expression(row, expression) -> bool:
    operator_name = getattr(expression.operator, "__name__", None)
    column_name = getattr(expression.left, "name", None) or getattr(expression.left, "key", None)
    if column_name is None:
        raise AssertionError(f"Unsupported filter column: {expression}")
    actual = getattr(row, column_name)
    expected = _extract_expected_value(expression.right)
    if operator_name in {"eq", "is_"}:
        return actual == expected
    raise AssertionError(f"Unsupported filter operator: {operator_name}")


def _extract_expected_value(value):
    visit_name = getattr(value, "__visit_name__", None)
    if visit_name == "null":
        return None
    return getattr(value, "value", value)


def test_ensure_topic_frontier_state_creates_default_state_for_discovered_url() -> None:
    db = _FakeDb({TopicFrontierState: []})
    discovered_at = datetime(2026, 5, 14, 12, 0, tzinfo=UTC)

    state = ensure_topic_frontier_state(
        db,
        url_id=7,
        discovered_at=discovered_at,
        discovery_depth=2,
        discovery_source_capture_kind="get",
        discovery_source_capture_id=8,
    )

    assert isinstance(state, TopicFrontierState)
    assert state.url_id == 7
    assert state.discovered_at == discovered_at
    assert state.discovery_depth == 2
    assert state.discovery_source_capture_kind == "get"
    assert state.discovery_source_capture_id == 8
    assert state.crawl_status == "queued"
    assert state.priority_score == 0
    assert state.topic_score == 0
    assert state.uncertainty_score == 100
    assert state.selected_count == 0
    assert state.success_count == 0
    assert state.failure_count == 0
    assert db.added == [state]


def test_ensure_topic_frontier_state_keeps_earliest_discovery_and_shallowest_depth() -> None:
    existing = TopicFrontierState(
        id=1,
        url_id=7,
        discovered_at=datetime(2026, 5, 14, 14, 0, tzinfo=UTC),
        discovery_depth=5,
        discovery_source_capture_kind="get",
        discovery_source_capture_id=21,
        crawl_status="queued",
        priority_score=0,
        topic_score=0,
        uncertainty_score=100,
        selected_count=0,
        success_count=0,
        failure_count=0,
    )
    db = _FakeDb({TopicFrontierState: [existing]})
    earlier = datetime(2026, 5, 14, 9, 30, tzinfo=UTC)

    state = ensure_topic_frontier_state(
        db,
        url_id=7,
        discovered_at=earlier,
        discovery_depth=2,
        discovery_source_url_id=3,
        discovery_source_capture_kind="get",
        discovery_source_capture_id=8,
    )

    assert state is existing
    assert state.discovered_at == earlier
    assert state.discovery_depth == 2
    assert state.discovery_source_url_id == 3
    assert state.discovery_source_capture_kind == "get"
    assert state.discovery_source_capture_id == 8
    assert db.added == []


def test_ensure_topic_frontier_state_updates_to_stronger_topic_evidence_without_downgrading() -> None:
    existing = TopicFrontierState(
        id=1,
        url_id=7,
        discovered_at=datetime(2026, 5, 14, 14, 0, tzinfo=UTC),
        discovery_depth=5,
        crawl_status="queued",
        priority_score=20,
        topic_score=20,
        uncertainty_score=80,
        score_breakdown_json={"anchor_match": 0},
        selected_count=0,
        success_count=0,
        failure_count=0,
    )
    db = _FakeDb({TopicFrontierState: [existing]})

    state = ensure_topic_frontier_state(
        db,
        url_id=7,
        discovered_at=datetime(2026, 5, 14, 15, 0, tzinfo=UTC),
        discovery_depth=6,
        priority_score=85,
        topic_score=85,
        uncertainty_score=15,
        score_breakdown_json={"anchor_match": 40, "surrounding_text_match": 25},
    )

    assert state is existing
    assert state.priority_score == 85
    assert state.topic_score == 85
    assert state.uncertainty_score == 15
    assert state.score_breakdown_json == {"anchor_match": 40, "surrounding_text_match": 25}

    state = ensure_topic_frontier_state(
        db,
        url_id=7,
        discovered_at=datetime(2026, 5, 14, 16, 0, tzinfo=UTC),
        discovery_depth=6,
        priority_score=10,
        topic_score=10,
        uncertainty_score=90,
        score_breakdown_json={"anchor_match": 0},
    )

    assert state.priority_score == 85
    assert state.topic_score == 85
    assert state.uncertainty_score == 15
    assert state.score_breakdown_json == {"anchor_match": 40, "surrounding_text_match": 25}
