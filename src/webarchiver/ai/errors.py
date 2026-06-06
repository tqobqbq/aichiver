from __future__ import annotations


class LLMProviderError(RuntimeError):
    """Base error for any LLM provider transport (HTTP or local CLI agent)."""


class LLMProviderOutputError(LLMProviderError):
    """The provider returned output that failed contract validation."""

    def __init__(self, message: str, *, feedback: dict[str, object] | None = None) -> None:
        super().__init__(message)
        self.feedback = feedback
