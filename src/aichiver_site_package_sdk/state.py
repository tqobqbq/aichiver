from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

from aichiver.capture.base import validate_http_status
from aichiver.http_content_type import (
    normalize_content_type_header,
    normalize_request_content_type_header,
)
from aichiver.url_identity import canonical_wire_url

from ._validation import (
    require_absolute_http_url,
    require_bytes,
    require_int,
    require_text,
)
from .results import CaptureRef


@dataclass(frozen=True, slots=True)
class ProcessUrlRequest:
    url: str
    url_id: int
    apex_domain_id: int
    apex_hostname: str

    def __post_init__(self) -> None:
        require_absolute_http_url(self.url, label="process URL")
        if canonical_wire_url(self.url) != self.url:
            raise ValueError("process URL must already be canonical")
        require_int(
            self.url_id,
            label="url_id",
            minimum=-(2**31),
            maximum=2**31 - 1,
        )
        require_int(
            self.apex_domain_id,
            label="apex_domain_id",
            minimum=-(2**31),
            maximum=2**31 - 1,
        )
        hostname = require_text(
            self.apex_hostname,
            label="apex_hostname",
            max_bytes=255,
        )
        if hostname != hostname.casefold() or hostname.endswith("."):
            raise ValueError("apex_hostname must be canonical lowercase text")


@dataclass(frozen=True, slots=True)
class FetchRequest:
    url: str
    method: Literal["GET", "POST"] = "GET"
    body: bytes = b""
    content_type: str | None = None
    headers: Mapping[str, str] = field(default_factory=dict)
    cookies: tuple[Mapping[str, object], ...] = ()
    timeout_seconds: float | None = None

    def __post_init__(self) -> None:
        require_absolute_http_url(self.url, label="fetch URL")
        if self.method not in {"GET", "POST"}:
            raise ValueError("fetch method must be GET or POST")
        require_bytes(self.body, label="fetch body")
        if self.method == "GET" and (self.body or self.content_type is not None):
            raise ValueError("GET fetch must not include body or Content-Type")
        normalized = normalize_request_content_type_header(self.content_type)
        object.__setattr__(self, "content_type", normalized)
        object.__setattr__(self, "headers", _freeze_headers(self.headers))
        object.__setattr__(self, "cookies", _freeze_cookies(self.cookies))
        timeout = self.timeout_seconds
        if timeout is not None:
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
                raise TypeError("timeout_seconds must be numeric or None")
            if not 0 < float(timeout) <= 3_600:
                raise ValueError("timeout_seconds must be in (0, 3600]")


@dataclass(frozen=True, slots=True)
class FetchedResponse:
    requested_url: str
    request_method: Literal["GET", "POST"]
    request_body: bytes | None
    request_content_type: str | None
    body: bytes
    status_code: int | None
    content_type: str | None
    final_url: str
    headers: Mapping[str, str] = field(default_factory=dict)
    cookies: tuple[Mapping[str, object], ...] = ()

    def __post_init__(self) -> None:
        require_absolute_http_url(self.requested_url, label="requested_url")
        require_absolute_http_url(self.final_url, label="final_url")
        if self.request_method not in {"GET", "POST"}:
            raise ValueError("request_method must be GET or POST")
        if self.request_method == "GET":
            if self.request_body is not None or self.request_content_type is not None:
                raise ValueError("GET response identity must not include request body")
        else:
            if self.request_body is None:
                raise ValueError("POST response identity requires request_body")
            require_bytes(self.request_body, label="request_body")
        require_bytes(self.body, label="response body")
        validate_http_status(self.status_code)
        object.__setattr__(
            self,
            "request_content_type",
            normalize_request_content_type_header(self.request_content_type),
        )
        object.__setattr__(
            self,
            "content_type",
            normalize_content_type_header(self.content_type),
        )
        object.__setattr__(self, "headers", _freeze_headers(self.headers))
        object.__setattr__(self, "cookies", _freeze_cookies(self.cookies))

    def with_content(
        self,
        *,
        body: bytes,
        content_type: str | None = None,
    ) -> FetchedResponse:
        return FetchedResponse(
            requested_url=self.requested_url,
            request_method=self.request_method,
            request_body=self.request_body,
            request_content_type=self.request_content_type,
            body=body,
            status_code=self.status_code,
            content_type=self.content_type if content_type is None else content_type,
            final_url=self.final_url,
            headers=self.headers,
            cookies=self.cookies,
        )


@dataclass(frozen=True, slots=True)
class UrlCandidate:
    url: str
    score: int = 0
    topic_score: int = 0
    uncertainty: int = 100

    def __post_init__(self) -> None:
        require_absolute_http_url(self.url, label="candidate URL")
        for label, value in (
            ("score", self.score),
            ("topic_score", self.topic_score),
            ("uncertainty", self.uncertainty),
        ):
            require_int(value, label=label, minimum=-(2**15), maximum=2**15 - 1)


