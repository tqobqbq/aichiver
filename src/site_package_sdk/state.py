from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Literal

from aichiver.http_content_type import (
    normalize_content_type_header,
    normalize_request_content_type_header,
)
from aichiver.http_content_encoding import decode_http_body
from aichiver.db.enums import UrlKind

from .results import CaptureRef

HttpMethod = Literal["GET", "POST", "HEAD", "OPTIONS", "PUT", "PATCH", "DELETE"]


@dataclass(frozen=True, slots=True)
class FetchRequest:
    url: str
    method: Literal["GET", "POST"] = "GET"
    body: bytes = b""
    content_type: str | None = None
    headers: Mapping[str, str] = field(default_factory=dict)
    cookies: tuple[Mapping[str, object], ...] = ()
    timeout_seconds: float | None = None
    proxy_url: str | None = None
    proxy_route: str | None = None

    def __post_init__(self) -> None:
        if self.method not in {"GET", "POST"} or (
            self.method == "GET" and (self.body or self.content_type is not None)
        ):
            raise ValueError("request must be a GET without a body or a POST")
        object.__setattr__(self, "content_type", normalize_request_content_type_header(self.content_type))
        object.__setattr__(self, "headers", MappingProxyType(dict(self.headers)))
        object.__setattr__(self, "cookies", tuple(MappingProxyType(dict(item)) for item in self.cookies))


@dataclass(frozen=True, slots=True, kw_only=True)
class ProcessUrlRequest(FetchRequest):
    """A complete GET/POST request with its persisted URL and domain identity.

    url_id belongs to GetUrl for GET and PostUrl for POST; only GET participates
    in the URL frontier and its learning observations.
    """

    url_id: int
    apex_domain_id: int
    apex_hostname: str


@dataclass(frozen=True, slots=True)
class FetchedResponse:
    """HTTP entity bytes, or a caller/browser-supplied derived body.

    HTTP captures retain Content-Encoding in body; framing such as chunked
    transfer coding is already removed. Use decoded_body() explicitly for
    parsing. Browser DOM and with_content() bodies have no content encoding.
    challenge_provider names an identified full-page HTTP verification challenge.
    """
    requested_url: str
    request_method: HttpMethod
    request_body: bytes | None
    request_content_type: str | None
    body: bytes
    status_code: int | None
    content_type: str | None
    final_url: str
    headers: Mapping[str, str] = field(default_factory=dict)
    cookies: tuple[Mapping[str, object], ...] = ()
    finished_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    elapsed_ns: int = 0
    content_encoding: str | None = None
    url_kind: UrlKind | None = None
    effective_mime_type: str | None = None
    skip_reason: str | None = None
    challenge_provider: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "request_content_type", normalize_request_content_type_header(self.request_content_type),
        )
        object.__setattr__(self, "content_type", normalize_content_type_header(self.content_type))
        object.__setattr__(self, "headers", MappingProxyType(dict(self.headers)))
        object.__setattr__(self, "cookies", tuple(MappingProxyType(dict(item)) for item in self.cookies))

    def with_content(
        self,
        *,
        body: bytes,
        content_type: str | None = None,
    ) -> FetchedResponse:
        """Return derived, unencoded content without changing this response."""
        kind = self.url_kind
        if content_type is not None and kind in {None, UrlKind.PAGE}:
            from aichiver.url_kinds import kind_from_mime
            kind = kind_from_mime(content_type)
        return FetchedResponse(
            requested_url=self.requested_url,
            request_method=self.request_method,
            request_body=self.request_body,
            request_content_type=self.request_content_type,
            body=body,
            status_code=self.status_code,
            content_type=self.content_type if content_type is None else content_type,
            final_url=self.final_url,
            headers={
                name: value for name, value in self.headers.items()
                if name.casefold() not in {"content-encoding", "content-length"}
            },
            cookies=self.cookies,
            finished_at=self.finished_at,
            elapsed_ns=self.elapsed_ns,
            url_kind=kind,
            effective_mime_type=self.effective_mime_type if content_type is None else normalize_content_type_header(content_type),
            skip_reason=self.skip_reason,
        )

    def decoded_body(self) -> bytes:
        """Return Content-Encoding-decoded bytes for explicit parsing."""
        return decode_http_body(self.body, self.content_encoding)


