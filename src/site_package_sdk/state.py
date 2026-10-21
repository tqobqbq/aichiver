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

from .results import CaptureRef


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
    """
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
    finished_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    elapsed_ns: int = 0
    content_encoding: str | None = None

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
        )

    def decoded_body(self) -> bytes:
        """Return Content-Encoding-decoded bytes for explicit parsing."""
        return decode_http_body(self.body, self.content_encoding)


@dataclass(frozen=True, slots=True)
class FeatureVector:
    """Sorted reversible feature keys shared by package and host code."""

    indices: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class HtmlLinkReference:
    """One resolved HTML navigation target and its local evidence."""

    url: str
    features: FeatureVector


@dataclass(frozen=True, slots=True)
class LearningPrediction:
    """One read-only model estimate, or an explicit unavailable result."""

    expected_value: float | None
    model_confidence: float | None
    trust: float
    model_lineage: str | None
    feature_schema_version: int | None
    calibration_contract: str | None
    served_update_counter: int | None
    class_probabilities: tuple[float, float, float] | None = None
    base_class_probabilities: tuple[float, float, float] | None = None
    lexical_score: float = 0.0
    fusion_weight: float = 0.0

    @classmethod
    def unavailable(cls) -> LearningPrediction:
        return cls(None, None, 0.0, None, None, None, None)

    @property
    def available(self) -> bool:
        return self.expected_value is not None


@dataclass(frozen=True, slots=True)
class UrlCandidate:
    url: str
    score: int = 0
    topic_score: int = 0
    one_hop_score: int | None = None
    discovery_score: int | None = None
    uncertainty: int = 100


@dataclass(frozen=True, slots=True)
class UrlScoreState:
    url_id: int
    score: int
    topic_score: int
    one_hop_score: int | None
    uncertainty: int
    score_version: int
    discovery_score: int | None = None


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
    """Results for one complete HTML discovery helper call."""

    submissions: tuple[UrlSubmissionResult, ...]
    selected_index: int | None = None

    @property
    def selected(self) -> UrlSubmissionResult | None:
        index = self.selected_index
        return None if index is None else self.submissions[index]


@dataclass(slots=True)
class UrlProcessState:
    _request: ProcessUrlRequest
    fetch_request: FetchRequest | None = None
    response: FetchedResponse | None = None
    decoded_text: str | None = None
    document: object | None = None
    page_extraction: object | None = None
    page_features: FeatureVector | None = None
    page_prediction: LearningPrediction | None = None
    page_reward: float | None = None
    submission_results: list[UrlSubmissionResult] = field(default_factory=list)
    capture_refs: list[CaptureRef] = field(default_factory=list)
    metrics: dict[str, object] = field(default_factory=dict)
    metadata: dict[str, object] = field(default_factory=dict)

    @property
    def request(self) -> ProcessUrlRequest:
        return self._request

    @property
    def url(self) -> str:
        return self._request.url

    def replace_response(self, response: FetchedResponse) -> None:
        self.response = response
        self.decoded_text = None
        self.document = None
        self.page_extraction = None
        self.page_features = None
        self.page_prediction = None
        self.page_reward = None


def create_url_process_state(request: ProcessUrlRequest) -> UrlProcessState:
    return UrlProcessState(request)


__all__ = [
    "DiscoverySubmissionResult",
    "FetchRequest",
    "FetchedResponse",
    "FeatureVector",
    "HtmlLinkReference",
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
