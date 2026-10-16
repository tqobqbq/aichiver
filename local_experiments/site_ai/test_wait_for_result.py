"""Real kernel events: terminal writes wake observers; trace writes do not."""
from pathlib import Path
from threading import Thread
import time

from local_experiments.site_ai.wait_for_result import TurnResults


def test_new_turn_and_atomic_repair_results(tmp_path: Path):
    with TurnResults(tmp_path) as watcher:
        def finish():
            turn = tmp_path / "authoring"
            turn.mkdir()
            (turn / "events.jsonl").write_text("intermediate trace\n")
            time.sleep(0.03)
            (turn / "pending.json").write_text("{}")
            (turn / "pending.json").replace(turn / "result.json")

        writer = Thread(target=finish)
        writer.start()
        assert watcher.wait(1) == [tmp_path / "authoring" / "result.json"]
        writer.join()
        assert watcher.wait(0.01) == []
        (tmp_path / "authoring" / "pending.json").write_text('{"repair":true}')
        (tmp_path / "authoring" / "pending.json").replace(tmp_path / "authoring" / "result.json")
        assert watcher.wait(1) == [tmp_path / "authoring" / "result.json"]


def test_completed_before_watch_and_no_intermediate_wake(tmp_path: Path):
    turn = tmp_path / "discovery"
    turn.mkdir()
    result = turn / "result.json"
    result.write_text("{}")
    with TurnResults(tmp_path) as watcher:
        assert watcher.wait(1) == [result]
        (turn / "events.jsonl").write_text("partial turn")
        assert watcher.wait(0.02) == []
