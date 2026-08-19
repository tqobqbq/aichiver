from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """Dynamic authoring validation proof for one immutable candidate."""

    digest: str


__all__ = ["ValidationResult"]
