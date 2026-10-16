import json

import pytest

from aichiver.authoring.feedback import validation_feedback


@pytest.mark.parametrize("message", ["界" * 5000, "😀" * 5000, '\"\\' * 5000])
def test_feedback_keeps_complete_unicode_and_bounded_model_input(message: str):
    result = validation_feedback(ValueError(message))
    assert len(result.message) <= 600
    encoded = json.dumps(result.to_prompt(), ensure_ascii=False).encode("utf-8")
    assert len(encoded) <= 4000
    assert json.loads(encoded)["message"] == result.message
    assert "�" not in result.message


def test_unprintable_error_text_does_not_break_the_repair_loop():
    assert validation_feedback(ValueError("first\nsecond​\x00")).message == "first second"
    assert validation_feedback(ValueError("")).message == ""


def test_feedback_values_allow_repeated_failure_detection():
    first = validation_feedback(ValueError("failed"))
    assert validation_feedback(ValueError("failed")) in {first}
    assert validation_feedback(ValueError("other failure")) not in {first}
    assert str(first) == "ValueError: failed"
