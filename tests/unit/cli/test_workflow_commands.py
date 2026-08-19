from __future__ import annotations

import json

from types import SimpleNamespace

from unittest.mock import MagicMock, patch


def test_run_topic_only_orchestrates_seed_and_frontier(capsys) -> None:
    from aichiver.cli.workflow_commands import run_topic

    args = SimpleNamespace(
        max_iterations=3,
        max_seconds=30.0,
        no_seed=True,
        reset=False,
    )
    topic = SimpleNamespace(canonical_name="example", seed_urls=[])
    totals_db = MagicMock()
    totals_db.execute.return_value.one.return_value = (7, 5, 2)
    session_factory = MagicMock(return_value=totals_db)
    frontier_summary = {
        "stop_reason": "queue_exhausted",
        "iterations": 3,
        "elapsed_seconds": 1.0,
        "status_counts": {"captured": 3},
    }

    with (
        patch(
            "aichiver.cli.workflow_commands._frontier_loop",
            return_value=frontier_summary,
        ) as frontier_loop,
        patch(
            "aichiver.cli.workflow_commands._flush_frontier",
        ) as flush_frontier,
        patch(
            "aichiver.learning.topic.profile.load_topic_profile",
            return_value=topic,
        ),
        patch("aichiver.learning.model.ftrl.save_model") as save_model,
    ):
        archive_service = MagicMock()
        scope = SimpleNamespace(
            can_execute=True,
            assert_active=MagicMock(),
            quarantine=MagicMock(),
        )
        execution = MagicMock()
        execution.execution_scope.return_value.__enter__.return_value = scope
        runtime = SimpleNamespace(
            execution_scope=execution.execution_scope,
            archive_service=archive_service,
            periodic_runner=object(),
        )
        run_topic(
            args,
            runtime=runtime,
            session_factory=session_factory,
        )

    frontier_loop.assert_called_once_with(
        runtime,
        session_factory=session_factory,
        max_seconds=30.0,
        max_iterations=3,
        idle_sleep_seconds=1.0,
        progress_every=10,
        label="run-topic loop iter",
    )
    flush_frontier.assert_called_once_with(
        runtime,
        session_factory=session_factory,
    )
    save_model.assert_called_once_with()
    payload = json.loads(capsys.readouterr().out)
    assert payload["phases"] == {"frontier_loop": frontier_summary}
    assert payload["totals"] == {
        "urls": 7,
        "processed_urls": 5,
        "get_captures": 2,
    }
