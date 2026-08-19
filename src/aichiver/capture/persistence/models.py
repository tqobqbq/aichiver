"""Capture persistence values and identity validation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from aichiver.artifact_locator import unpack_artifact_id
from aichiver.capture_identity import (
    CAPTURE_GENERATOR_SLOT,
    CaptureIdParts,
    capture_finished_at,
    unpack_capture_id,
)
from aichiver.db.models import GetCapture, PostCapture
from aichiver.time import validate_project_second
from aichiver.url_identity import canonical_wire_url

DEFAULT_CAPTURE_VERIFY_BATCH_SIZE = 500
DEFAULT_CAPTURE_LOCK_MAX_ROWS = 500
_CAPTURE_MODELS = {"get": GetCapture, "post": PostCapture}


class CapturePersistenceError(RuntimeError):
    """A capture graph could not be proven durable and internally complete."""

class CaptureIdentityMismatchError(RuntimeError):
    """A durable capture belongs to a different requested URL."""

class CaptureReconciliationStatus(str, Enum):
    """Observed state of the original candidate after an uncertain COMMIT."""

    MATCHING = "matching"
    MISSING = "missing"
    CONFLICTING = "conflicting"
    INCOMPLETE = "incomplete"

@dataclass(frozen=True, slots=True)
class CaptureWriteIntent:
    """Complete graph identity supplied to one Capture INSERT."""

    capture_kind: str
    url_id: int
    response_artifact_id: int
    content_type_code: int
    request_artifact_id: int | None = None
    proxy_endpoint_id: int | None = None
    http_status: int | None = None
    final_url_override: str | None = None

    def __post_init__(self) -> None:
        kind = _capture_kind(self.capture_kind)
        _required_identifier(self.url_id, "url_id")
        _required_artifact_id(self.response_artifact_id, "response_artifact_id")
        _required_identifier(self.content_type_code, "content_type_code")
        if kind == "post":
            if self.request_artifact_id is None:
                raise ValueError("POST Capture requires request_artifact_id")
            _required_artifact_id(self.request_artifact_id, "request_artifact_id")
        elif self.request_artifact_id is not None:
            raise ValueError("GET Capture cannot have request_artifact_id")
        if self.proxy_endpoint_id is not None:
            proxy_id = _required_identifier(
                self.proxy_endpoint_id,
                "proxy_endpoint_id",
            )
            if not -32_768 <= proxy_id <= 32_767:
                raise ValueError("proxy_endpoint_id exceeds SMALLINT")
        if self.http_status is not None and (
            isinstance(self.http_status, bool)
            or not isinstance(self.http_status, int)
            or not 100 <= self.http_status <= 599
        ):
            raise ValueError("http_status must be in 100..599 or None")
        if self.final_url_override is not None and (
            not isinstance(self.final_url_override, str) or not self.final_url_override
        ):
            raise ValueError("final_url_override must be non-empty text or None")
        if self.final_url_override is not None:
            canonical_override = canonical_wire_url(self.final_url_override)
            if canonical_override != self.final_url_override:
                raise ValueError("final_url_override must use canonical URL form")
        object.__setattr__(self, "capture_kind", kind)

@dataclass(frozen=True, slots=True)
class CaptureInsertResult:
    """The winning database candidate and its collision count."""

    capture_id: int
    expected_finished_project_second: int
    initial_duration_tick: int
    collision_count: int

    def __post_init__(self) -> None:
        parts = unpack_capture_id(self.capture_id)
        expected_finished = validate_project_second(
            self.expected_finished_project_second
        )
        initial = CaptureIdParts(
            expected_finished,
            CAPTURE_GENERATOR_SLOT,
            self.initial_duration_tick,
        )
        if parts.finished_project_second != expected_finished:
            raise ValueError("Capture result finish second differs from its seed")
        if (
            isinstance(self.collision_count, bool)
            or not isinstance(self.collision_count, int)
            or self.collision_count < 0
        ):
            raise ValueError("Capture collision count must be non-negative")
        if parts.duration_tick != initial.duration_tick + self.collision_count:
            raise ValueError("Capture result duration differs from its collision count")

    @property
    def parts(self) -> CaptureIdParts:
        return unpack_capture_id(self.capture_id)

    @property
    def finished_at(self) -> datetime:
        return capture_finished_at(self.capture_id)

@dataclass(frozen=True, slots=True)
class CaptureWriteReceipt:
    """Reconciliation input retained if the outer COMMIT is indeterminate."""

    result: CaptureInsertResult
    intent: CaptureWriteIntent
    expected_url: str

    def __post_init__(self) -> None:
        if not isinstance(self.result, CaptureInsertResult):
            raise TypeError("result must be CaptureInsertResult")
        if not isinstance(self.intent, CaptureWriteIntent):
            raise TypeError("intent must be CaptureWriteIntent")
        object.__setattr__(self, "expected_url", canonical_wire_url(self.expected_url))

def _capture_kind(value: object) -> str:
    kind = str(value).strip().casefold()
    if kind not in _CAPTURE_MODELS:
        raise ValueError("capture_kind must be get or post")
    return kind

def _identifier(value: object) -> int | None:
    return (
        value
        if isinstance(value, int)
        and not isinstance(value, bool)
        else None
    )

def _required_identifier(value: object, name: str) -> int:
    normalized = _identifier(value)
    if normalized is None:
        raise ValueError(f"{name} must be an integer")
    return normalized

def _artifact_id_or_none(value: object) -> int | None:
    normalized = _identifier(value)
    if normalized is None:
        return None
    try:
        unpack_artifact_id(normalized)
    except (TypeError, ValueError, OverflowError):
        return None
    return normalized

def _required_artifact_id(value: object, name: str) -> int:
    normalized = _artifact_id_or_none(value)
    if normalized is None:
        raise ValueError(f"{name} must use the packed Artifact layout")
    return normalized

def _capture_id_or_none(value: object) -> int | None:
    normalized = _identifier(value)
    if normalized is None:
        return None
    try:
        unpack_capture_id(normalized)
    except (TypeError, ValueError, OverflowError):
        return None
    return normalized

def _required_capture_id(value: object, name: str) -> int:
    normalized = _capture_id_or_none(value)
    if normalized is None:
        raise ValueError(f"{name} must use the packed Capture layout")
    return normalized

def _required_positive_size(value: object, name: str) -> int:
    normalized = _identifier(value)
    if normalized is None or normalized <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return normalized
