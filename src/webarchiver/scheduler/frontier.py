from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class FrontierCandidate:
    url: str
    depth: int
    score: int
    priority: int
