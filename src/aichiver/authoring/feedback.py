"""The bounded error of a failed validation, carried into the next authoring turn."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ValidationFeedback:
    error_type: str
    message: str

    def to_prompt(self) -> dict[str, str]:
        return {"type": self.error_type, "message": self.message}

    def __str__(self) -> str:
        return f"{self.error_type}: {self.message}"


def validation_feedback(error: Exception) -> ValidationFeedback:
    """One printable line per field, bounded so the prompt JSON stays below 4000 bytes."""
    return ValidationFeedback(_bounded(type(error).__name__, 64, 256), _bounded(str(error), 600, 2400))


def _bounded(value: str, characters: int, utf8_bytes: int) -> str:
    text = "".join(character for character in " ".join(value.split()) if character.isprintable())
    return text[:characters].encode("utf-8")[:utf8_bytes].decode("utf-8", errors="ignore")
