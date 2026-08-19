"""Small immutable values injected into the authoring plane by composition."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AuthoringTopicContext:
    """Prompt subject and leak-screening terms without a learning dependency."""

    subject_term: str
    forbidden_terms: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        subject = self.subject_term.strip()
        if not subject:
            raise ValueError("authoring subject term must not be empty")
        if len(subject.encode("utf-8")) > 4096:
            raise ValueError("authoring subject term is too large")
        if type(self.forbidden_terms) is not tuple:
            raise TypeError("authoring forbidden terms must be a tuple")
        normalized: list[str] = []
        seen: set[str] = set()
        for raw in self.forbidden_terms:
            if type(raw) is not str:
                raise TypeError("authoring forbidden terms must be strings")
            value = raw.strip()
            key = value.casefold()
            if value and key not in seen:
                normalized.append(value)
                seen.add(key)
        object.__setattr__(self, "subject_term", subject)
        object.__setattr__(self, "forbidden_terms", tuple(normalized))


__all__ = ["AuthoringTopicContext"]
