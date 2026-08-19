from __future__ import annotations

import pytest

from aichiver.site_ai.authoring.inputs import AuthoringTopicContext


def test_topic_context_normalizes_only_its_owned_prompt_values() -> None:
    context = AuthoringTopicContext(
        subject_term="  archival systems  ",
        forbidden_terms=(
            " Example.TEST ",
            "example.test",
            "",
            " Stra\u00dfe ",
            "STRASSE",
        ),
    )

    assert context.subject_term == "archival systems"
    assert context.forbidden_terms == ("Example.TEST", "Stra\u00dfe")


@pytest.mark.parametrize("subject", ["", "   "])
def test_topic_context_rejects_an_empty_subject(subject: str) -> None:
    with pytest.raises(ValueError, match="subject term must not be empty"):
        AuthoringTopicContext(subject)


def test_topic_context_bounds_the_injected_subject() -> None:
    with pytest.raises(ValueError, match="subject term is too large"):
        AuthoringTopicContext("\u754c" * 1366)


def test_topic_context_requires_an_immutable_string_tuple() -> None:
    with pytest.raises(TypeError, match="forbidden terms must be a tuple"):
        AuthoringTopicContext("topic", ["term"])  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="forbidden terms must be strings"):
        AuthoringTopicContext("topic", (1,))  # type: ignore[arg-type]
