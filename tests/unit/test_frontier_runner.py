from webarchiver.frontier_runner import FrontierRunner


def test_frontier_runner_exists() -> None:
    runner = FrontierRunner()
    assert runner is not None


def test_run_next_method_exists() -> None:
    runner = FrontierRunner()
    assert callable(runner.run_next)
