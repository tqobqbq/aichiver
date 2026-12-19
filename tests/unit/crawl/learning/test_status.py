from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from aichiver.crawl.frontier.state import SWEEP_START_CURSOR
from aichiver.crawl.learning.runtime import CoordinatorLearningRuntime
from aichiver.crawl.learning.status import learning_status_snapshot
from aichiver.db.models import SweepState
from aichiver.learning.policy import PolicyError, load_topic_learning_policy


_POLICY_STATE = '{"profile":"policy-test-v1"}'


def _learning(tmp_path: Path, *, failure: Exception | None = None) -> CoordinatorLearningRuntime:
    return CoordinatorLearningRuntime(
        policy=None if failure else load_topic_learning_policy(), encoder=None, model=None,
        checkpoint_path=tmp_path / "page-model.npz", checkpoint_every_updates=1, failure=failure,
    )


def test_status_reads_only_the_committed_checkpoint_and_sweep_facts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(CoordinatorLearningRuntime, "status_snapshot", lambda _self: pytest.fail(
        "durable status read live model state",
    ))
    sweep = SweepState(
        id=1, cursor=25, fixed_tail=100, threshold_round=750_000,
        urgency_policy_state=_POLICY_STATE, sweep_started_at=datetime(2026, 8, 23, tzinfo=UTC),
    )
    (tmp_path / "page-model.npz").write_bytes(b"x" * 7)

    result = learning_status_snapshot(_Db(sweep), learning=_learning(tmp_path))

    assert result == {
        "policy": {
            "available": True, "version": load_topic_learning_policy().version,
            "learning_enabled": False, "error": None,
        },
        "checkpoint": {"state": "committed", "bytes": 7},
        "sweep": {
            "persisted_cursor": 25, "fixed_tail": 100, "threshold_round": 750_000,
            "urgency_policy_state": _POLICY_STATE, "sweep_started_at": 1_787_443_200, "completion": 0.25,
        },
    }


def test_status_reports_the_startup_failure_and_a_missing_checkpoint(tmp_path: Path) -> None:
    result = learning_status_snapshot(_Db(None), learning=_learning(tmp_path, failure=PolicyError("bad policy")))

    assert result["policy"] == {"available": False, "version": None, "learning_enabled": False, "error": "bad policy"}
    assert result["checkpoint"] == {"state": "missing", "bytes": None}
    assert result["sweep"] is None


@pytest.mark.parametrize(
    ("cursor", "fixed_tail", "lowest_url_id", "completion"),
    [
        (SWEEP_START_CURSOR, 100, 1, 0.0),
        (SWEEP_START_CURSOR, SWEEP_START_CURSOR, None, 1.0),
        (100, 100, 1, 1.0),
        (-6, 3, -10, 0.357143),
        (0, 0, -3, 1.0),
        (-3, 0, -3, 0.25),
        (-1, 100, None, 0.0),
    ],
)
def test_sweep_completion_measures_the_span_from_the_lowest_url_id(
    tmp_path: Path,
    cursor: int,
    fixed_tail: int,
    lowest_url_id: int | None,
    completion: float,
) -> None:
    sweep = SweepState(
        id=1,
        cursor=cursor,
        fixed_tail=fixed_tail,
        threshold_round=0,
        urgency_policy_state=_POLICY_STATE,
        sweep_started_at=datetime(2026, 8, 23, tzinfo=UTC),
    )

    result = learning_status_snapshot(
        _Db(sweep, lowest_url_id=lowest_url_id), learning=_learning(tmp_path),
    )

    assert result["sweep"]["completion"] == completion


class _Db:
    def __init__(self, sweep: SweepState | None, *, lowest_url_id: int | None = 1) -> None:
        self._sweep = sweep
        self._lowest_url_id = lowest_url_id

    def scalar(self, statement: object) -> int | None:
        assert "min(get_urls.id)" in str(statement)
        return self._lowest_url_id

    def get(self, model: object, key: int) -> SweepState | None:
        assert model is SweepState
        assert key == 1
        return self._sweep


def test_status_distinguishes_pretrained_weights_from_a_new_local_checkpoint(tmp_path, monkeypatch) -> None:
    learning = _learning(tmp_path)
    seed = tmp_path / "trained.npz"
    seed.write_bytes(b"seed")
    monkeypatch.setattr(CoordinatorLearningRuntime, "pretrained_path", property(lambda _self: seed))
    assert learning_status_snapshot(_Db(None), learning=learning)["checkpoint"] == {"state": "pretrained", "bytes": 4}
    learning.checkpoint_path.write_bytes(b"local")
    assert learning_status_snapshot(_Db(None), learning=learning)["checkpoint"] == {"state": "committed", "bytes": 5}
