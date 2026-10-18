"""Workflow decisions and the errors that leave a recoverable durable state."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from aichiver.authoring.feedback import ValidationFeedback
from aichiver.authoring.state import JobSnapshot


class CoordinationCommitOutcomeUnknown(RuntimeError):
    """A short coordination COMMIT did not return a trustworthy outcome."""


class PublicationOutcomeUnknown(RuntimeError):
    """Activation state could not be classified after COMMIT started."""


class TargetKind(str, Enum):
    NONE = "none"
    CREATE = "create"
    EXISTING = "existing"


class GenerationDisposition(str, Enum):
    READY = "ready"
    STOP = "stop"


@dataclass(frozen=True, slots=True)
class ResumeUnchanged:
    """An explicit runtime-error diagnosis; discard candidate edits and resume current."""

    reason: str


@dataclass(frozen=True, slots=True)
class TargetDecision:
    kind: TargetKind
    package_id: int | None = None


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    job: JobSnapshot
    workspace: Path
    validation_feedback: ValidationFeedback | None
    deadline_monotonic: float | None = None


SessionScope = Callable[[], AbstractContextManager[Any]]
