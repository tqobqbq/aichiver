from pathlib import Path

from aichiver.site_ai.authoring.generation.metrics import GenerationMetricsRecorder


def test_generation_metrics_bind_each_direct_invocation_without_broker_state(
    tmp_path: Path,
) -> None:
    recorder = GenerationMetricsRecorder(
        run_root=tmp_path / "runs",
        repo_root=tmp_path / "repo",
    )

    recorder.record(
        {"turn_count": 2, "tool_call_count": 3},
        run_id="job-91-epoch-4-conversation",
        usage_binding="job-91-invocation-2",
        invocation_index=2,
    )

    assert recorder.last == {
        "turn_count": 2,
        "tool_call_count": 3,
        "run_id": "job-91-epoch-4-conversation",
        "conversation_id": "job-91-epoch-4-conversation",
        "generation_invocation_id": "job-91-invocation-2",
        "generation_invocation_index": 2,
        "generation_invocations": 1,
        "codex_turns": 2,
    }
    assert recorder.history == [recorder.last]

    recorder.begin_invocation()
    assert recorder.last is None
