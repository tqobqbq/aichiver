from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import ClassVar, Literal

from aichiver.capture.base import validate_http_status
from aichiver.fixed_point import require_unit_interval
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


def _optional_smallint(value: object, *, label: str) -> int | None:
    if value is None:
        return None
    return require_int(value, label=label, minimum=-(2**15), maximum=2**15 - 1)


def _optional_bounded_text(
    value: object,
    *,
    label: str,
    max_bytes: int,
) -> str | None:
    if value is None:
        return None
    normalized = require_text(value, label=label, max_bytes=max_bytes)
    if normalized != normalized.strip():
        raise ValueError(f"{label} must not have surrounding whitespace")
    return normalized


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
class FeatureVector:
    """Canonical bounded sparse features shared by package and host code."""

    DIMENSION: ClassVar[int] = 2**22
    MAX_INDICES: ClassVar[int] = 4_096
    MAX_BYTES: ClassVar[int] = 16 * 1_024

    indices: tuple[int, ...]

    def __post_init__(self) -> None:
        if type(self.indices) is not tuple:
            raise TypeError("feature indices must be a tuple")
        if len(self.indices) > self.MAX_INDICES:
            raise ValueError(
                f"feature vector exceeds {self.MAX_INDICES} indices"
            )
        if len(self.indices) * 4 > self.MAX_BYTES:
            raise ValueError(f"feature vector exceeds {self.MAX_BYTES} bytes")
        previous = -1
        for index in self.indices:
            require_int(
                index,
                label="feature index",
                minimum=0,
                maximum=self.DIMENSION - 1,
            )
            if index <= previous:
                raise ValueError(
                    "feature indices must be strictly increasing and unique"
                )
            previous = index


@dataclass(frozen=True, slots=True)
class HtmlLinkReference:
    """One resolved HTML navigation target and its bounded local evidence."""

    url: str
    features: FeatureVector

    def __post_init__(self) -> None:
        require_absolute_http_url(self.url, label="HTML link URL")
        if type(self.features) is not FeatureVector:
            raise TypeError("HTML link features must be FeatureVector")


@dataclass(frozen=True, slots=True)
class LearningPrediction:
    """One read-only model estimate, or an explicit unavailable result."""

    MODEL_LINEAGE_MAX_BYTES: ClassVar[int] = 128
    CALIBRATION_CONTRACT_MAX_BYTES: ClassVar[int] = 128

    expected_value: float | None
    model_confidence: float | None
    trust: float
    model_lineage: str | None
    feature_schema_version: int | None
    calibration_contract: str | None
    served_update_counter: int | None

    def __post_init__(self) -> None:
        trust = require_unit_interval(self.trust, label="prediction trust")
        object.__setattr__(self, "trust", trust)
        value = self.expected_value
        confidence = self.model_confidence
        if value is not None:
            object.__setattr__(
                self,
                "expected_value",
                require_unit_interval(
                    value,
                    label="prediction expected_value",
                ),
            )
        if confidence is not None:
            confidence = require_unit_interval(
                confidence,
                label="prediction model_confidence",
            )
            object.__setattr__(self, "model_confidence", confidence)
        lineage = _optional_bounded_text(
            self.model_lineage,
            label="model_lineage",
            max_bytes=self.MODEL_LINEAGE_MAX_BYTES,
        )
        object.__setattr__(self, "model_lineage", lineage)
        calibration = _optional_bounded_text(
            self.calibration_contract,
            label="calibration_contract",
            max_bytes=self.CALIBRATION_CONTRACT_MAX_BYTES,
        )
        object.__setattr__(self, "calibration_contract", calibration)
        schema = self.feature_schema_version
        if schema is not None:
            schema = require_int(
                schema,
                label="feature_schema_version",
                minimum=0,
                maximum=2**31 - 1,
            )
            object.__setattr__(self, "feature_schema_version", schema)
        counter = self.served_update_counter
        if counter is not None:
            counter = require_int(
                counter,
                label="served_update_counter",
                minimum=0,
                maximum=2**63 - 1,
            )
            object.__setattr__(self, "served_update_counter", counter)

        metadata = (confidence, lineage, schema, calibration, counter)
        if value is None:
            if trust != 0.0 or any(item is not None for item in metadata):
                raise ValueError(
                    "unavailable prediction requires trust=0 and no model metadata"
                )
        elif any(item is None for item in metadata):
            raise ValueError("available prediction requires complete model metadata")

    @classmethod
    def unavailable(cls) -> LearningPrediction:
        return cls(
            expected_value=None,
            model_confidence=None,
            trust=0.0,
            model_lineage=None,
            feature_schema_version=None,
            calibration_contract=None,
            served_update_counter=None,
        )

    @property
    def available(self) -> bool:
        return self.expected_value is not None


@dataclass(frozen=True, slots=True)
class UrlCandidate:
    url: str
    score: int = 0
    topic_score: int = 0
    one_hop_score: int | None = None
    uncertainty: int = 100

    def __post_init__(self) -> None:
        require_absolute_http_url(self.url, label="candidate URL")
        for label, value in (
            ("score", self.score),
            ("topic_score", self.topic_score),
            ("uncertainty", self.uncertainty),
        ):
            require_int(value, label=label, minimum=-(2**15), maximum=2**15 - 1)
        _optional_smallint(self.one_hop_score, label="one_hop_score")


@dataclass(frozen=True, slots=True)
class UrlScoreState:
    url_id: int
    score: int
    topic_score: int
    one_hop_score: int | None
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
        _optional_smallint(self.one_hop_score, label="one_hop_score")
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


@dataclass(frozen=True, slots=True)
class DiscoverySubmissionResult:
    """Bounded results for one complete HTML discovery helper call."""

    MAX_SUBMISSIONS: ClassVar[int] = 1_024
    MAX_CANONICAL_URL_BYTES: ClassVar[int] = 1 * 1_024 * 1_024

    submissions: tuple[UrlSubmissionResult, ...]
    selected_index: int | None = None

    def __post_init__(self) -> None:
        if type(self.submissions) is not tuple:
            raise TypeError("discovery submissions must be a tuple")
        if len(self.submissions) > self.MAX_SUBMISSIONS:
            raise ValueError(
                f"discovery result exceeds {self.MAX_SUBMISSIONS} submissions"
            )
        encoded_url_bytes = 0
        for item in self.submissions:
            if type(item) is not UrlSubmissionResult:
                raise TypeError(
                    "discovery submissions must be UrlSubmissionResult items"
                )
            encoded_url_bytes += len(item.canonical_url.encode("utf-8"))
        if encoded_url_bytes > self.MAX_CANONICAL_URL_BYTES:
            raise ValueError(
                "discovery result canonical URLs exceed "
                f"{self.MAX_CANONICAL_URL_BYTES} bytes"
            )

        selected = self.selected_index
        if selected is None:
            return
        require_int(
            selected,
            label="selected_index",
            minimum=0,
            maximum=len(self.submissions) - 1,
        )
        if self.submissions[selected].outcome not in {"inserted", "existing"}:
            raise ValueError(
                "selected_index must identify an accepted URL submission"
            )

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
    page_features: FeatureVector | None = None
    page_prediction: LearningPrediction | None = None
    page_reward: float | None = None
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
        self.page_features = None
        self.page_prediction = None
        self.page_reward = None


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
