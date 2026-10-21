from __future__ import annotations

from dataclasses import dataclass
import json
from typing import TYPE_CHECKING, Literal, TypeAlias

if TYPE_CHECKING:
    from .state import FetchedResponse

from aichiver.http_content_type import normalize_content_type_header
from aichiver.http_content_encoding import decode_http_body
from aichiver.integer_limits import SIGNED_INT32_MAX
from aichiver.db.enums import GetUrlErrorKind

JsonValue: TypeAlias = None | bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"]


@dataclass(frozen=True, slots=True)
class ProcessUrlResult:
    """Processing outcome and retained captures, shared by every URL caller."""

    outcome: Literal["completed", "skipped", "deferred", "failed"]
    reason_code: str | None = None
    retry_after_seconds: int | None = None
    error_kind: str | None = None
    captures: tuple[CaptureRef, ...] = ()
    page: FetchedResponse | None = None

    def __post_init__(self) -> None:
        # The frontier schedules from these fields, so a malformed result fails here.
        _require_retry(self.outcome, self.retry_after_seconds, {"completed", "skipped", "failed"}, 86_400)
        if self.outcome == "failed":
            GetUrlErrorKind(self.error_kind)
        elif self.error_kind is not None:
            raise ValueError("error_kind is only valid for a failed result")

    @classmethod
    def completed(cls, *captures: CaptureRef, page: FetchedResponse | None = None) -> ProcessUrlResult:
        return cls("completed", captures=captures, page=page)

    @classmethod
    def skipped(cls, reason_code: str) -> ProcessUrlResult:
        return cls("skipped", reason_code=reason_code)

    @classmethod
    def failed(cls, error_kind: str, *, reason_code: str | None = None) -> ProcessUrlResult:
        """Settle a handled failure; stage its retained evidence through archive.stage_failure."""
        return cls("failed", reason_code=reason_code, error_kind=error_kind)

    @classmethod
    def deferred(cls, reason_code: str, *, retry_after_seconds: int) -> ProcessUrlResult:
        return cls("deferred", reason_code=reason_code, retry_after_seconds=retry_after_seconds)


@dataclass(frozen=True, slots=True)
class PeriodicResult:
    """A completed task or a resumable task whose next run uses a retry delay."""

    outcome: Literal["completed", "deferred"]
    reason_code: str | None = None
    retry_after_seconds: int | None = None

    def __post_init__(self) -> None:
        _require_retry(self.outcome, self.retry_after_seconds, {"completed"}, SIGNED_INT32_MAX)

    @classmethod
    def completed(cls) -> PeriodicResult:
        return cls("completed")

    @classmethod
    def deferred(cls, reason_code: str, *, retry_after_seconds: int) -> PeriodicResult:
        return cls("deferred", reason_code, retry_after_seconds)


def _require_retry(outcome: str, retry_after: int | None, settled: set[str], maximum: int) -> None:
    """Only ``deferred`` carries a retry delay, in whole seconds within ``1..maximum``."""
    if outcome in settled and retry_after is None:
        return
    if outcome != "deferred" or type(retry_after) is not int or not 1 <= retry_after <= maximum:
        raise ValueError(f"invalid {outcome!r} result with retry_after_seconds={retry_after!r}")


@dataclass(frozen=True, slots=True)
class CaptureRef:
    kind: Literal["get", "post"]
    id: int

    def to_public_json(self) -> dict[str, str]:
        return {"kind": self.kind, "id": str(self.id)}

    @classmethod
    def from_public_json(cls, value: object) -> CaptureRef:
        if not isinstance(value, dict) or set(value) != {"kind", "id"} or value["kind"] not in {"get", "post"}:
            raise ValueError("capture JSON must contain exactly a get/post kind and an id")
        raw_id = value["id"]
        if (
            not isinstance(raw_id, str)
            or not raw_id
            or (raw_id != "0" and raw_id.startswith("0"))
            or not raw_id.isascii()
            or not raw_id.isdecimal()
        ):
            raise ValueError("capture JSON id must be a canonical decimal string")
        return cls(kind=value["kind"], id=int(raw_id))  # type: ignore[arg-type]


@dataclass(frozen=True, slots=True)
class ArchiveStoreResult:
    capture: CaptureRef
    created: bool


@dataclass(frozen=True, slots=True)
class ArchiveReadResult:
    """Retained entity bytes and the metadata needed to interpret them."""
    body: bytes | None
    content_type: str
    status_code: int | None
    final_url: str
    content_encoding: str | None = None
    error_kind: str | None = None
    error_message: str | None = None

    def decoded_body(self) -> bytes:
        if self.body is None:
            raise LookupError("this failed capture received no response body")
        return decode_http_body(self.body, self.content_encoding)


@dataclass(frozen=True, slots=True)
class RenderResult:
    body: bytes
    media_type: str
    status_code: int = 200

    def __post_init__(self) -> None:
        # The host serves this response as-is.
        status = self.status_code
        if type(status) is not int or not 200 <= status <= 599 or 300 <= status < 400:
            raise ValueError("render status must be a non-redirect final response")
        if status in {204, 205} and self.body:
            raise ValueError(f"HTTP {status} render result must have an empty body")
        normalized = normalize_content_type_header(self.media_type)
        if normalized is None:
            raise ValueError("render media_type must not be empty")
        object.__setattr__(self, "media_type", normalized)

    @classmethod
    def html(cls, value: str, *, status_code: int = 200) -> RenderResult:
        return cls(
            value.encode("utf-8"),
            "text/html; charset=utf-8",
            status_code,
        )

    @classmethod
    def json(
        cls,
        value: JsonValue,
        *,
        status_code: int = 200,
    ) -> RenderResult:
        body = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return cls(body, "application/json", status_code)

    @classmethod
    def empty(
        cls,
        *,
        status_code: int,
        media_type: str = "application/octet-stream",
    ) -> RenderResult:
        return cls(b"", media_type, status_code)


@dataclass(frozen=True, slots=True)
class FrontendActionResult:
    payload: JsonValue
    status_code: int = 200

    def __post_init__(self) -> None:
        # The host serves this payload as a JSON response.
        status = self.status_code
        if type(status) is not int or not 200 <= status <= 599 or status in {204, 205} or 300 <= status < 400:
            raise ValueError("frontend action status is not JSON-body compatible")


__all__ = [
    "ArchiveReadResult",
    "ArchiveStoreResult",
    "CaptureRef",
    "FrontendActionResult",
    "JsonValue",
    "PeriodicResult",
    "ProcessUrlResult",
    "RenderResult",
]
