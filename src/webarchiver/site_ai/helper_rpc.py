"""Invocation-scoped RPC boundary for package platform helpers.

The broker owns no business policy.  A production backend is created for the
current :class:`BrokeredTransaction`, so durable helper effects cannot escape
into another project transaction.  The backend is also responsible for its
network/browser workers and must provide a positive settlement proof.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
import hashlib
import hmac
import json
import logging
import math
import os
from pathlib import Path
import secrets
import socket
import struct
from threading import Condition, Lock, Thread, current_thread
import time
import re
from typing import Protocol
from urllib.parse import urlsplit
from uuid import uuid4

from webarchiver.artifact_locator import unpack_artifact_id
from webarchiver.capture_identity import unpack_capture_id
from webarchiver.route_packages.execution_context import ExecutionFence
from webarchiver.site_ai.db_broker import (
    BackendTerminationUnknown,
    _decode_value,
    _encode_value,
)
from webarchiver.site_ai.db_broker_transaction import BrokeredTransaction
from webarchiver.site_ai.rpc_budget import InvocationRpcBudget, RpcLimitExceeded
from webarchiver.url_identity import canonical_wire_url

_HEADER = struct.Struct("!Q")
_PROTOCOL_VERSION = 1
_LOGGER = logging.getLogger(__name__)
_DIAGNOSTIC_TRACE_LIMIT = 64
_HOST_EFFECT_LEDGER_CALL_LIMIT = 4096
_DIAGNOSTIC_ROUTE_RE = re.compile(
    r"^(?:direct|pool:auto|pool:[0-9a-f]{8,64}|browser:direct)$"
)
_DIAGNOSTIC_MIME_RE = re.compile(r"^[a-z0-9!#$&^_.+-]+/[a-z0-9!#$&^_.+-]+$")
HELPER_METHODS = frozenset(
    {
        "http.get",
        "http.post",
        "browser.fetch",
        "ensure_crawl_plan",
        "submit_url",
        "store_artifact",
        "archive_capture",
    }
)
_NETWORK_HELPER_METHODS = frozenset(
    {"http.get", "http.post", "browser.fetch", "archive_capture"}
)
_HELPER_BACKEND_EFFECT_ISSUER = object()
_HELPER_EFFECT_LEDGER_ISSUER = object()


class PlanInvocationBudgetExhausted(RuntimeError):
    """A host-owned plan slice reached its fetch or elapsed-time ceiling."""


class PlanInvocationBudget:
    """One host-only, monotonic plan budget shared by an invocation and broker."""

    __slots__ = (
        "max_fetches",
        "max_seconds",
        "_clock",
        "_deadline",
        "_exhausted_reason",
        "_fetches",
        "_lock",
    )

    def __init__(
        self,
        *,
        max_fetches: int,
        max_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if (
            isinstance(max_fetches, bool)
            or not isinstance(max_fetches, int)
            or max_fetches <= 0
        ):
            raise ValueError("plan max_fetches must be a positive integer")
        if (
            isinstance(max_seconds, bool)
            or not isinstance(max_seconds, (int, float))
            or not math.isfinite(float(max_seconds))
            or max_seconds <= 0
        ):
            raise ValueError("plan max_seconds must be finite and positive")
        if not callable(clock):
            raise TypeError("plan budget clock must be callable")
        started_at = float(clock())
        if not math.isfinite(started_at):
            raise ValueError("plan budget clock must be finite")
        self.max_fetches = max_fetches
        self.max_seconds = float(max_seconds)
        self._clock = clock
        self._deadline = started_at + self.max_seconds
        self._fetches = 0
        self._exhausted_reason: str | None = None
        self._lock = Lock()

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "PlanInvocationBudget":
        if not isinstance(value, Mapping) or set(value) != {
            "max_fetches",
            "max_seconds",
        }:
            raise ValueError("plan budget must contain max_fetches and max_seconds")
        return cls(
            max_fetches=value["max_fetches"],  # type: ignore[arg-type]
            max_seconds=value["max_seconds"],  # type: ignore[arg-type]
        )

    @property
    def deadline(self) -> float:
        return self._deadline

    @property
    def fetches(self) -> int:
        with self._lock:
            return self._fetches

    @property
    def exhausted(self) -> bool:
        with self._lock:
            return self._exhausted_reason is not None

    @property
    def exhausted_reason(self) -> str | None:
        with self._lock:
            return self._exhausted_reason

    def as_dict(self) -> dict[str, int | float]:
        return {
            "max_fetches": self.max_fetches,
            "max_seconds": self.max_seconds,
        }

    def check_elapsed(self) -> None:
        """Latch elapsed exhaustion before any further helper-side effect."""

        with self._lock:
            self._raise_if_exhausted_locked()
            if float(self._clock()) >= self._deadline:
                self._exhausted_reason = "max_seconds"
                self._raise_if_exhausted_locked()

    def precharge_network_attempt(self) -> None:
        """Charge one candidate-started helper attempt before backend entry."""

        with self._lock:
            self._raise_if_exhausted_locked()
            if float(self._clock()) >= self._deadline:
                self._exhausted_reason = "max_seconds"
                self._raise_if_exhausted_locked()
            if self._fetches >= self.max_fetches:
                self._exhausted_reason = "max_fetches"
                self._raise_if_exhausted_locked()
            self._fetches += 1

    def latch_elapsed_if_due(self) -> bool:
        """Convert an expired host deadline into the stable plan terminal."""

        with self._lock:
            if (
                self._exhausted_reason is None
                and float(self._clock()) >= self._deadline
            ):
                self._exhausted_reason = "max_seconds"
            return self._exhausted_reason == "max_seconds"

    def _raise_if_exhausted_locked(self) -> None:
        if self._exhausted_reason is not None:
            raise PlanInvocationBudgetExhausted(
                f"plan invocation budget exhausted: {self._exhausted_reason}"
            )


@dataclass(frozen=True, slots=True)
class HelperPhaseEvidence:
    """Value-free host evidence for one diagnostic observation phase."""

    attempted_network_calls: int
    successful_network_calls: int

    def __post_init__(self) -> None:
        if (
            type(self.attempted_network_calls) is not int
            or type(self.successful_network_calls) is not int
            or self.attempted_network_calls < 0
            or self.successful_network_calls < 0
            or self.successful_network_calls > self.attempted_network_calls
        ):
            raise ValueError("helper phase evidence is invalid")


@dataclass(frozen=True, slots=True)
class HelperBackendEffect:
    """Exact effect payload produced inside the trusted helper backend."""

    method: str
    requested_url: str | None = None
    final_url: str | None = None
    request_headers: tuple[tuple[str, str], ...] = ()
    status_code: int | None = None
    content_type: str | None = None
    response_body: bytes | None = None
    artifact_id: int | None = None
    capture_kind: str | None = None
    capture_id: int | None = None
    url_id: int | None = None
    request_artifact_id: int | None = None
    response_artifact_id: int | None = None
    plan_id: int | None = None
    entrypoint: str | None = None
    interval_seconds: int | None = None
    apex_domain_id: int | None = None
    submitted_url_id: int | None = None
    persisted_finished_at: datetime | None = None
    issuer: object = None

    def __post_init__(self) -> None:
        if (
            self.issuer is not _HELPER_BACKEND_EFFECT_ISSUER
            or self.method not in HELPER_METHODS
        ):
            raise ValueError("helper backend effect is unavailable")
        _validate_helper_backend_effect(self)

    @property
    def body_bytes(self) -> int | None:
        return None if self.response_body is None else len(self.response_body)

    @property
    def body_sha256(self) -> str | None:
        return (
            None
            if self.response_body is None
            else hashlib.sha256(self.response_body).hexdigest()
        )


@dataclass(frozen=True, slots=True)
class HelperEffectRecord:
    """One monotonic host-only helper attempt and its exact trusted effect."""

    call_index: int
    phase: str
    method: str
    started_at: datetime
    finished_at: datetime
    result: str
    requested_url: str | None
    effect: HelperBackendEffect | None

    def __post_init__(self) -> None:
        if (
            type(self.call_index) is not int
            or not 1 <= self.call_index <= _HOST_EFFECT_LEDGER_CALL_LIMIT
            or not _bounded_effect_token(self.phase, maximum=64)
            or self.method not in HELPER_METHODS
            or type(self.started_at) is not datetime
            or type(self.finished_at) is not datetime
            or self.started_at.tzinfo is None
            or self.finished_at.tzinfo is None
            or self.finished_at < self.started_at
            or not _bounded_effect_token(self.result, maximum=64)
            or (
                self.requested_url is not None
                and not _valid_effect_url(self.requested_url)
            )
            or (self.result != "ok" and self.effect is not None)
            or (
                self.effect is not None
                and self.effect.method != self.method
            )
            or (
                self.method in _NETWORK_HELPER_METHODS
                and self.result == "ok"
                and self.effect is not None
                and (
                    self.requested_url is None
                    or self.effect.requested_url is None
                    or canonical_wire_url(self.requested_url)
                    != canonical_wire_url(self.effect.requested_url)
                )
            )
        ):
            raise ValueError("helper effect record is unavailable")


@dataclass(frozen=True, slots=True)
class HelperEffectLedgerEvidence:
    """Complete bounded ledger frozen only after helper settlement."""

    broker: "InvocationHelperBroker"
    broker_id: str
    backend_id: str
    records: tuple[HelperEffectRecord, ...]
    total_body_bytes: int
    owner_pid: int
    owner_thread: Thread
    issuer: object

    def __post_init__(self) -> None:
        if (
            self.issuer is not _HELPER_EFFECT_LEDGER_ISSUER
            or type(self.broker) is not InvocationHelperBroker
            or self.broker.broker_id != self.broker_id
            or self.broker.backend.backend_id != self.backend_id
            or self.owner_pid != os.getpid()
            or self.owner_thread is not current_thread()
            or self.broker.settlement_proof is None
            or not self.broker.settlement_proof.committable
            or type(self.records) is not tuple
            or len(self.records) > _HOST_EFFECT_LEDGER_CALL_LIMIT
            or tuple(record.call_index for record in self.records)
            != tuple(range(1, len(self.records) + 1))
            or any(type(record) is not HelperEffectRecord for record in self.records)
            or type(self.total_body_bytes) is not int
            or self.total_body_bytes < 0
            or self.total_body_bytes
            != sum(
                0
                if record.effect is None or record.effect.response_body is None
                else len(record.effect.response_body)
                for record in self.records
            )
        ):
            raise ValueError("helper effect ledger evidence is unavailable")


def _validate_helper_backend_effect(effect: HelperBackendEffect) -> None:
    """Reject malformed trusted-backend evidence before it enters a ledger."""

    if (
        not _valid_optional_effect_url(effect.requested_url)
        or not _valid_optional_effect_url(effect.final_url)
        or not _valid_effect_headers(effect.request_headers)
        or not _valid_optional_http_status(effect.status_code)
        or not _valid_optional_effect_text(effect.content_type, maximum=1024)
        or (effect.response_body is not None and type(effect.response_body) is not bytes)
        or not _valid_optional_artifact_id(effect.artifact_id)
        or (
            effect.capture_kind is not None
            and effect.capture_kind not in {"get", "post"}
        )
        or not _valid_optional_capture_id(effect.capture_id)
        or not _valid_optional_database_id(effect.url_id)
        or not _valid_optional_artifact_id(effect.request_artifact_id)
        or not _valid_optional_artifact_id(effect.response_artifact_id)
        or not _valid_optional_database_id(effect.plan_id)
        or not _valid_optional_effect_text(effect.entrypoint, maximum=200)
        or (
            effect.interval_seconds is not None
            and (
                type(effect.interval_seconds) is not int
                or not 1 <= effect.interval_seconds <= 2_147_483_647
            )
        )
        or (
            not _valid_optional_database_id(effect.apex_domain_id)
        )
        or not _valid_optional_database_id(effect.submitted_url_id)
        or (
            effect.persisted_finished_at is not None
            and (
                type(effect.persisted_finished_at) is not datetime
                or effect.persisted_finished_at.tzinfo is None
            )
        )
    ):
        raise ValueError("helper backend effect is unavailable")

    network_only_absent = (
        effect.artifact_id,
        effect.capture_kind,
        effect.capture_id,
        effect.url_id,
        effect.request_artifact_id,
        effect.response_artifact_id,
        effect.plan_id,
        effect.entrypoint,
        effect.interval_seconds,
        effect.apex_domain_id,
        effect.submitted_url_id,
        effect.persisted_finished_at,
    )
    if effect.method in {"http.get", "http.post", "browser.fetch"}:
        valid = bool(
            effect.requested_url is not None
            and effect.final_url is not None
            and effect.response_body is not None
            and all(value is None for value in network_only_absent)
        )
    elif effect.method == "submit_url":
        valid = bool(
            effect.requested_url is not None
            and effect.submitted_url_id is not None
            and effect.final_url is None
            and effect.request_headers == ()
            and effect.status_code is None
            and effect.content_type is None
            and effect.response_body is None
            and all(
                value is None
                for value in (
                    effect.artifact_id,
                    effect.capture_kind,
                    effect.capture_id,
                    effect.url_id,
                    effect.request_artifact_id,
                    effect.response_artifact_id,
                    effect.plan_id,
                    effect.entrypoint,
                    effect.interval_seconds,
                    effect.persisted_finished_at,
                )
            )
        )
    elif effect.method == "ensure_crawl_plan":
        valid = bool(
            effect.plan_id is not None
            and effect.entrypoint is not None
            and effect.interval_seconds is not None
            and effect.requested_url is None
            and effect.final_url is None
            and effect.request_headers == ()
            and effect.status_code is None
            and effect.content_type is None
            and effect.response_body is None
            and all(
                value is None
                for value in (
                    effect.artifact_id,
                    effect.capture_kind,
                    effect.capture_id,
                    effect.url_id,
                    effect.request_artifact_id,
                    effect.response_artifact_id,
                    effect.submitted_url_id,
                    effect.persisted_finished_at,
                )
            )
        )
    elif effect.method == "store_artifact":
        valid = bool(
            effect.response_body is not None
            and effect.artifact_id is not None
            and effect.requested_url is None
            and effect.final_url is None
            and effect.request_headers == ()
            and effect.status_code is None
            and all(
                value is None
                for value in (
                    effect.capture_kind,
                    effect.capture_id,
                    effect.url_id,
                    effect.request_artifact_id,
                    effect.response_artifact_id,
                    effect.plan_id,
                    effect.entrypoint,
                    effect.interval_seconds,
                    effect.submitted_url_id,
                    effect.persisted_finished_at,
                )
            )
        )
    else:
        valid = bool(
            effect.method == "archive_capture"
            and effect.requested_url is not None
            and effect.final_url is not None
            and effect.response_body is not None
            and effect.artifact_id is not None
            and effect.capture_kind in {"get", "post"}
            and effect.capture_id is not None
            and effect.url_id is not None
            and effect.persisted_finished_at is not None
            and effect.plan_id is None
            and effect.entrypoint is None
            and effect.interval_seconds is None
            and effect.submitted_url_id is None
            and (
                (
                    effect.capture_kind == "get"
                    and effect.request_artifact_id is None
                    and effect.response_artifact_id is None
                )
                or (
                    effect.capture_kind == "post"
                    and effect.request_artifact_id is not None
                    and effect.response_artifact_id == effect.artifact_id
                )
            )
        )
    if not valid:
        raise ValueError("helper backend effect is unavailable")


def _valid_optional_database_id(value: object) -> bool:
    return value is None or (
        type(value) is int
        and -(1 << 31) <= value <= (1 << 31) - 1
    )


def _valid_optional_capture_id(value: object) -> bool:
    if value is None:
        return True
    try:
        unpack_capture_id(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return False
    return True


def _valid_optional_artifact_id(value: object) -> bool:
    if value is None:
        return True
    try:
        unpack_artifact_id(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return False
    return True


def _valid_optional_http_status(value: object) -> bool:
    return value is None or (type(value) is int and 100 <= value <= 599)


def _valid_optional_effect_text(value: object, *, maximum: int) -> bool:
    return value is None or (
        type(value) is str
        and 0 < len(value) <= maximum
        and value == value.strip()
        and value.isprintable()
    )


def _bounded_effect_token(value: object, *, maximum: int) -> bool:
    return bool(
        type(value) is str
        and 0 < len(value) <= maximum
        and all(character.isalnum() or character in "._-" for character in value)
    )


def _valid_effect_url(value: object) -> bool:
    if type(value) is not str or not value or len(value.encode("utf-8")) > 16_384:
        return False
    try:
        canonical_wire_url(value)
    except (TypeError, ValueError):
        return False
    return True


def _valid_optional_effect_url(value: object) -> bool:
    return value is None or _valid_effect_url(value)


def _valid_effect_headers(value: object) -> bool:
    if type(value) is not tuple or len(value) > 128:
        return False
    seen: set[str] = set()
    for item in value:
        if type(item) is not tuple or len(item) != 2:
            return False
        name, content = item
        if (
            type(name) is not str
            or type(content) is not str
            or not name
            or len(name) > 256
            or len(content) > 8_192
            or not name.isascii()
            or any(
                not (character.isalnum() or character in "!#$%&'*+-.^_`|~")
                for character in name
            )
            or any(
                ord(character) < 0x20 or 0x7F <= ord(character) <= 0x9F
                for character in content
            )
            or name.casefold() in seen
        ):
            return False
        seen.add(name.casefold())
    return True


class HelperRpcError(RuntimeError):
    """The package/helper capability channel is malformed or unavailable."""


class HelperClosed(HelperRpcError):
    """A package attempted helper work after invocation ingress was sealed."""


HelperLimitExceeded = RpcLimitExceeded


class HelperSettlementError(HelperRpcError):
    """Helper work settled, but the enclosing transaction must roll back."""


class HelperBackendTerminationUnknown(BackendTerminationUnknown):
    """The platform cannot prove an out-of-process helper backend ended."""


class HelperCallError(Exception):
    """A stable, package-visible helper failure without host diagnostics."""

    def __init__(self, code: str, message: str) -> None:
        if not isinstance(code, str) or not code or not code.replace("_", "").isalnum():
            raise ValueError("helper error code must be a simple identifier")
        if not isinstance(message, str) or not message:
            raise ValueError("helper error message must be non-empty")
        self.code = code
        self.public_message = message
        super().__init__(message)


class HelperBrokerState(StrEnum):
    OPEN = "open"
    SEALED = "sealed"
    PROVED = "proved"
    POISONED = "poisoned"
    CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class HelperEndpoint:
    broker_id: str
    socket_path: Path
    token: str


@dataclass(frozen=True, slots=True)
class HelperCommandSliceEvidence:
    """Exact host-only result of one armed qualification command slice."""

    phase: str
    attempted_network_calls: int
    successful_network_calls: int
    network_urls: tuple[str, ...]


@dataclass(slots=True)
class _HostCommandSlice:
    phase: str
    deadline: float
    max_network_attempts: int
    network_attempts: int = 0


@dataclass(frozen=True, slots=True)
class HelperBackendProof:
    backend_id: str
    settled: bool

    def __post_init__(self) -> None:
        if not isinstance(self.backend_id, str) or not self.backend_id:
            raise ValueError("helper backend proof requires an identity")
        if self.settled is not True:
            raise HelperBackendTerminationUnknown(
                "helper backend did not prove settlement"
            )


@dataclass(frozen=True, slots=True)
class HelperSettlementProof:
    broker_id: str
    backend_id: str
    ingress_sealed: bool
    rpc_thread_stopped: bool
    active_requests: int
    had_inflight_at_seal: bool
    call_failed: bool
    plan_budget_exhausted: bool = False

    @property
    def settled(self) -> bool:
        return bool(
            self.ingress_sealed
            and self.rpc_thread_stopped
            and self.active_requests == 0
        )

    @property
    def committable(self) -> bool:
        return bool(
            self.settled
            and not self.had_inflight_at_seal
            and not self.call_failed
            and not self.plan_budget_exhausted
        )

    @property
    def clean_budget_terminal(self) -> bool:
        return bool(
            self.settled
            and not self.had_inflight_at_seal
            and not self.call_failed
            and self.plan_budget_exhausted
        )


@dataclass(frozen=True, slots=True)
class HelperCallDiagnostic:
    """One bounded host-only helper observation.

    The target is represented only by a digest and generic origin/path classes.
    Instances never cross the package RPC or model-visible validation feedback.
    """

    phase: str
    call_index: int
    method: str
    target_sha256: str | None
    target_class: str | None
    route_id: str | None
    requested_timeout_seconds: float | None
    effective_timeout_seconds: float | None
    started_ms: int
    finished_ms: int
    elapsed_ms: int
    result: str
    error_kind: str | None
    http_status: int | None
    content_type: str | None
    body_bytes: int | None

    def as_dict(self) -> dict[str, object]:
        return {
            "phase": self.phase,
            "call_index": self.call_index,
            "method": self.method,
            "target_sha256": self.target_sha256,
            "target_class": self.target_class,
            "route_id": self.route_id,
            "requested_timeout_seconds": self.requested_timeout_seconds,
            "effective_timeout_seconds": self.effective_timeout_seconds,
            "started_ms": self.started_ms,
            "finished_ms": self.finished_ms,
            "elapsed_ms": self.elapsed_ms,
            "result": self.result,
            "error_kind": self.error_kind,
            "http_status": self.http_status,
            "content_type": self.content_type,
            "body_bytes": self.body_bytes,
        }


class TransactionHelperBackend(Protocol):
    """Effectful backend bound to exactly one platform root transaction."""

    @property
    def backend_id(self) -> str: ...

    def invoke(
        self,
        method: str,
        parameters: Mapping[str, object],
        *,
        timeout: float,
        max_response_bytes: int,
    ) -> object: ...

    def close_ingress(self) -> None: ...

    def cancel(self) -> None: ...

    def prove_settled(self, *, timeout: float) -> HelperBackendProof: ...

    def close(self) -> None: ...


TransactionHelperFactory = Callable[
    [BrokeredTransaction, Mapping[str, object], ExecutionFence, int],
    TransactionHelperBackend,
]


class InvocationHelperBroker:
    """One authenticated helper endpoint with explicit seal/drain proof."""

    def __init__(
        self,
        backend: TransactionHelperBackend,
        *,
        deadline: float,
        budget: InvocationRpcBudget,
        apex_hostname: str | None = None,
        plan_budget: PlanInvocationBudget | None = None,
        on_plan_budget_exhausted: Callable[[], object] | None = None,
    ) -> None:
        if (
            isinstance(deadline, bool)
            or not isinstance(deadline, (int, float))
            or not math.isfinite(deadline)
        ):
            raise ValueError("helper deadline must be finite")
        if not isinstance(budget, InvocationRpcBudget):
            raise TypeError("helper broker requires an invocation RPC budget")
        if plan_budget is not None and type(plan_budget) is not PlanInvocationBudget:
            raise TypeError("helper broker plan budget must be host-created")
        if (plan_budget is None) != (on_plan_budget_exhausted is None):
            raise ValueError(
                "helper broker plan budget requires one terminal fence"
            )
        if on_plan_budget_exhausted is not None and not callable(
            on_plan_budget_exhausted
        ):
            raise TypeError("plan budget terminal fence must be callable")
        backend_id = getattr(backend, "backend_id", None)
        if not isinstance(backend_id, str) or not backend_id:
            raise TypeError("helper backend requires a stable identity")
        for name in ("invoke", "close_ingress", "cancel", "prove_settled", "close"):
            if not callable(getattr(backend, name, None)):
                raise TypeError(f"helper backend lacks {name}()")
        self.broker_id = uuid4().hex
        self._owner_pid = os.getpid()
        self._owner_thread = current_thread()
        self.backend = backend
        self.deadline = float(deadline)
        self.budget = budget
        self.plan_budget = plan_budget
        self._on_plan_budget_exhausted = on_plan_budget_exhausted
        self._plan_budget_terminal_fenced = False
        self._condition = Condition()
        self._state = HelperBrokerState.OPEN
        self._ingress_sealed = False
        self._active_requests = 0
        self._had_inflight_at_seal = False
        self._listener: socket.socket | None = None
        self._client: socket.socket | None = None
        self._thread: Thread | None = None
        self._token: str | None = None
        self._proof: HelperSettlementProof | None = None
        self._last_call_id = 0
        self._call_failed = False
        self._network_urls: list[tuple[str, str]] = []
        self._apex_hostname = _diagnostic_apex_hostname(apex_hostname)
        self._diagnostic_phase = "startup"
        self._diagnostic_origin = time.monotonic()
        self._diagnostic_digest_key = secrets.token_bytes(32)
        self._diagnostic_trace: list[HelperCallDiagnostic] = []
        self._diagnostic_trace_dropped = 0
        self._phase_evidence: dict[str, list[int]] = {}
        self._host_command_slice: _HostCommandSlice | None = None
        self._effect_records: list[HelperEffectRecord] = []
        self._effect_total_body_bytes = 0
        self._effect_incomplete = False
        self._effect_overflow = False
        self._effect_frozen = False

    @property
    def state(self) -> HelperBrokerState:
        with self._condition:
            return self._state

    @property
    def settlement_proof(self) -> HelperSettlementProof | None:
        with self._condition:
            return self._proof

    @property
    def network_urls(self) -> tuple[str, ...]:
        """Return bounded host-only evidence of URLs requested by the package."""

        with self._condition:
            phase = self._diagnostic_phase
            return tuple(
                url
                for observed_phase, url in self._network_urls
                if observed_phase == phase
            )

    def reset_network_urls(self) -> None:
        """Start a fresh observation window for a lifecycle phase."""

        with self._condition:
            self._network_urls.clear()

    @property
    def diagnostic_trace(self) -> tuple[dict[str, object], ...]:
        """Return the invocation-only bounded trace without raw targets."""

        with self._condition:
            rows = [item.as_dict() for item in self._diagnostic_trace]
            dropped = self._diagnostic_trace_dropped
        if dropped:
            rows = rows[: _DIAGNOSTIC_TRACE_LIMIT - 1]
            rows.append(
                {
                    "phase": "trace",
                    "call_index": 0,
                    "method": "trace.overflow",
                    "target_sha256": None,
                    "target_class": None,
                    "route_id": None,
                    "requested_timeout_seconds": None,
                    "effective_timeout_seconds": None,
                    "started_ms": 0,
                    "finished_ms": 0,
                    "elapsed_ms": 0,
                    "result": "dropped",
                    "error_kind": None,
                    "http_status": None,
                    "content_type": None,
                    "body_bytes": dropped,
                }
            )
        return tuple(rows)

    def set_diagnostic_phase(self, phase: str) -> None:
        """Label subsequent helper calls with one host-owned lifecycle phase."""

        if not isinstance(phase, str) or not phase or len(phase) > 64:
            raise ValueError("helper diagnostic phase must be bounded text")
        if not all(character.isalnum() or character in "._-" for character in phase):
            raise ValueError("helper diagnostic phase contains invalid characters")
        with self._condition:
            self._diagnostic_phase = phase
            self._phase_evidence[phase] = [0, 0]

    def phase_evidence(self, phase: str) -> HelperPhaseEvidence:
        """Return exact network-attempt evidence for a host-created phase."""

        if not isinstance(phase, str) or not phase or len(phase) > 64:
            raise ValueError("helper diagnostic phase must be bounded text")
        if not all(character.isalnum() or character in "._-" for character in phase):
            raise ValueError("helper diagnostic phase contains invalid characters")
        with self._condition:
            counts = self._phase_evidence.get(phase)
            if counts is None:
                raise LookupError("helper diagnostic phase is unavailable")
            attempted, successful = counts
        return HelperPhaseEvidence(attempted, successful)

    def begin_host_command_slice(
        self,
        *,
        phase: str,
        deadline: float,
        max_network_attempts: int,
    ) -> None:
        """Arm a candidate-inaccessible deadline and network-attempt latch."""

        if (
            self._owner_pid != os.getpid()
            or self._owner_thread is not current_thread()
            or not isinstance(phase, str)
            or not phase
            or isinstance(deadline, bool)
            or not isinstance(deadline, (int, float))
            or not math.isfinite(float(deadline))
            or isinstance(max_network_attempts, bool)
            or not isinstance(max_network_attempts, int)
            or max_network_attempts <= 0
        ):
            raise ValueError("helper command slice is invalid")
        effective_deadline = min(self.deadline, float(deadline))
        with self._condition:
            if (
                self._state is not HelperBrokerState.OPEN
                or self._ingress_sealed
                or self._host_command_slice is not None
                or self._diagnostic_phase != phase
                or effective_deadline <= time.monotonic()
            ):
                raise HelperClosed("helper command slice is unavailable")
            self._host_command_slice = _HostCommandSlice(
                phase=phase,
                deadline=effective_deadline,
                max_network_attempts=max_network_attempts,
            )

    def finish_host_command_slice(
        self,
        *,
        phase: str,
    ) -> HelperCommandSliceEvidence:
        """Atomically close one slice and return only its exact helper facts."""

        if (
            self._owner_pid != os.getpid()
            or self._owner_thread is not current_thread()
        ):
            raise HelperClosed("helper command slice is unavailable")
        with self._condition:
            active, self._host_command_slice = self._host_command_slice, None
            if active is None or active.phase != phase:
                raise HelperClosed("helper command slice is unavailable")
            counts = self._phase_evidence.get(phase)
            urls = tuple(
                url
                for observed_phase, url in self._network_urls
                if observed_phase == phase
            )
            expired = time.monotonic() >= active.deadline
        if expired:
            raise HelperCallError(
                "command_slice_expired",
                "platform helper command expired",
            )
        if counts is None:
            raise HelperCallError(
                "command_slice_unavailable",
                "platform helper command is unavailable",
            )
        return HelperCommandSliceEvidence(
            phase=phase,
            attempted_network_calls=counts[0],
            successful_network_calls=counts[1],
            network_urls=urls,
        )

    def freeze_host_effect_ledger(self) -> HelperEffectLedgerEvidence:
        """Freeze the complete private ledger after exact helper settlement."""

        if (
            self._owner_pid != os.getpid()
            or self._owner_thread is not current_thread()
        ):
            raise HelperSettlementError(
                "helper effect ledger cannot be frozen"
            )
        with self._condition:
            proof = self._proof
            if (
                self._effect_frozen
                or proof is None
                or not proof.committable
                or self._active_requests != 0
                or self._effect_incomplete
                or self._effect_overflow
                or len(self._effect_records) != self._last_call_id
            ):
                raise HelperSettlementError(
                    "helper effect ledger cannot be frozen"
                )
            self._effect_frozen = True
            records = tuple(self._effect_records)
            total_body_bytes = self._effect_total_body_bytes
        return HelperEffectLedgerEvidence(
            broker=self,
            broker_id=self.broker_id,
            backend_id=self.backend.backend_id,
            records=records,
            total_body_bytes=total_body_bytes,
            owner_pid=os.getpid(),
            owner_thread=current_thread(),
            issuer=_HELPER_EFFECT_LEDGER_ISSUER,
        )

    def listen(self, directory: str | Path) -> HelperEndpoint:
        root = Path(os.path.abspath(os.fspath(Path(directory).expanduser())))
        root.mkdir(mode=0o711, parents=True, exist_ok=False)
        if root.is_symlink() or not root.is_dir():
            raise HelperSettlementError("helper endpoint root is not a plain directory")
        path = root / "helper.sock"
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(os.fspath(path))
            os.chmod(path, 0o666)
            listener.listen(1)
        except BaseException:
            listener.close()
            raise
        token = secrets.token_urlsafe(32)
        with self._condition:
            if self._listener is not None or self._ingress_sealed:
                listener.close()
                raise RuntimeError("helper broker endpoint already exists")
            self._listener = listener
            self._token = token
            listener.settimeout(0.1)
            thread = Thread(
                target=self._serve,
                name=f"site-ai-helper-{self.broker_id}",
                daemon=True,
            )
            self._thread = thread
            thread.start()
        return HelperEndpoint(self.broker_id, path, token)

    def seal(self) -> None:
        with self._condition:
            if self._ingress_sealed:
                return
            self._ingress_sealed = True
            if self._state is HelperBrokerState.OPEN:
                self._state = HelperBrokerState.SEALED
            self._had_inflight_at_seal = self._active_requests != 0
            self._host_command_slice = None
            listener, self._listener = self._listener, None
            client = self._client
            active = self._active_requests != 0
            self._condition.notify_all()
        failures: list[BaseException] = []
        _capture(failures, self.backend.close_ingress)
        _close_socket(listener)
        if client is not None:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if active:
            _capture(failures, self.backend.cancel)
        if failures:
            self._poison()
        _raise_failures("helper ingress sealing failed", failures)

    def prove_settled(self, *, timeout: float) -> HelperSettlementProof:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise TypeError("helper drain timeout must be numeric")
        with self._condition:
            if self._proof is not None:
                return self._require_settled(self._proof)
        deadline = time.monotonic() + max(0.0, float(timeout))
        failures: list[BaseException] = []
        _capture(failures, self.seal)
        if failures:
            self._poison()
        thread = self._thread
        if thread is not None:
            thread.join(max(0.0, deadline - time.monotonic()))
        with self._condition:
            unsettled = (
                thread is not None and thread.is_alive()
            ) or self._active_requests != 0
        if unsettled:
            try:
                self.backend.cancel()
            except BaseException as exc:
                self._poison()
                raise HelperBackendTerminationUnknown(
                    "helper backend cancellation could not be proved"
                ) from exc
            if thread is not None:
                thread.join(max(0.0, deadline - time.monotonic()))
        remaining = max(0.0, deadline - time.monotonic())
        try:
            backend_proof = self.backend.prove_settled(timeout=remaining)
        except HelperBackendTerminationUnknown:
            self._poison()
            raise
        except BaseException as exc:
            self._poison()
            raise HelperBackendTerminationUnknown(
                "helper backend settlement could not be proved"
            ) from exc
        if not isinstance(backend_proof, HelperBackendProof):
            self._poison()
            raise HelperBackendTerminationUnknown(
                "helper backend returned no verifiable settlement proof"
            )
        if backend_proof.backend_id != self.backend.backend_id:
            self._poison()
            raise HelperBackendTerminationUnknown(
                "helper backend settlement identity changed"
            )
        with self._condition:
            stopped = thread is None or not thread.is_alive()
            if not stopped or self._active_requests:
                self._state = HelperBrokerState.POISONED
                raise HelperBackendTerminationUnknown(
                    "helper RPC backend remained active after cancellation"
                )
            proof = HelperSettlementProof(
                broker_id=self.broker_id,
                backend_id=backend_proof.backend_id,
                ingress_sealed=self._ingress_sealed,
                rpc_thread_stopped=stopped,
                active_requests=self._active_requests,
                had_inflight_at_seal=self._had_inflight_at_seal,
                call_failed=self._call_failed,
                plan_budget_exhausted=bool(
                    self.plan_budget is not None and self.plan_budget.exhausted
                ),
            )
            self._proof = proof
            self._state = HelperBrokerState.PROVED
            return self._require_settled(proof)

    def close(self) -> None:
        failures: list[BaseException] = []
        _capture(failures, self.seal)
        with self._condition:
            listener, self._listener = self._listener, None
            client, self._client = self._client, None
            if self._state is not HelperBrokerState.POISONED:
                self._state = HelperBrokerState.CLOSED
            self._condition.notify_all()
        _close_socket(listener)
        _close_socket(client)
        _capture(failures, self.backend.close)
        _raise_failures("helper broker cleanup failed", failures)

    def _serve(self) -> None:
        listener = self._listener
        if listener is None:
            return
        client: socket.socket | None = None
        try:
            client = self._accept(listener)
            if client is None:
                return
            client.settimeout(_remaining(self.deadline))
            with self._condition:
                if self._state is not HelperBrokerState.OPEN:
                    return
                self._client = client
            hello = _recv_frame(client, self.budget)
            if hello != {
                "op": "hello",
                "version": _PROTOCOL_VERSION,
                "token": self._token,
            }:
                raise HelperRpcError("invalid helper endpoint capability")
            _send_frame(
                client,
                {"ok": True, "version": _PROTOCOL_VERSION},
                self.budget,
            )
            while True:
                request = _recv_frame(client, self.budget, allow_eof=True)
                if request is None:
                    return
                with self._condition:
                    if self._state is not HelperBrokerState.OPEN:
                        raise HelperClosed("helper ingress is sealed")
                    self._active_requests += 1
                try:
                    response = self._dispatch(request)
                    _send_frame(client, response, self.budget)
                finally:
                    with self._condition:
                        self._active_requests -= 1
                        self._condition.notify_all()
        except HelperClosed:
            return
        except BaseException:
            self._poison()
        finally:
            _close_socket(client)
            _close_socket(listener)
            with self._condition:
                self._client = None
                self._listener = None
                self._condition.notify_all()

    def _accept(self, listener: socket.socket) -> socket.socket | None:
        """Accept without relying on cross-thread ``close()`` as a wakeup."""

        while True:
            with self._condition:
                if self._state is not HelperBrokerState.OPEN:
                    return None
            if self.deadline <= time.monotonic():
                raise HelperRpcError("helper endpoint handshake timed out")
            try:
                client, _address = listener.accept()
                return client
            except socket.timeout:
                continue
            except OSError:
                with self._condition:
                    if self._state is not HelperBrokerState.OPEN:
                        return None
                raise

    def _dispatch(self, request: object) -> dict[str, object]:
        if not isinstance(request, dict) or set(request) != {
            "op",
            "id",
            "method",
            "parameters",
        }:
            raise HelperRpcError("invalid helper request envelope")
        if request.get("op") != "call":
            raise HelperRpcError("invalid helper request operation")
        call_id = request.get("id")
        if (
            isinstance(call_id, bool)
            or not isinstance(call_id, int)
            or call_id != self._last_call_id + 1
        ):
            raise HelperRpcError("helper call id is not monotonic")
        method = request.get("method")
        if not isinstance(method, str) or method not in HELPER_METHODS:
            raise HelperRpcError("unknown helper method")
        parameters = _decode_value(request.get("parameters"))
        if not isinstance(parameters, dict) or not all(
            isinstance(key, str) for key in parameters
        ):
            raise HelperRpcError("helper parameters must be an object")
        self._last_call_id = call_id
        network_url = (
            parameters.get("url") if method in _NETWORK_HELPER_METHODS else None
        )
        started = time.monotonic()
        started_at = datetime.now(UTC)
        with self._condition:
            diagnostic_phase = self._diagnostic_phase
        backend_timeout: float | None = None
        try:
            slice_deadline, slice_charged = self._admit_host_command_call(
                phase=diagnostic_phase,
                network=method in _NETWORK_HELPER_METHODS,
            )
            if self.plan_budget is not None:
                if method in _NETWORK_HELPER_METHODS:
                    self.plan_budget.precharge_network_attempt()
                else:
                    self.plan_budget.check_elapsed()
            if method in _NETWORK_HELPER_METHODS and not slice_charged:
                with self._condition:
                    counts = self._phase_evidence.setdefault(
                        diagnostic_phase, [0, 0]
                    )
                    counts[0] += 1
            effective_deadline = self.deadline
            if slice_deadline is not None:
                effective_deadline = min(effective_deadline, slice_deadline)
            backend_timeout = _remaining(effective_deadline)
            value = self.backend.invoke(
                method,
                parameters,
                timeout=backend_timeout,
                max_response_bytes=_success_value_budget(
                    call_id,
                    self.budget.remaining,
                ),
            )
            self._record_host_effect(
                call_id=call_id,
                phase=diagnostic_phase,
                method=method,
                parameters=parameters,
                started_at=started_at,
                result="ok",
                successful=True,
            )
            if _successful_network_result(network_url, value):
                # This remains in the host broker only. It is used by the
                # frozen validation gate and is never serialized to the model.
                with self._condition:
                    self._phase_evidence[diagnostic_phase][1] += 1
                    if len(self._network_urls) < 64:
                        self._network_urls.append(
                            (diagnostic_phase, network_url[:4096])
                        )
            self._record_diagnostic(
                phase=diagnostic_phase,
                call_id=call_id,
                method=method,
                parameters=parameters,
                backend_timeout=backend_timeout,
                started=started,
                result="ok",
                value=value,
            )
            return {
                "ok": True,
                "id": call_id,
                "value": _encode_value(value),
            }
        except PlanInvocationBudgetExhausted as exc:
            try:
                self._fence_plan_budget_terminal()
            except BaseException as fence_error:
                self._record_host_effect(
                    call_id=call_id,
                    phase=diagnostic_phase,
                    method=method,
                    parameters=parameters,
                    started_at=started_at,
                    result="platform_helper_failed",
                    successful=False,
                )
                self._record_diagnostic(
                    phase=diagnostic_phase,
                    call_id=call_id,
                    method=method,
                    parameters=parameters,
                    backend_timeout=backend_timeout,
                    started=started,
                    result="platform_helper_failed",
                    error=fence_error,
                )
                _LOGGER.error(
                    "Site-AI plan budget terminal fence failed; error_kind=%s",
                    type(fence_error).__name__,
                )
                self._poison()
                return {
                    "ok": False,
                    "id": call_id,
                    "error": "platform_helper_failed",
                    "message": "platform helper failed",
                }
            self._record_host_effect(
                call_id=call_id,
                phase=diagnostic_phase,
                method=method,
                parameters=parameters,
                started_at=started_at,
                result="plan_budget_exhausted",
                successful=False,
            )
            self._record_diagnostic(
                phase=diagnostic_phase,
                call_id=call_id,
                method=method,
                parameters=parameters,
                backend_timeout=backend_timeout,
                started=started,
                result="plan_budget_exhausted",
                error=exc,
            )
            return {
                "ok": False,
                "id": call_id,
                "error": "plan_budget_exhausted",
                "message": "plan invocation budget is exhausted",
            }
        except HelperCallError as exc:
            self._record_host_effect(
                call_id=call_id,
                phase=diagnostic_phase,
                method=method,
                parameters=parameters,
                started_at=started_at,
                result=exc.code,
                successful=False,
            )
            self._record_diagnostic(
                phase=diagnostic_phase,
                call_id=call_id,
                method=method,
                parameters=parameters,
                backend_timeout=backend_timeout,
                started=started,
                result=exc.code,
                error=exc,
            )
            return {
                "ok": False,
                "id": call_id,
                "error": exc.code,
                "message": exc.public_message,
            }
        except BaseException as exc:
            self._record_host_effect(
                call_id=call_id,
                phase=diagnostic_phase,
                method=method,
                parameters=parameters,
                started_at=started_at,
                result="platform_helper_failed",
                successful=False,
            )
            self._record_diagnostic(
                phase=diagnostic_phase,
                call_id=call_id,
                method=method,
                parameters=parameters,
                backend_timeout=backend_timeout,
                started=started,
                result="platform_helper_failed",
                error=exc,
            )
            _LOGGER.error(
                "Site-AI helper backend call failed; method=%s error_kind=%s",
                method,
                type(exc).__name__,
            )
            self._poison()
            return {
                "ok": False,
                "id": call_id,
                "error": "platform_helper_failed",
                "message": "platform helper failed",
            }

    def _record_host_effect(
        self,
        *,
        call_id: int,
        phase: str,
        method: str,
        parameters: Mapping[str, object],
        started_at: datetime,
        result: str,
        successful: bool,
    ) -> None:
        effect: HelperBackendEffect | None = None
        incomplete = False
        if successful:
            take = getattr(self.backend, "take_host_effect", None)
            if not callable(take):
                incomplete = True
            else:
                try:
                    candidate = take()
                except BaseException:
                    candidate = None
                if (
                    type(candidate) is not HelperBackendEffect
                    or candidate.method != method
                ):
                    incomplete = True
                else:
                    effect = candidate
        else:
            clear = getattr(self.backend, "take_host_effect", None)
            if callable(clear):
                try:
                    clear()
                except BaseException:
                    incomplete = True
        requested_url: str | None = None
        if method in _NETWORK_HELPER_METHODS:
            try:
                requested_url = canonical_wire_url(parameters.get("url"))
            except (TypeError, ValueError):
                incomplete = True
        finished_at = datetime.now(UTC)
        body_bytes = (
            0
            if effect is None or effect.response_body is None
            else len(effect.response_body)
        )
        record = HelperEffectRecord(
            call_index=call_id,
            phase=phase,
            method=method,
            started_at=started_at,
            finished_at=finished_at,
            result=result,
            requested_url=requested_url,
            effect=effect,
        )
        with self._condition:
            if (
                len(self._effect_records) >= _HOST_EFFECT_LEDGER_CALL_LIMIT
                or self._effect_total_body_bytes + body_bytes > self.budget.limit
            ):
                self._effect_overflow = True
                return
            if call_id != len(self._effect_records) + 1:
                self._effect_incomplete = True
                return
            self._effect_records.append(record)
            self._effect_total_body_bytes += body_bytes
            self._effect_incomplete = self._effect_incomplete or incomplete

    def _admit_host_command_call(
        self,
        *,
        phase: str,
        network: bool,
    ) -> tuple[float | None, bool]:
        """Check the active host slice and precharge before backend entry."""

        with self._condition:
            active = self._host_command_slice
            if active is None:
                return None, False
            if active.phase != phase:
                raise HelperCallError(
                    "command_slice_unavailable",
                    "platform helper command is unavailable",
                )
            if time.monotonic() >= active.deadline:
                raise HelperCallError(
                    "command_slice_expired",
                    "platform helper command expired",
                )
            if not network:
                return active.deadline, False
            counts = self._phase_evidence.setdefault(phase, [0, 0])
            counts[0] += 1
            active.network_attempts += 1
            if active.network_attempts > active.max_network_attempts:
                raise HelperCallError(
                    "command_slice_attempt_limit",
                    "platform helper command attempt limit was exceeded",
                )
            return active.deadline, True

    def _fence_plan_budget_terminal(self) -> None:
        """Seal candidate DB ingress before it can observe budget exhaustion."""

        with self._condition:
            if self._plan_budget_terminal_fenced:
                return
            self._plan_budget_terminal_fenced = True
        callback = self._on_plan_budget_exhausted
        if callback is None:
            raise RuntimeError("plan budget terminal fence is unavailable")
        callback()

    def _record_diagnostic(
        self,
        *,
        phase: str,
        call_id: int,
        method: str,
        parameters: Mapping[str, object],
        backend_timeout: float | None,
        started: float,
        result: str,
        value: object = None,
        error: BaseException | None = None,
    ) -> None:
        try:
            finished = time.monotonic()
            target_sha256, target_class = _diagnostic_target(
                parameters.get("url"),
                apex_hostname=self._apex_hostname,
                digest_key=self._diagnostic_digest_key,
            )
            requested_timeout = _diagnostic_timeout(parameters.get("timeout"))
            effective_timeout = _effective_diagnostic_timeout(
                requested_timeout,
                backend_timeout,
            )
            status, content_type, body_bytes = _diagnostic_response(value)
            item = HelperCallDiagnostic(
                phase=phase,
                call_index=call_id,
                method=method,
                target_sha256=target_sha256,
                target_class=target_class,
                route_id=_diagnostic_route_id(self.backend, method),
                requested_timeout_seconds=requested_timeout,
                effective_timeout_seconds=effective_timeout,
                started_ms=max(0, round((started - self._diagnostic_origin) * 1000)),
                finished_ms=max(0, round((finished - self._diagnostic_origin) * 1000)),
                elapsed_ms=max(0, round((finished - started) * 1000)),
                result=result[:64],
                error_kind=None if error is None else type(error).__name__[:100],
                http_status=status,
                content_type=content_type,
                body_bytes=body_bytes,
            )
        except BaseException as exc:
            _LOGGER.warning(
                "Site-AI helper diagnostic trace failed; error_kind=%s",
                type(exc).__name__,
            )
            return
        with self._condition:
            # Reserve one row for a fixed-size overflow summary.
            if len(self._diagnostic_trace) < _DIAGNOSTIC_TRACE_LIMIT - 1:
                self._diagnostic_trace.append(item)
            else:
                self._diagnostic_trace_dropped += 1

    def _poison(self) -> None:
        with self._condition:
            self._call_failed = True
            self._state = HelperBrokerState.POISONED
            self._condition.notify_all()

    @staticmethod
    def _require_settled(proof: HelperSettlementProof) -> HelperSettlementProof:
        if not proof.settled:
            raise HelperBackendTerminationUnknown(
                "helper RPC or backend settlement could not be proved"
            )
        return proof


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise HelperCallError("deadline_exceeded", "helper deadline exceeded")
    return remaining


def _successful_network_result(url: object, value: object) -> bool:
    if not isinstance(url, str) or not url or not isinstance(value, dict):
        return False
    status = value.get("status_code", value.get("http_status"))
    return (
        isinstance(status, int) and not isinstance(status, bool) and 200 <= status < 300
    )


def _diagnostic_apex_hostname(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError("helper diagnostic apex hostname must be text or None")
    hostname = value.strip().rstrip(".").casefold()
    if len(hostname) > 253 or any(
        not label or len(label) > 63 for label in hostname.split(".")
    ):
        raise ValueError("helper diagnostic apex hostname is invalid")
    return hostname


def _diagnostic_target(
    value: object,
    *,
    apex_hostname: str | None,
    digest_key: bytes,
) -> tuple[str | None, str | None]:
    if not isinstance(value, str) or not value:
        return None, None
    try:
        canonical = canonical_wire_url(value)
    except (TypeError, ValueError):
        canonical = value.strip()
    digest = hmac.new(
        digest_key,
        canonical.encode("utf-8", errors="surrogatepass"),
        hashlib.sha256,
    ).hexdigest()
    try:
        parsed = urlsplit(canonical)
        hostname = (parsed.hostname or "").rstrip(".").casefold()
        path = parsed.path.casefold()
    except (TypeError, ValueError):
        return digest, "invalid"
    if not hostname:
        origin_class = "invalid"
    elif apex_hostname is not None and (
        hostname == apex_hostname or hostname.endswith(f".{apex_hostname}")
    ):
        origin_class = "target_origin"
    else:
        origin_class = "cross_origin"
    suffix = path.rsplit("/", 1)[-1].rsplit(".", 1)
    extension = suffix[-1] if len(suffix) == 2 else ""
    if extension in {
        "avif",
        "gif",
        "jpeg",
        "jpg",
        "m4a",
        "mp3",
        "mp4",
        "png",
        "webm",
        "webp",
        "zip",
    }:
        path_class = "media"
    elif "/api/" in path or path.startswith("/api") or "/ajax/" in path:
        path_class = "api"
    elif "/tags/" in path or "/search" in path or "/listing" in path:
        path_class = "listing"
    elif any(segment.isdigit() for segment in path.split("/") if segment):
        path_class = "detail"
    elif path in {"", "/"}:
        path_class = "root"
    else:
        path_class = "other"
    return digest, f"{origin_class}:{path_class}"


def _diagnostic_timeout(value: object) -> float | None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        return None
    return round(float(value), 6)


def _effective_diagnostic_timeout(
    requested: float | None,
    backend: float | None,
) -> float | None:
    if backend is None or not math.isfinite(backend) or backend <= 0:
        return None
    return round(
        min(float(backend), requested) if requested is not None else float(backend), 6
    )


def _diagnostic_route_id(backend: object, method: str) -> str | None:
    value: object = None
    resolver = getattr(backend, "diagnostic_route_id", None)
    try:
        if callable(resolver):
            value = resolver(method)
        else:
            value = getattr(backend, "route_id", None)
    except BaseException:
        return None
    if not isinstance(value, str) or not value or len(value) > 64:
        return None
    if _DIAGNOSTIC_ROUTE_RE.fullmatch(value) is None:
        return None
    return value


def _diagnostic_response(
    value: object,
) -> tuple[int | None, str | None, int | None]:
    if not isinstance(value, Mapping):
        return None, None, None
    status = value.get("status_code", value.get("http_status"))
    if isinstance(status, bool) or not isinstance(status, int):
        status = None
    content_type = _diagnostic_content_type(value.get("content_type"))
    body = value.get("body")
    body_bytes = len(body) if isinstance(body, bytes) else None
    return status, content_type, body_bytes


def _diagnostic_content_type(value: object) -> str | None:
    """Keep only a bounded MIME token from an untrusted response header."""

    if not isinstance(value, str):
        return None
    token = value.split(";", 1)[0].strip().casefold()
    if len(token) > 127 or _DIAGNOSTIC_MIME_RE.fullmatch(token) is None:
        return None
    return token


def _success_value_budget(call_id: int, remaining: int) -> int:
    envelope = _json_bytes({"ok": True, "id": call_id, "value": None})
    available = remaining - (len(envelope) - len(b"null"))
    if available <= 0:
        raise HelperCallError(
            "rpc_limit",
            "helper response budget is exhausted",
        )
    return available


def _json_bytes(message: object) -> bytes:
    return json.dumps(
        message,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _send_frame(
    channel: socket.socket,
    message: object,
    budget: InvocationRpcBudget,
) -> None:
    payload = _json_bytes(message)
    budget.consume(len(payload))
    channel.sendall(_HEADER.pack(len(payload)) + payload)


def _recv_frame(
    channel: socket.socket,
    budget: InvocationRpcBudget,
    *,
    allow_eof: bool = False,
) -> object | None:
    try:
        header = _recv_exact(channel, _HEADER.size)
    except EOFError:
        if allow_eof:
            return None
        raise
    (size,) = _HEADER.unpack(header)
    budget.consume(size)
    payload = _recv_exact(channel, size)
    try:
        return json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HelperRpcError("helper RPC contains invalid JSON") from exc


def _recv_exact(channel: socket.socket, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = channel.recv(remaining)
        if not chunk:
            if not chunks:
                raise EOFError
            raise HelperRpcError("helper channel closed mid-frame")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _close_socket(channel: socket.socket | None) -> None:
    if channel is None:
        return
    try:
        channel.close()
    except OSError:
        pass


def _capture(failures: list[BaseException], operation: Callable[[], object]) -> None:
    try:
        operation()
    except BaseException as exc:
        failures.append(exc)


def _raise_failures(message: str, failures: list[BaseException]) -> None:
    if not failures:
        return
    if len(failures) == 1:
        failure = failures[0]
        raise failure.with_traceback(failure.__traceback__)
    if all(isinstance(failure, Exception) for failure in failures):
        raise ExceptionGroup(
            message,
            [failure for failure in failures if isinstance(failure, Exception)],
        )
    raise BaseExceptionGroup(message, failures)


__all__ = [
    "HELPER_METHODS",
    "HelperBackendProof",
    "HelperBackendTerminationUnknown",
    "HelperCallDiagnostic",
    "HelperCommandSliceEvidence",
    "HelperBrokerState",
    "HelperCallError",
    "HelperClosed",
    "HelperEndpoint",
    "HelperLimitExceeded",
    "HelperPhaseEvidence",
    "HelperRpcError",
    "HelperSettlementError",
    "HelperSettlementProof",
    "InvocationHelperBroker",
    "InvocationRpcBudget",
    "PlanInvocationBudget",
    "PlanInvocationBudgetExhausted",
    "TransactionHelperBackend",
    "TransactionHelperFactory",
]
