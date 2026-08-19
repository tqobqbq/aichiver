from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Literal

from aichiver.capture.base import validate_http_status
from aichiver.http_content_type import normalize_content_type_header

from ._validation import (
    JsonValue,
    require_absolute_http_url,
    require_bytes,
    require_int,
    require_json,
    require_reason_code,
)


@dataclass(frozen=True, slots=True)
class ProcessUrlResult:
    outcome: Literal["completed", "skipped", "deferred"]
    reason_code: str | None = None
    retry_after_seconds: int | None = None

    def __post_init__(self) -> None:
        if self.outcome not in {"completed", "skipped", "deferred"}:
            raise ValueError("unsupported process URL outcome")
        if self.outcome == "completed":
            if self.reason_code is not None or self.retry_after_seconds is not None:
                raise ValueError("completed must not include reason or retry fields")
            return
        require_reason_code(self.reason_code)
        if self.outcome == "skipped":
            if self.retry_after_seconds is not None:
                raise ValueError("skipped must not include retry_after_seconds")
            return
        require_int(
            self.retry_after_seconds,
            label="retry_after_seconds",
            minimum=1,
            maximum=86_400,
        )

    @classmethod
    def completed(cls) -> ProcessUrlResult:
        return cls("completed")

    @classmethod
    def skipped(cls, reason_code: str) -> ProcessUrlResult:
        return cls("skipped", reason_code=reason_code)

    @classmethod
    def deferred(
        cls,
        reason_code: str,
        *,
        retry_after_seconds: int,
    ) -> ProcessUrlResult:
        return cls(
            "deferred",
            reason_code=reason_code,
            retry_after_seconds=retry_after_seconds,
        )


@dataclass(frozen=True, slots=True)
class CaptureRef:
    kind: Literal["get", "post"]
    id: int

    def __post_init__(self) -> None:
        if self.kind not in {"get", "post"}:
            raise ValueError("capture kind must be 'get' or 'post'")
        require_int(self.id, label="capture id", minimum=0, maximum=2**63 - 1)

    def to_public_json(self) -> dict[str, str]:
        return {"kind": self.kind, "id": str(self.id)}

    @classmethod
    def from_public_json(cls, value: object) -> CaptureRef:
        if not isinstance(value, dict) or set(value) != {"kind", "id"}:
            raise ValueError("capture JSON must contain exactly kind and id")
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
class ArchiveReadResult:
    body: bytes
    content_type: str
    status_code: int | None
    final_url: str

    def __post_init__(self) -> None:
        require_bytes(self.body, label="archive body")
        normalized = normalize_content_type_header(self.content_type)
        if normalized is None:
            raise ValueError("archive content_type must not be empty")
        object.__setattr__(self, "content_type", normalized)
        validate_http_status(self.status_code)
        require_absolute_http_url(self.final_url, label="archive final_url")


@dataclass(frozen=True, slots=True)
class RenderResult:
    body: bytes
    media_type: str
    status_code: int = 200

    def __post_init__(self) -> None:
        require_bytes(self.body, label="render body")
        status = validate_http_status(self.status_code)
        if status is None or status < 200 or 300 <= status < 400:
            raise ValueError("render status must be a non-redirect final response")
        if status in {204, 205} and self.body:
            raise ValueError(f"HTTP {status} render result must have an empty body")
        normalized = normalize_content_type_header(self.media_type)
        if normalized is None:
            raise ValueError("render media_type must not be empty")
        object.__setattr__(self, "media_type", normalized)

    @classmethod
    def html(cls, value: str, *, status_code: int = 200) -> RenderResult:
        if not isinstance(value, str):
            raise TypeError("HTML render value must be text")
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
        require_json(value)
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
class FrontendActionRequest:
    action: str
    payload: JsonValue

    def __post_init__(self) -> None:
        from ._validation import require_stable_name

        require_stable_name(self.action, label="frontend action")
        require_json(self.payload, label="frontend action payload")


@dataclass(frozen=True, slots=True)
class FrontendActionResult:
    payload: JsonValue
    status_code: int = 200

    def __post_init__(self) -> None:
        require_json(self.payload, label="frontend action result")
        status = require_int(
            self.status_code,
            label="frontend action status_code",
            minimum=200,
            maximum=599,
        )
        if status in {204, 205} or 300 <= status < 400:
            raise ValueError("frontend action status is not JSON-body compatible")


__all__ = [
    "ArchiveReadResult",
    "CaptureRef",
    "FrontendActionRequest",
    "FrontendActionResult",
    "JsonValue",
    "ProcessUrlResult",
    "RenderResult",
]