@dataclass(frozen=True, slots=True)
class LearningPrediction:
    """One read-only page-model estimate, or an explicit unavailable result.

    ``value`` is the probability of any direct relevance, ``percentile`` the share (0–1)
    of the aligned reference sample this page outranks, ``verify`` flags likely positives,
    ``acquisition`` scores active-learning utility (boundary Fisher + dual-view disagreement),
    and ``disagreement`` records |p_dense - p_sparse| for novelty wake-up.
    ``strong`` and ``discovery`` are separate review probabilities, independent of admission policy.
    """

    value: float | None
    percentile: float | None = None
    verify: bool = False
    acquisition: float = 0.0
    disagreement: float = 0.0
    strong: float | None = None
    discovery: float | None = None

    @property
    def weak(self) -> float | None:
        return None if self.value is None or self.strong is None else self.value - self.strong

    @property
    def expected_value(self) -> float | None:
        return None if self.value is None or self.strong is None else 0.4 * self.value + 0.6 * self.strong

    @classmethod
    def unavailable(cls) -> LearningPrediction:
        return cls(None)

    @property
    def available(self) -> bool:
        return self.value is not None


@dataclass(frozen=True, slots=True)
class DiscoveredLinkReference:
    """One discovered target and event-local evidence, never a persistent parent edge.

    ``source`` is the discovering page's estimate from ``learning.predict_page``
    (unavailable when the page could not be scored). ``anchor_text`` is the
    link's visible text, used only for keyword checks.
    """

    url: str
    kind: UrlKind = UrlKind.PAGE
    source: LearningPrediction = LearningPrediction.unavailable()
    anchor_text: str = ""
    presentation_dependency: bool = False


@dataclass(frozen=True, slots=True)
class UrlCandidate:
    url: str
    score: int = 0


@dataclass(frozen=True, slots=True)
class UrlScoreState:
    url_id: int
    score: int
    score_version: int


class UrlScoreConflict(Exception):
    def __init__(self, *, url_id: int, expected_score_version: int, current: UrlScoreState) -> None:
        self.url_id = url_id
        self.expected_score_version = expected_score_version
        self.current = current
        super().__init__(
            f"URL {url_id} score version changed from {expected_score_version} to {current.score_version}"
        )


class UrlStateAccessError(Exception):
    """The requested URL state is invalid or unavailable."""


@dataclass(frozen=True, slots=True)
class UrlSubmissionResult:
    outcome: Literal["inserted", "existing", "rejected", "duplicate"]
    canonical_url: str
    url_id: int | None = None
    duplicate_of: int | None = None


@dataclass(frozen=True, slots=True)
class DiscoverySubmissionResult:
    """Results for one complete discovery helper call."""

    submissions: tuple[UrlSubmissionResult, ...]


@dataclass(slots=True)
class UrlProcessState:
    _request: ProcessUrlRequest
    fetch_request: FetchRequest | None = None
    response: FetchedResponse | None = None
    capture_refs: list[CaptureRef] = field(default_factory=list)

    @property
    def request(self) -> ProcessUrlRequest:
        return self._request

    @property
    def url(self) -> str:
        return self._request.url

    def replace_response(self, response: FetchedResponse) -> None:
        self.response = response


def create_url_process_state(request: ProcessUrlRequest) -> UrlProcessState:
    return UrlProcessState(request)


__all__ = [
    "DiscoverySubmissionResult",
    "FetchRequest",
    "FetchedResponse",
    "DiscoveredLinkReference",
    "LearningPrediction",
    "ProcessUrlRequest",
    "UrlCandidate",
    "UrlProcessState",
    "UrlScoreConflict",
    "UrlScoreState",
    "UrlStateAccessError",
    "UrlSubmissionResult",
    "create_url_process_state",
]
