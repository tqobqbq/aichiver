"""The bounded error of a failed validation, carried into the next authoring turn."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from aichiver.packages.contracts import PackageCallFailed

_FRAME = re.compile(r'  File "(?P<path>[^"]+)", line \d+')
_TRACEBACK_CHARACTERS = 4000


@dataclass(frozen=True, slots=True)
class ValidationFeedback:
    error_type: str
    message: str
    traceback: str = ""

    def to_prompt(self) -> dict[str, str]:
        prompt = {"type": self.error_type, "message": self.message}
        if self.traceback:
            prompt["traceback"] = self.traceback
        return prompt

    def __str__(self) -> str:
        return f"{self.error_type}: {self.message}" + (f"\n{self.traceback}" if self.traceback else "")


def validation_feedback(error: Exception, source: Path | None = None) -> ValidationFeedback:
    """Bounded fields so the prompt JSON stays small, plus a script failure's package frames."""
    trace = ""
    if source is not None and isinstance(error, PackageCallFailed) and error.remote_traceback:
        trace = package_frames(error.remote_traceback, source)
    return ValidationFeedback(_bounded(type(error).__name__, 64, 256), _bounded(str(error), 600, 2400), trace)


def package_frames(traceback: str, source: Path) -> str:
    """Keep the frames of files under ``source`` as relative paths, and every exception line."""
    prefix = f"{source}/"
    lines, keep = [], True
    for line in traceback.splitlines():
        frame = _FRAME.match(line)
        if frame is not None:
            keep = frame["path"].startswith(prefix)
        elif not line.startswith("    "):
            keep = True
        if keep:
            lines.append("".join(character for character in line.replace(prefix, "") if character.isprintable()))
    return "\n".join(lines)[-_TRACEBACK_CHARACTERS:]


def _bounded(value: str, characters: int, utf8_bytes: int) -> str:
    text = "".join(character for character in " ".join(value.split()) if character.isprintable())
    return text[:characters].encode("utf-8")[:utf8_bytes].decode("utf-8", errors="ignore")
