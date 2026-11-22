import json

import pytest

from aichiver.authoring.feedback import validation_feedback


@pytest.mark.parametrize("message", ["界" * 5000, "😀" * 5000, '\"\\' * 5000])
def test_feedback_keeps_complete_unicode_and_bounded_model_input(message: str):
    result = validation_feedback(ValueError(message))
    assert len(result.message) <= 600
    encoded = json.dumps(result.to_prompt(), ensure_ascii=False).encode("utf-8")
    assert len(encoded) <= 4000
    assert json.loads(encoded)["error"]["message"] == result.message
    assert "�" not in result.message


def test_unprintable_error_text_does_not_break_the_repair_loop():
    assert validation_feedback(ValueError("first\nsecond​\x00")).message == "first second"
    assert validation_feedback(ValueError("")).message == ""


def test_feedback_values_allow_repeated_failure_detection():
    first = validation_feedback(ValueError("failed"))
    assert validation_feedback(ValueError("failed")) in {first}
    assert validation_feedback(ValueError("other failure")) not in {first}
    assert str(first) == "ValueError: failed"


def test_script_failure_feedback_keeps_only_the_package_frames(tmp_path):
    from aichiver.packages.contracts import PackageCallFailed

    source = tmp_path / "export"
    traceback = (
        "Traceback (most recent call last):\n"
        '  File "/srv/aichiver/src/aichiver/packages/loader.py", line 40, in invoke\n'
        "    return await _invoke(lifecycle.trial)\n"
        f'  File "{source}/lifecycle.py", line 12, in trial\n'
        "    assert titles == expected, titles\n"
        "AssertionError: ['Old title']\n"
        "Remote traceback:\n"
        '  File "/srv/aichiver/src/aichiver/packages/rpc.py", line 9, in call\n'
        "    return endpoint()\n"
    )
    failure = PackageCallFailed("AssertionError", "['Old title']", traceback)

    feedback = validation_feedback(failure, source)

    assert feedback.traceback == (
        "Traceback (most recent call last):\n"
        '  File "lifecycle.py", line 12, in trial\n'
        "    assert titles == expected, titles\n"
        "AssertionError: ['Old title']\n"
        "Remote traceback:"
    )
    assert feedback.to_prompt()["error"]["traceback"] == feedback.traceback
    assert "lifecycle.py" in str(feedback)
    # Host failures and failures without a source carry no frames.
    assert validation_feedback(failure).traceback == ""
    assert validation_feedback(ValueError("x"), source).to_prompt()["error"]["traceback"] == ""


def test_script_failure_frames_are_bounded(tmp_path):
    from aichiver.packages.contracts import PackageCallFailed

    frames = "".join(f'  File "{tmp_path}/site.py", line {n}, in step\n    step()\n' for n in range(2000))
    feedback = validation_feedback(PackageCallFailed("RecursionError", "deep", frames + "RecursionError: deep\n"), tmp_path)
    assert len(feedback.traceback) <= 4000
    assert feedback.traceback.endswith("RecursionError: deep")


def test_feedback_retains_phase_counts_but_deduplicates_different_measurements():
    from aichiver.packages.contracts import ValidationReport
    from aichiver.packages.failures import validation_error

    first = ValueError("same contradiction")
    first.validation_report = ValidationReport(
        1.5, {"db.execute": 2}, phase="trial",
        stages={"prepare": {"db.execute": 1}, "trial": {"db.execute": 1}},
        error=validation_error(first),
    )
    second = ValueError("same contradiction")
    second.validation_report = ValidationReport(
        2.8, {"db.execute": 3}, phase="trial",
        stages={"prepare": {"db.execute": 1}, "trial": {"db.execute": 2}},
        error=validation_error(second),
    )

    feedback = validation_feedback(first)
    assert validation_feedback(second) in {feedback}
    assert feedback.to_prompt() == first.validation_report.as_dict()
    assert feedback.to_prompt()["phase"] == "trial"
    assert feedback.to_prompt()["stages"]["prepare"] == {"db.execute": 1}