@dataclass(frozen=True, slots=True)
class UrlScoreState:
    url_id: int
    score: int
    topic_score: int
    uncertainty: int
    score_version: int

    def __post_init__(self) -> None:
        require_int(
            self.url_id,
            label="url_id",
            minimum=-(2**31),
            maximum=2**31 - 1,
        )
        for label, value in (
            ("score", self.score),
            ("topic_score", self.topic_score),
            ("uncertainty", self.uncertainty),
        ):
            require_int(value, label=label, minimum=-(2**15), maximum=2**15 - 1)
        require_int(
            self.score_version,
            label="score_version",
            minimum=0,
            maximum=2**31 - 1,
        )


class UrlScoreConflict(Exception):
    def __init__(
        self,
        *,
        url_id: int,
        expected_score_version: int,
        current: UrlScoreState,
    ) -> None:
        self.url_id = require_int(
            url_id,
            label="url_id",
            minimum=-(2**31),
            maximum=2**31 - 1,
        )
        self.expected_score_version = require_int(
            expected_score_version,
            label="expected_score_version",
            minimum=0,
            maximum=2**31 - 1,
        )
        if type(current) is not UrlScoreState or current.url_id != self.url_id:
            raise TypeError("current score state must match url_id")
        self.current = current
        super().__init__(
            f"URL {self.url_id} score version changed from "
            f"{self.expected_score_version} to {current.score_version}"
        )


class UrlStateAccessError(Exception):
    """The requested URL state is invalid, unavailable, or version-exhausted."""


@dataclass(frozen=True, slots=True)
class UrlSubmissionResult:
    outcome: Literal["inserted", "existing", "rejected", "duplicate"]
    canonical_url: str
    url_id: int | None = None
    duplicate_of: int | None = None

    def __post_init__(self) -> None:
        if self.outcome not in {"inserted", "existing", "rejected", "duplicate"}:
            raise ValueError("unsupported URL submission outcome")
        require_absolute_http_url(self.canonical_url, label="canonical URL")
        if self.url_id is not None:
            require_int(
                self.url_id,
                label="url_id",
                minimum=-(2**31),
                maximum=2**31 - 1,
            )
        if self.outcome in {"inserted", "existing"} and self.url_id is None:
            raise ValueError("accepted URL submission requires url_id")
        if self.outcome == "rejected" and (
            self.url_id is not None or self.duplicate_of is not None
        ):
            raise ValueError("rejected URL submission has no identity")
        if self.outcome == "duplicate":
            require_int(
                self.duplicate_of,
                label="duplicate_of",
                minimum=0,
                maximum=2**31 - 1,
            )
        elif self.duplicate_of is not None:
            raise ValueError("duplicate_of is only valid for duplicate outcomes")


@dataclass(slots=True)
class UrlProcessState:
    _request: ProcessUrlRequest
    fetch_request: FetchRequest | None = None
    response: FetchedResponse | None = None
    decoded_text: str | None = None
    document: object | None = None
    submission_results: list[UrlSubmissionResult] = field(default_factory=list)
    capture_refs: list[CaptureRef] = field(default_factory=list)
    metrics: dict[str, object] = field(default_factory=dict)
    metadata: dict[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if type(self._request) is not ProcessUrlRequest:
            raise TypeError("state request must be ProcessUrlRequest")

    @property
    def request(self) -> ProcessUrlRequest:
        return self._request

    @property
    def url(self) -> str:
        return self._request.url

    def replace_response(self, response: FetchedResponse) -> None:
        if type(response) is not FetchedResponse:
            raise TypeError("response must be FetchedResponse")
        self.response = response
        self.decoded_text = None
        self.document = None


def create_url_process_state(request: ProcessUrlRequest) -> UrlProcessState:
    if type(request) is not ProcessUrlRequest:
        raise TypeError("request must be ProcessUrlRequest")
    return UrlProcessState(request)


def _freeze_headers(value: Mapping[str, str]) -> Mapping[str, str]:
    if not isinstance(value, Mapping):
        raise TypeError("headers must be a mapping")
    result: dict[str, str] = {}
    for name, item in value.items():
        normalized_name = require_text(name, label="header name", max_bytes=256)
        normalized_value = require_text(
            item,
            label=f"header {normalized_name}",
            max_bytes=16_384,
            allow_empty=True,
        )
        result[normalized_name] = normalized_value
    return MappingProxyType(result)


def _freeze_cookies(
    value: tuple[Mapping[str, object], ...],
) -> tuple[Mapping[str, object], ...]:
    if not isinstance(value, tuple):
        raise TypeError("cookies must be a tuple")
    result: list[Mapping[str, object]] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise TypeError("each cookie must be a mapping")
        result.append(MappingProxyType(dict(item)))
    return tuple(result)


__all__ = [
    "FetchRequest",
    "FetchedResponse",
    "ProcessUrlRequest",
    "UrlCandidate",
    "UrlProcessState",
    "UrlScoreConflict",
    "UrlScoreState",
    "UrlStateAccessError",
    "UrlSubmissionResult",
    "create_url_process_state",
]
