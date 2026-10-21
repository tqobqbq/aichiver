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
    BLACKLIST = "blacklist"
    CREATE = "create"
    EXISTING = "existing"
    WAIT = "wait"


@dataclass(frozen=True, slots=True)
class Submission:
    """A candidate ready for host validation and the extra apexes it routes to its package."""

    bind_apexes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class GenerationRefused:
    """The model declined generation and supplied an operator-visible reason."""

    reason: str


@dataclass(frozen=True, slots=True)
class ResumeUnchanged:
    """An explicit runtime-error diagnosis; discard candidate edits and resume current."""

    reason: str


@dataclass(frozen=True, slots=True)
class RepeatedValidationFailure:
    """The same candidate failed validation identically twice; keep it for an explicit retry."""

    feedback: ValidationFeedback


@dataclass(frozen=True, slots=True)
class TargetDecision:
    kind: TargetKind
    package_id: int | None = None
    reason: str = ""
    apex_domain_id: int | None = None


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    job: JobSnapshot
    workspace: Path
    validation_feedback: ValidationFeedback | None
    deadline_monotonic: float | None = None
    discovery_reason: str | None = None


SessionScope = Callable[[], AbstractContextManager[Any]]
