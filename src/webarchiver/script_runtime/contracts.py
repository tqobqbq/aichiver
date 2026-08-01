from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Mapping


UrlAction = Literal["accept", "reject", "defer"]
CaptureAction = Literal["fetch", "revalidate", "reuse", "defer", "skip"]
ResourceKind = Literal["html", "css", "asset", "unknown"]


class CaptureDeferred(RuntimeError):
    """A capture policy intentionally postponed network work."""

    def __init__(
        self,
        *,
        reason: str,
        not_before: datetime | None = None,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.not_before = not_before


@dataclass(frozen=True, slots=True)
class FetchResponse:
    """Transport-neutral response returned by the script fetch helpers.

    ``body`` is always bytes. Response headers stay internal; the stable subset
    needed by active plans is exposed directly.
    """

    body: bytes
    status_code: int | None = None
    content_type: str | None = None
    cookies: tuple[Mapping[str, object], ...] = ()


@dataclass(frozen=True, slots=True)
class RateLimitWindowStatus:
    """One fixed-window observation returned by an atomic cost reservation."""

    duration_seconds: float
    capacity: int
    cost: int
    count: int
    remaining: int
    reset_after_seconds: float


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """Result of peeking at or reserving one per-apex request slot.

    ``reserved`` distinguishes the non-consuming scheduler peek from the
    authoritative consuming operation exposed to scripts and capture paths.
    ``cost`` is the atomic unit amount tested against and, on a successful
    reservation, added to every window in the policy.
    Internal window end times use the limiter's authoritative clock and are
    intentionally not exposed; callers receive only relative reset/retry
    durations. Production decisions identify the canonical apex hostname;
    explicitly injected in-memory limiters may retain a numeric apex id.
    """

    apex_id: int | str
    allowed: bool
    reserved: bool
    retry_after_seconds: float
    windows: tuple[RateLimitWindowStatus, ...] = ()
    cost: int = 1


@dataclass(frozen=True, slots=True)
class UrlDecision:
    action: UrlAction
    canonical_url: str
    resource_kind: ResourceKind = "unknown"
    reason: str = ""
    not_before: datetime | None = None
    metadata: Mapping[str, object] = field(default_factory=dict)

    @property
    def accepted(self) -> bool:
        return self.action == "accept"

    @classmethod
    def accept(
        cls,
        url: str,
        *,
        resource_kind: ResourceKind = "unknown",
        reason: str = "accepted",
        metadata: Mapping[str, object] | None = None,
    ) -> "UrlDecision":
        return cls("accept", url, resource_kind, reason, metadata=metadata or {})

    @classmethod
    def reject(cls, url: str, *, reason: str) -> "UrlDecision":
        return cls("reject", url, reason=reason)

    @classmethod
    def defer(cls, url: str, *, reason: str, not_before: datetime | None = None) -> "UrlDecision":
        return cls("defer", url, reason=reason, not_before=not_before)

    @classmethod
    def coerce(cls, value: object, *, url: str) -> "UrlDecision":
        if isinstance(value, cls):
            return value
        if not isinstance(value, Mapping):
            raise TypeError("receive_url must return UrlDecision or a mapping")
        action = str(value.get("action") or ("accept" if value.get("accept") else "reject"))
        if action not in {"accept", "reject", "defer"}:
            raise ValueError(f"unsupported URL decision: {action}")
        kind = str(value.get("resource_kind") or value.get("kind") or "unknown")
        if kind not in {"html", "css", "asset", "unknown"}:
            kind = "unknown"
        return cls(
            action=action,
            canonical_url=str(value.get("canonical_url") or url),
            resource_kind=kind,
            reason=str(value.get("reason") or action),
            not_before=value.get("not_before") if isinstance(value.get("not_before"), datetime) else None,
            metadata=value.get("metadata") if isinstance(value.get("metadata"), Mapping) else {},
        )


@dataclass(frozen=True, slots=True)
class SubmitUrlResult:
    decision: UrlDecision
    route_script_id: int
    routed_script_path: str | None = None
    url_id: int | None = None
    error: str | None = None

    @property
    def accepted(self) -> bool:
        return self.decision.accepted


@dataclass(frozen=True, slots=True)
class UrlState:
    url: str
    url_id: int | None = None
    pending: bool = False
    last_attempted_at: datetime | None = None
    last_success_at: datetime | None = None
    last_capture_id: int | None = None
    last_http_status: int | None = None
    last_error_kind: str | None = None
    consecutive_failures: int = 0


@dataclass(frozen=True, slots=True)
class UrlAdmission:
    """Persisted identity plus its state immediately before one batch insert."""

    url_id: int
    existed_before: bool
    last_success_at_before: datetime | None


@dataclass(frozen=True, slots=True)
class CaptureDecision:
    action: CaptureAction
    reason: str
    capture_id: int | None = None
    not_before: datetime | None = None

    @classmethod
    def fetch(cls, reason: str = "fetch_required") -> "CaptureDecision":
        return cls("fetch", reason)

    @classmethod
    def reuse(cls, capture_id: int, reason: str = "fresh_capture") -> "CaptureDecision":
        return cls("reuse", reason, capture_id=capture_id)

    @classmethod
    def revalidate(cls, reason: str = "conditional_fetch") -> "CaptureDecision":
        return cls("revalidate", reason)

    @classmethod
    def defer(
        cls,
        *,
        reason: str,
        capture_id: int | None = None,
        not_before: datetime | None = None,
    ) -> "CaptureDecision":
        return cls("defer", reason, capture_id=capture_id, not_before=not_before)

    @classmethod
    def skip(cls, *, capture_id: int, reason: str) -> "CaptureDecision":
        return cls("skip", reason, capture_id=capture_id)


@dataclass(frozen=True, slots=True)
class ResourceResponse:
    body: bytes
    content_type: str
    status_code: int = 200
    headers: Mapping[str, str] = field(default_factory=dict)
    source_capture_id: int | None = None
    mode: Literal["raw", "html"] = "raw"

    @classmethod
    def html(
        cls,
        value: str,
        *,
        status_code: int = 200,
        headers: Mapping[str, str] | None = None,
        source_capture_id: int | None = None,
    ) -> "ResourceResponse":
        return cls(
            body=value.encode("utf-8"),
            content_type="text/html; charset=utf-8",
            status_code=status_code,
            headers=headers or {},
            source_capture_id=source_capture_id,
            mode="html",
        )

    @classmethod
    def coerce(cls, value: object) -> "ResourceResponse":
        if isinstance(value, cls):
            return value
        html_value = getattr(value, "html", None)
        if isinstance(html_value, str):
            return cls.html(html_value)
        if not isinstance(value, Mapping):
            raise TypeError("render_url must return ResourceResponse or a mapping")
        if value.get("html") is not None:
            return cls.html(
                str(value["html"]),
                status_code=int(value.get("status_code") or 200),
                headers=value.get("headers") if isinstance(value.get("headers"), Mapping) else None,
                source_capture_id=value.get("source_capture_id") if isinstance(value.get("source_capture_id"), int) else None,
            )
        body = value.get("body", b"")
        if isinstance(body, str):
            body = body.encode("utf-8")
        if not isinstance(body, bytes):
            raise TypeError("raw render body must be bytes")
        return cls(
            body=body,
            content_type=str(value.get("content_type") or "application/octet-stream"),
            status_code=int(value.get("status_code") or 200),
            headers=value.get("headers") if isinstance(value.get("headers"), Mapping) else {},
            source_capture_id=value.get("source_capture_id") if isinstance(value.get("source_capture_id"), int) else None,
            mode="raw",
        )

    @property
    def text(self) -> str:
        return self.body.decode("utf-8")

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "content_type": self.content_type,
            "status_code": self.status_code,
            "headers": dict(self.headers),
            "source_capture_id": self.source_capture_id,
            "mode": self.mode,
        }
        if self.mode == "html":
            payload["html"] = self.text
        else:
            payload["body"] = self.body
        return payload


__all__ = [
    "CaptureDecision",
    "FetchResponse",
    "ResourceResponse",
    "SubmitUrlResult",
    "UrlDecision",
    "UrlState",
]
