from __future__ import annotations

from typing import Iterator


def event_stream(message: str) -> Iterator[str]:
    yield f"data: {message}\n\n"
