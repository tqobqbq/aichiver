"""Durable identity and settlement proofs for capture facts."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import Iterable
from uuid import UUID

from sqlalchemy import case, or_, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.orm import Session

from webarchiver.artifact_identity import ARTIFACT_HASH_BYTES
from webarchiver.artifact_locator import unpack_artifact_id
from webarchiver.capture_identity import (
    CAPTURE_GENERATOR_SLOT,
    CaptureIdParts,
    capture_finished_at,
    next_capture_id_parts,
    unpack_capture_id,
)
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    GetUrl,
    GetUrlState,
    PostCapture,
    PostUrl,
    ProxyEndpoint,
)
from webarchiver.url_identity import (
    canonical_wire_url,
    path_digest,
    reconstruct_persisted_url,
)
from webarchiver.time import validate_project_second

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


def insert_capture(
    db: Session,
    *,
    seed: CaptureIdParts,
    intent: CaptureWriteIntent,
) -> CaptureInsertResult:
    """Insert one Capture, resolving only a primary-key collision.

    PostgreSQL is the sole uniqueness coordinator.  The normal path is one
    ``INSERT .. ON CONFLICT (id) DO NOTHING RETURNING id``; a conflict advances
    only the low 24-bit duration field and never carries into slot or time.
    """

    if not isinstance(db, Session):
        raise TypeError("Capture persistence requires a SQLAlchemy Session")
    if not isinstance(seed, CaptureIdParts):
        raise TypeError("seed must be CaptureIdParts")
    if seed.generator_slot != CAPTURE_GENERATOR_SLOT:
        raise ValueError("production Capture allocation requires generator slot 0")
    if not isinstance(intent, CaptureWriteIntent):
        raise TypeError("intent must be CaptureWriteIntent")

    model = _CAPTURE_MODELS[intent.capture_kind]
    values: dict[str, object] = {
        "url_id": intent.url_id,
        "proxy_endpoint_id": intent.proxy_endpoint_id,
        "http_status": intent.http_status,
        "content_type_code": intent.content_type_code,
        "final_url_override": intent.final_url_override,
    }
    if intent.capture_kind == "post":
        values.update(
            request_artifact_id=intent.request_artifact_id,
            response_artifact_id=intent.response_artifact_id,
        )
    else:
        values["artifact_id"] = intent.response_artifact_id

    candidate = seed
    collisions = 0
    while True:
        capture_id = candidate.capture_id
        statement = (
            postgresql_insert(model)
            .values(id=capture_id, **values)
            .on_conflict_do_nothing(index_elements=[model.id])
            .returning(model.id)
        )
        inserted_id = db.execute(statement).scalar_one_or_none()
        if inserted_id is not None:
            if inserted_id != capture_id:
                raise CapturePersistenceError(
                    "Capture INSERT returned a different identifier"
                )
            return CaptureInsertResult(
                capture_id=capture_id,
                expected_finished_project_second=seed.finished_project_second,
                initial_duration_tick=seed.duration_tick,
                collision_count=collisions,
            )
        candidate = next_capture_id_parts(candidate)
        collisions += 1


def record_get_capture_summary(
    db: Session,
    *,
    url_id: int,
    capture_id: int,
    http_status: int | None,
) -> None:
    """Atomically retain the greatest complete GET Capture for one URL.

    Both summary columns use the same predicate and PostgreSQL evaluates both
    ``SET`` expressions against the row version locked by this statement.  A
    slightly older time-derived Capture ID therefore cannot separate the
    status from its Capture or move the summary backwards.  Updating the row
    even when its values remain unchanged keeps the normal and clock-regressed
    paths to one round trip while making a missing 1:1 state row unambiguous.
    """

    if not isinstance(db, Session):
        raise TypeError("GET Capture summary requires a SQLAlchemy Session")
    normalized_url_id = _required_identifier(url_id, "url_id")
    normalized_capture_id = _required_capture_id(capture_id, "capture_id")
    if http_status is not None and (
        isinstance(http_status, bool)
        or not isinstance(http_status, int)
        or not 100 <= http_status <= 599
    ):
        raise ValueError("http_status must be in 100..599 or None")

    is_newer = or_(
        GetUrlState.last_capture_id.is_(None),
        GetUrlState.last_capture_id < normalized_capture_id,
    )
    statement = (
        update(GetUrlState)
        .where(GetUrlState.url_id == normalized_url_id)
        .values(
            last_capture_id=case(
                (is_newer, normalized_capture_id),
                else_=GetUrlState.last_capture_id,
            ),
            last_http_status=case(
                (is_newer, http_status),
                else_=GetUrlState.last_http_status,
            ),
        )
        .execution_options(synchronize_session=False)
    )
    if db.execute(statement).rowcount != 1:
        raise CapturePersistenceError(
            "GET Capture summary state row is missing or ambiguous: "
            f"url_id={normalized_url_id}"
        )


def capture_write_is_persisted(
    db: Session,
    *,
    result: CaptureInsertResult,
    intent: CaptureWriteIntent,
    expected_url: str | None = None,
    lock_for_settlement: bool = False,
) -> bool:
    """Prove the exact graph intended by one allocation result.

    The same proof is suitable for later reconciliation on a fresh connection.
    A match proves that this candidate graph exists and therefore prevents a
    duplicate retry; it does not turn an indeterminate outer COMMIT into an
    ordinary successful workflow outcome.
    """

    return (
        _reconcile_capture_write(
            db,
            result=result,
            intent=intent,
            expected_url=expected_url,
            lock_for_settlement=lock_for_settlement,
        )
        is CaptureReconciliationStatus.MATCHING
    )


def _reconcile_capture_write(
    db: Session,
    *,
    result: CaptureInsertResult,
    intent: CaptureWriteIntent,
    expected_url: str | None,
    lock_for_settlement: bool,
) -> CaptureReconciliationStatus:
    if not isinstance(result, CaptureInsertResult):
        raise TypeError("result must be CaptureInsertResult")
    if not isinstance(intent, CaptureWriteIntent):
        raise TypeError("intent must be CaptureWriteIntent")
    if not isinstance(lock_for_settlement, bool):
        raise TypeError("lock_for_settlement must be a bool")

    parts = result.parts
    if (
        parts.finished_project_second != result.expected_finished_project_second
        or parts.generator_slot != CAPTURE_GENERATOR_SLOT
        or parts.duration_tick < result.initial_duration_tick
    ):
        return CaptureReconciliationStatus.CONFLICTING

    db.flush()
    model = _CAPTURE_MODELS[intent.capture_kind]
    query = db.query(model).filter(model.id == result.capture_id).populate_existing()
    if lock_for_settlement:
        query = query.with_for_update()
    capture = query.one_or_none()
    if capture is None:
        return CaptureReconciliationStatus.MISSING
    if not _capture_matches_intent(capture, intent):
        return CaptureReconciliationStatus.CONFLICTING

    try:
        complete = capture_is_persisted(
            db,
            capture_kind=intent.capture_kind,
            capture_id=result.capture_id,
            expected_url_id=intent.url_id,
            expected_url=expected_url,
            lock_for_settlement=lock_for_settlement,
        )
    except CaptureIdentityMismatchError:
        return CaptureReconciliationStatus.CONFLICTING
    return (
        CaptureReconciliationStatus.MATCHING
        if complete
        else CaptureReconciliationStatus.INCOMPLETE
    )


def _capture_matches_intent(capture: object, intent: CaptureWriteIntent) -> bool:
    response_field = (
        "response_artifact_id" if intent.capture_kind == "post" else "artifact_id"
    )
    return (
        getattr(capture, "url_id", None) == intent.url_id
        and getattr(capture, response_field, None) == intent.response_artifact_id
        and getattr(capture, "content_type_code", None) == intent.content_type_code
        and getattr(capture, "proxy_endpoint_id", None) == intent.proxy_endpoint_id
        and getattr(capture, "http_status", None) == intent.http_status
        and getattr(capture, "final_url_override", None) == intent.final_url_override
        and (
            intent.capture_kind == "get"
            or getattr(capture, "request_artifact_id", None)
            == intent.request_artifact_id
        )
    )


def capture_is_persisted(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
    expected_url_id: int | None = None,
    expected_url: str | None = None,
    lock_for_settlement: bool = False,
) -> bool:
    """Verify one complete capture graph and, optionally, its requested URL."""

    kind = _capture_kind(capture_kind)
    normalized_id = _capture_id_or_none(capture_id)
    if normalized_id is None:
        return False
    db.flush()
    key = (kind, normalized_id)
    if key not in _capture_fingerprints(
        db,
        (key,),
        lock_for_settlement=lock_for_settlement,
    ):
        return False

    model = _CAPTURE_MODELS[kind]
    capture = (
        db.query(model)
        .filter(model.id == normalized_id)
        .populate_existing()
        .one_or_none()
    )
    if capture is None:
        return False
    url_id = _identifier(getattr(capture, "url_id", None))
    normalized_expected_url_id = (
        _required_identifier(expected_url_id, "expected_url_id")
        if expected_url_id is not None
        else None
    )
    if normalized_expected_url_id is not None and url_id != normalized_expected_url_id:
        raise CaptureIdentityMismatchError(
            f"{kind} capture {normalized_id} belongs to URL id {url_id}, "
            f"not {normalized_expected_url_id}"
        )
    if expected_url is not None:
        _assert_requested_url(
            db,
            capture_kind=kind,
            capture_id=normalized_id,
            url_id=url_id,
            expected_url=expected_url,
        )
    return True


def lock_captures(
    db: Session,
    *,
    capture_kind: str,
    capture_ids: Iterable[int],
    max_rows: int = DEFAULT_CAPTURE_LOCK_MAX_ROWS,
    exclusive: bool = False,
) -> list[object]:
    """Lock Capture rows in stable ID order until transaction end."""

    kind = _capture_kind(capture_kind)
    if not isinstance(exclusive, bool):
        raise TypeError("exclusive must be a bool")
    max_rows = _required_positive_size(max_rows, "max_rows")
    raw_ids = list(capture_ids)
    ids = sorted({_required_capture_id(value, "capture_id") for value in raw_ids})
    if len(ids) != len(raw_ids):
        raise ValueError("capture_ids must contain unique Capture identifiers")
    if len(ids) > max_rows:
        raise CapturePersistenceError("capture settlement lock exceeds its row limit")
    if not ids:
        return []

    db.flush()
    model = _CAPTURE_MODELS[kind]
    query = (
        db.query(model)
        .filter(model.id.in_(ids))
        .order_by(model.id.asc())
        .populate_existing()
        .with_for_update(read=not exclusive)
    )
    return list(query.all())


def _capture_fingerprints(
    db: Session,
    identities: Iterable[tuple[str, int]],
    *,
    lock_for_settlement: bool,
) -> dict[tuple[str, int], str]:
    keys = list(identities)
    captures: dict[tuple[str, int], object] = {}
    for kind in _CAPTURE_MODELS:
        ids = [capture_id for item_kind, capture_id in keys if item_kind == kind]
        if lock_for_settlement:
            rows = lock_captures(
                db,
                capture_kind=kind,
                capture_ids=ids,
                max_rows=DEFAULT_CAPTURE_VERIFY_BATCH_SIZE,
                exclusive=True,
            )
        else:
            rows = _rows_by_id(
                db,
                _CAPTURE_MODELS[kind],
                ids,
                lock=False,
            ).values()
        captures.update({(kind, int(row.id)): row for row in rows})

    get_urls = _related_rows(
        db,
        captures,
        "get",
        GetUrl,
        "url_id",
        lock=lock_for_settlement,
    )
    post_urls = _related_rows(
        db,
        captures,
        "post",
        PostUrl,
        "url_id",
        lock=lock_for_settlement,
    )
    urls = {**get_urls, **post_urls}
    full_domains = _rows_by_id(
        db,
        FullDomain,
        _references(urls.values(), "full_domain_id"),
        lock=lock_for_settlement,
    )
    apex_domains = _rows_by_id(
        db,
        ApexDomain,
        _references(full_domains.values(), "apex_domain_id"),
        lock=lock_for_settlement,
    )
    response_artifact_ids = {
        artifact_id
        for key, capture in captures.items()
        if (
            artifact_id := _artifact_id_or_none(
                getattr(
                    capture,
                    "artifact_id" if key[0] == "get" else "response_artifact_id",
                    None,
                )
            )
        )
        is not None
    }
    request_artifact_ids = {
        artifact_id
        for key, capture in captures.items()
        if key[0] == "post"
        and (
            artifact_id := _artifact_id_or_none(getattr(capture, "request_artifact_id", None))
        )
        is not None
    }
    artifacts = _rows_by_id(
        db,
        Artifact,
        response_artifact_ids | request_artifact_ids,
        lock=lock_for_settlement,
    )
    artifact_files = _rows_by_id(
        db,
        ArtifactFile,
        _references(artifacts.values(), "file_id"),
        lock=lock_for_settlement,
    )
    content_types = _rows_by_id(
        db,
        ContentTypeCode,
        _references(captures.values(), "content_type_code")
        | _references(post_urls.values(), "request_content_type_code"),
        lock=lock_for_settlement,
    )
    proxies = _rows_by_id(
        db,
        ProxyEndpoint,
        _references(captures.values(), "proxy_endpoint_id"),
        lock=lock_for_settlement,
    )

    fingerprints: dict[tuple[str, int], str] = {}
    for key in keys:
        capture = captures.get(key)
        url = (
            urls.get((key[0], _identifier(getattr(capture, "url_id", None))))
            if capture
            else None
        )
        full_domain = (
            full_domains.get(_identifier(getattr(url, "full_domain_id", None)))
            if url
            else None
        )
        apex = (
            apex_domains.get(
                _identifier(getattr(full_domain, "apex_domain_id", None))
            )
            if full_domain
            else None
        )
        proxy_id = _identifier(getattr(capture, "proxy_endpoint_id", None))
        proxy = proxies.get(proxy_id)
        if not _capture_core_is_complete(
            capture,
            url,
            full_domain,
            apex,
            proxy=proxy,
        ):
            continue

        response_id = _artifact_id_or_none(
            getattr(
                capture,
                "artifact_id" if key[0] == "get" else "response_artifact_id",
                None,
            )
        )
        response_artifact = artifacts.get(response_id)
        response_file = artifact_files.get(
            _identifier(getattr(response_artifact, "file_id", None))
        )
        response_type_id = _identifier(getattr(capture, "content_type_code", None))
        response_type = content_types.get(response_type_id)
        if (
            response_id is None
            or response_artifact is None
            or response_type_id is None
            or response_type is None
            or not _artifact_is_complete(response_artifact, response_file)
            or not _content_type_is_complete(response_type)
        ):
            continue

        request_payload = None
        if key[0] == "post":
            request_artifact_id = _artifact_id_or_none(
                getattr(capture, "request_artifact_id", None)
            )
            request_artifact = artifacts.get(request_artifact_id)
            request_file = artifact_files.get(
                _identifier(getattr(request_artifact, "file_id", None))
            )
            request_type_id = _identifier(
                getattr(url, "request_content_type_code", None)
            )
            request_type = content_types.get(request_type_id)
            if (
                request_artifact_id is None
                or request_artifact is None
                or request_type_id is None
                or request_type is None
                or not _artifact_is_complete(request_artifact, request_file)
                or not _content_type_is_complete(request_type)
            ):
                continue
            request_payload = {
                "artifact_id": request_artifact_id,
                "artifact": _artifact(request_artifact, request_file),
                "content_type": _row(request_type, ("id", "name")),
            }

        payload = {
            "capture_kind": key[0],
            "capture": _capture_payload(capture, key[0]),
            "url": _url_payload(url, full_domain, apex, content_types),
            "response_artifact": _artifact(response_artifact, response_file),
            "response_content_type": (
                _row(response_type, ("id", "name")) if response_type else None
            ),
            "request": request_payload,
            "proxy": _row(proxy, ("id",)) if proxy is not None else None,
        }
        fingerprints[key] = hashlib.sha256(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
    return fingerprints


def _related_rows(
    db: Session,
    captures: dict[tuple[str, int], object],
    kind: str,
    model: type,
    field: str,
    *,
    lock: bool,
) -> dict[tuple[str, int], object]:
    rows = _rows_by_id(
        db,
        model,
        {
            row_id
            for key, capture in captures.items()
            if key[0] == kind
            and (row_id := _identifier(getattr(capture, field, None))) is not None
        },
        lock=lock,
    )
    return {(kind, row_id): row for row_id, row in rows.items()}


def _rows_by_id(
    db: Session,
    model: type,
    ids: Iterable[int],
    *,
    lock: bool,
) -> dict[int, object]:
    normalized = sorted(set(ids))
    if not normalized:
        return {}
    query = db.query(model).filter(model.id.in_(normalized)).order_by(model.id.asc())
    query = query.populate_existing()
    if lock:
        query = query.with_for_update()
    return {int(row.id): row for row in query.all()}


def _capture_core_is_complete(
    capture: object | None,
    url: object | None,
    full_domain: object | None,
    apex: object | None,
    *,
    proxy: object | None,
) -> bool:
    if any(row is None for row in (capture, url, full_domain, apex)):
        return False
    capture_id = _capture_id_or_none(getattr(capture, "id", None))
    if capture_id is None:
        return False
    try:
        parts = unpack_capture_id(capture_id)
    except (TypeError, ValueError, OverflowError):
        return False
    if parts.generator_slot != CAPTURE_GENERATOR_SLOT:
        return False

    raw_proxy_id = getattr(capture, "proxy_endpoint_id", None)
    if raw_proxy_id is None:
        if proxy is not None:
            return False
    else:
        proxy_id = _identifier(raw_proxy_id)
        if (
            proxy_id is None
            or not -32_768 <= proxy_id <= 32_767
            or proxy is None
            or _identifier(getattr(proxy, "id", None)) != proxy_id
        ):
            return False

    final_url_override = getattr(capture, "final_url_override", None)
    subdomain = getattr(full_domain, "subdomain", None)
    apex_hostname = getattr(apex, "apex_hostname", None)
    path = getattr(url, "path", None)
    try:
        actual_url = reconstruct_persisted_url(
            apex_hostname=apex_hostname,
            subdomain=subdomain,
            is_https=getattr(url, "is_https", None),
            path=path,
        )
        if final_url_override is not None:
            if not isinstance(final_url_override, str) or not final_url_override:
                return False
            canonical_override = canonical_wire_url(final_url_override)
            if (
                canonical_override != final_url_override
                or canonical_override == actual_url
            ):
                return False
    except (TypeError, ValueError, UnicodeError):
        return False
    if not isinstance(path, str) or getattr(url, "path_digest", None) != path_digest(
        path
    ):
        return False
    status = getattr(capture, "http_status", None)
    return isinstance(getattr(url, "is_https", None), bool) and (
        status is None
        or (
            isinstance(status, int)
            and not isinstance(status, bool)
            and 100 <= status <= 599
        )
    )


def _artifact_is_complete(row: object, artifact_file: object | None) -> bool:
    artifact_id = _artifact_id_or_none(getattr(row, "id", None))
    if artifact_id is None:
        return False
    file_id, offset = unpack_artifact_id(artifact_id)
    content_key = getattr(row, "content_key", None)
    if not isinstance(content_key, UUID):
        return False
    content_hash = getattr(row, "content_hash", None)
    size_bytes = getattr(row, "size_bytes", None)
    written_bytes = getattr(artifact_file, "written_bytes", None)
    return (
        artifact_file is not None
        and _identifier(getattr(artifact_file, "id", None)) == file_id
        and isinstance(size_bytes, int)
        and not isinstance(size_bytes, bool)
        and size_bytes >= 0
        and isinstance(written_bytes, int)
        and not isinstance(written_bytes, bool)
        and written_bytes >= 0
        and offset <= written_bytes
        and size_bytes <= written_bytes - offset
        and isinstance(content_hash, (bytes, bytearray, memoryview))
        and len(content_hash) == ARTIFACT_HASH_BYTES
    )


def _content_type_is_complete(row: object) -> bool:
    name = getattr(row, "name", None)
    return isinstance(name, str) and bool(name.strip())


def _assert_requested_url(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
    url_id: int | None,
    expected_url: str,
) -> None:
    model = GetUrl if capture_kind == "get" else PostUrl
    row = (
        db.query(model, FullDomain, ApexDomain)
        .join(FullDomain, FullDomain.id == model.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .filter(model.id == url_id)
        .one_or_none()
        if url_id is not None
        else None
    )
    try:
        matches = row is not None and reconstruct_persisted_url(
            apex_hostname=row[2].apex_hostname,
            subdomain=row[1].subdomain,
            is_https=row[0].is_https,
            path=row[0].path,
        ) == canonical_wire_url(expected_url)
    except (TypeError, ValueError, UnicodeError):
        matches = False
    if not matches:
        raise CaptureIdentityMismatchError(
            f"{capture_kind} capture {capture_id} does not belong to the requested URL"
        )


def _capture_payload(capture: object, kind: str) -> dict[str, object]:
    fields = [
        "id",
        "url_id",
        "proxy_endpoint_id",
        "http_status",
        "content_type_code",
        "final_url_override",
        "response_artifact_id" if kind == "post" else "artifact_id",
    ]
    if kind == "post":
        fields.append("request_artifact_id")
    return _row(capture, fields)


def _url_payload(
    url: object,
    full_domain: object,
    apex: object,
    post_url_types: dict[int, object],
) -> dict[str, object]:
    fields = [
        "id",
        "full_domain_id",
        "is_https",
        "path_digest",
        "path",
    ]
    content_type = None
    if isinstance(url, PostUrl):
        fields.append("request_content_type_code")
        content_type = post_url_types.get(
            _identifier(getattr(url, "request_content_type_code", None))
        )
    return {
        "identity": _row(url, fields),
        "full_domain": _row(
            full_domain,
            ("id", "apex_domain_id", "subdomain"),
        ),
        "apex_domain": _row(
            apex,
            ("id", "apex_hostname"),
        ),
        "scheme": "https" if url.is_https else "http",
        "request_content_type": (
            _row(content_type, ("id", "name")) if content_type else None
        ),
    }


def _artifact(
    row: object | None,
    artifact_file: object | None,
) -> dict[str, object] | None:
    if row is None:
        return None
    return {
        **_row(
            row,
            (
                "id",
                "file_id",
                "offset",
                "size_bytes",
                "content_hash",
                "created_at",
            ),
        ),
        "file": (
            _row(artifact_file, ("id", "written_bytes"))
            if artifact_file is not None
            else None
        ),
    }


def _row(row: object, fields: Iterable[str]) -> dict[str, object]:
    return {field: _canonical(getattr(row, field, None)) for field in fields}


def _canonical(value: object) -> object:
    if isinstance(value, datetime):
        normalized = _datetime(value)
        return normalized.isoformat() if normalized else None
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return value


def _datetime(value: object) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _references(rows: Iterable[object], field: str) -> set[int]:
    return {
        row_id
        for row in rows
        if (row_id := _identifier(getattr(row, field, None))) is not None
    }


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


__all__ = [
    "CaptureIdentityMismatchError",
    "CaptureInsertResult",
    "CapturePersistenceError",
    "CaptureReconciliationStatus",
    "CaptureWriteIntent",
    "CaptureWriteReceipt",
    "capture_is_persisted",
    "capture_write_is_persisted",
    "insert_capture",
    "lock_captures",
    "record_get_capture_summary",
]
