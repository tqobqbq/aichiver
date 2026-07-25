from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import format_datetime
from enum import Enum
from typing import Any

from sqlalchemy import bindparam, exists, or_, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from webarchiver.db.models import (
    Artifact,
    ApexDomain,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    GetUrl,
    PostCapture,
    PostUrl,
    ReplayUrlkeyCaptureIndex,
    RequestBody,
    SchemeCode,
)
from webarchiver.replay.memento import cdxj_timestamp, cdxj_urlkey
from webarchiver.storage.shared import persisted_url_identity


REPLAY_URLKEY_INDEX_COVERAGE_PROFILE = "outbackcdx-pywb-inspired-replay-urlkey-index-coverage-profile-v1"
_PERSISTENCE_VERIFY_BATCH_SIZE = 500
_MAX_REPLAY_MIME_CHARS = 255
_SETTLEMENT_LOCK_MAX_ROWS = 500


class ReplayUrlkeyIndexPersistenceError(SQLAlchemyError):
    """A strict replay-index write produced no durable index row."""


class ReplayCaptureIdentityMismatchError(RuntimeError):
    """A capture identity belongs to a different requested URL."""


@dataclass(frozen=True, slots=True)
class CaptureReplayPersistenceIdentity:
    """Exact relationship-bearing Capture+Replay state issued at store time."""

    capture_kind: str
    capture_id: int
    content_hash: str

    def __post_init__(self) -> None:
        normalized_kind = str(self.capture_kind).strip().lower()
        if normalized_kind not in {"get", "post"}:
            raise ValueError("capture persistence identity requires get or post")
        if _positive_int(self.capture_id) is None:
            raise ValueError("capture persistence identity requires a positive id")
        normalized_hash = str(self.content_hash).strip().casefold()
        if len(normalized_hash) != 64 or any(
            character not in "0123456789abcdef" for character in normalized_hash
        ):
            raise ValueError("capture persistence identity requires a SHA-256 hash")
        object.__setattr__(self, "capture_kind", normalized_kind)
        object.__setattr__(self, "content_hash", normalized_hash)

    @property
    def key(self) -> tuple[str, int]:
        return self.capture_kind, self.capture_id


@dataclass(frozen=True)
class ReplayUrlkeyIndexTimemapEntry:
    timemap_entry: dict[str, object]
    index_row: ReplayUrlkeyCaptureIndex
    http_status: int | None
    mime: str | None
    digest: str | None


@dataclass(frozen=True)
class ReplayUrlkeyIndexNearestEntry:
    timemap_entry: dict[str, object]
    index_row: ReplayUrlkeyCaptureIndex
    http_status: int | None
    mime: str | None
    digest: str | None
    distance_seconds: int | None
    lookup_evidence: dict[str, object]


def build_replay_urlkey_index_values(
    capture: object,
    *,
    capture_kind: str,
    artifact: object | None = None,
    content_type: str | None = None,
) -> dict[str, object] | None:
    capture_id = _positive_int(getattr(capture, "id", None))
    final_url = getattr(capture, "final_url", None)
    capture_datetime = _capture_datetime(capture)
    if capture_id is None or not isinstance(final_url, str) or not final_url.strip() or capture_datetime is None:
        return None
    urlkey = cdxj_urlkey(final_url.strip())
    return {
        "urlkey_hash_prefix": hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16],
        "urlkey": urlkey,
        "timestamp": cdxj_timestamp(capture_datetime),
        "capture_datetime": capture_datetime,
        "capture_kind": str(capture_kind),
        "capture_id": capture_id,
        "url_id": _positive_int(getattr(capture, "url_id", None)),
        "http_status": _http_status(capture),
        "mime": _capture_mime(capture, content_type=content_type),
        "digest": _artifact_digest(artifact),
    }


def upsert_replay_urlkey_capture_index(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> ReplayUrlkeyCaptureIndex:
    """Flush one Replay identity into the caller-owned capture transaction."""

    row = _upsert_replay_urlkey_capture_index(
        db,
        capture_kind=capture_kind,
        capture_id=capture_id,
    )
    if row is None:
        raise ReplayUrlkeyIndexPersistenceError(
            f"replay index row was not created for {capture_kind} capture {capture_id}"
        )
    return row


def replay_urlkey_capture_index_is_persisted(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
    expected_url_id: int | None = None,
    expected_url: str | None = None,
    lock_for_settlement: bool = False,
) -> bool:
    """Verify the capture and its matching replay row without writing.

    Optional expected URL identity checks prevent a valid capture for another
    URL from being presented as the outcome of the current request.
    """

    normalized_kind = str(capture_kind).strip().lower()
    locked_indexes: list[ReplayUrlkeyCaptureIndex] | None = None
    if lock_for_settlement:
        captures, locked_indexes = lock_capture_replay_settlement(
            db,
            capture_kind=normalized_kind,
            capture_ids=(capture_id,),
        )
        capture = captures[0] if len(captures) == 1 else None
    else:
        capture = _capture_row(
            db,
            capture_kind=normalized_kind,
            capture_id=capture_id,
        )
    if capture is None:
        return False
    capture_url_id = _positive_int(getattr(capture, "url_id", None))
    if expected_url_id is not None and capture_url_id != expected_url_id:
        raise ReplayCaptureIdentityMismatchError(
            f"{normalized_kind} capture {capture_id} belongs to URL id {capture_url_id}, "
            f"not {expected_url_id}"
        )
    if expected_url is not None:
        _assert_capture_requested_url(
            db,
            capture_kind=normalized_kind,
            capture_id=capture_id,
            capture_url_id=capture_url_id,
            expected_url=expected_url,
        )
    index_row = (
        locked_indexes[0]
        if locked_indexes is not None and len(locked_indexes) == 1
        else None
    )
    if locked_indexes is None:
        index_row = (
            db.query(ReplayUrlkeyCaptureIndex)
            .filter(
                ReplayUrlkeyCaptureIndex.capture_kind == normalized_kind,
                ReplayUrlkeyCaptureIndex.capture_id == capture_id,
            )
            .one_or_none()
        )
    if index_row is None:
        return False
    artifact = _response_artifact_row(
        db,
        capture=capture,
        capture_kind=normalized_kind,
    )
    content_type = _lookup_content_type_name(
        db,
        getattr(capture, "content_type_code", None),
    )
    if not _capture_replay_metadata_is_complete(
        capture,
        capture_kind=normalized_kind,
        artifact=artifact,
        content_type=content_type,
    ):
        return False
    return _replay_index_identity_matches(
        capture,
        index_row,
        capture_kind=normalized_kind,
        artifact=artifact,
        content_type=content_type,
    )


def lock_capture_replay_settlement(
    db: Session,
    *,
    capture_kind: str,
    capture_ids: tuple[int, ...] | list[int],
    max_rows: int = _SETTLEMENT_LOCK_MAX_ROWS,
    exclusive: bool = False,
) -> tuple[list[object], list[ReplayUrlkeyCaptureIndex]]:
    """Lock active Capture rows, then their Replay rows, in stable order.

    The lock survives until the caller settles its root transaction. SQLite
    has no row-level ``FOR UPDATE``; a raw no-op write acquires its database
    writer lock without firing ``updated_at`` column handlers.
    """

    normalized_kind = str(capture_kind).strip().lower()
    model = {"get": GetCapture, "post": PostCapture}.get(normalized_kind)
    if model is None:
        raise ValueError("capture_kind must be get or post")
    if isinstance(max_rows, bool) or not isinstance(max_rows, int) or max_rows <= 0:
        raise ValueError("settlement lock max_rows must be a positive integer")
    if not isinstance(exclusive, bool):
        raise TypeError("exclusive must be a bool")
    normalized_ids = sorted(
        {
            capture_id
            for raw_id in capture_ids
            if (capture_id := _positive_int(raw_id)) is not None
        }
    )
    if len(normalized_ids) != len(capture_ids):
        raise ValueError("capture_ids must contain unique positive integers")
    if len(normalized_ids) > max_rows:
        raise ReplayUrlkeyIndexPersistenceError(
            "Capture+Replay settlement lock exceeds its row limit"
        )
    if not normalized_ids:
        return [], []

    db.flush()
    bind = db.get_bind()
    dialect = bind.dialect.name if bind is not None else ""
    capture_query = (
        db.query(model)
        .filter(
            model.id.in_(normalized_ids),
            model.is_deleted.is_(False),
        )
        .order_by(model.id.asc())
        .populate_existing()
    )
    if dialect == "sqlite":
        table_name = "get_captures" if normalized_kind == "get" else "post_captures"
        statement = text(
            f"UPDATE {table_name} SET id = id "
            "WHERE is_deleted = 0 AND id IN :capture_ids"
        ).bindparams(bindparam("capture_ids", expanding=True))
        db.execute(statement, {"capture_ids": normalized_ids})
    else:
        capture_query = capture_query.with_for_update(read=not exclusive)
    captures = capture_query.all()

    replay_query = (
        db.query(ReplayUrlkeyCaptureIndex)
        .filter(
            ReplayUrlkeyCaptureIndex.capture_kind == normalized_kind,
            ReplayUrlkeyCaptureIndex.capture_id.in_(normalized_ids),
        )
        .order_by(ReplayUrlkeyCaptureIndex.capture_id.asc())
        .populate_existing()
    )
    if dialect != "sqlite":
        replay_query = replay_query.with_for_update(read=not exclusive)
    return captures, replay_query.all()


def first_unpersisted_replay_capture_identity(
    db: Session,
    identities: list[tuple[str, int]] | tuple[tuple[str, int], ...],
    *,
    batch_size: int = _PERSISTENCE_VERIFY_BATCH_SIZE,
) -> tuple[str, int] | None:
    """Batch-verify capture/index identities and return the first invalid pair.

    The input is processed in bounded chunks. Each chunk uses one Capture query
    per present kind and one Replay query, avoiding the prior two-query loop per
    stored capture while preserving exact URL-key identity validation.
    """

    if batch_size <= 0:
        raise ValueError("replay persistence verification batch_size must be positive")
    db.flush()
    for start in range(0, len(identities), batch_size):
        chunk: list[tuple[str, int]] = []
        for raw_kind, raw_id in identities[start : start + batch_size]:
            kind = str(raw_kind).strip().lower()
            capture_id = _positive_int(raw_id)
            if kind not in {"get", "post"} or capture_id is None:
                invalid_id = raw_id if type(raw_id) is int else 0
                return kind, invalid_id
            chunk.append((kind, capture_id))
        fingerprints = _verified_capture_replay_fingerprints(
            db,
            chunk,
            lock_for_settlement=False,
        )
        for identity in chunk:
            if identity not in fingerprints:
                return identity
    return None


def capture_replay_persistence_identity(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> CaptureReplayPersistenceIdentity:
    """Issue one immutable content receipt immediately after platform store."""

    normalized_kind = str(capture_kind).strip().lower()
    normalized_id = _positive_int(capture_id)
    if normalized_kind not in {"get", "post"} or normalized_id is None:
        raise ValueError("capture persistence identity requires get or post and a positive id")
    db.flush()
    key = (normalized_kind, normalized_id)
    content_hash = _verified_capture_replay_fingerprints(
        db,
        [key],
        lock_for_settlement=False,
    ).get(key)
    if content_hash is None:
        raise ReplayUrlkeyIndexPersistenceError(
            "platform store could not issue an exact Capture+Replay receipt: "
            f"{normalized_kind}:{normalized_id}"
        )
    return CaptureReplayPersistenceIdentity(
        capture_kind=normalized_kind,
        capture_id=normalized_id,
        content_hash=content_hash,
    )


def first_changed_capture_replay_identity(
    db: Session,
    identities: tuple[CaptureReplayPersistenceIdentity, ...]
    | list[CaptureReplayPersistenceIdentity],
    *,
    batch_size: int = _PERSISTENCE_VERIFY_BATCH_SIZE,
) -> CaptureReplayPersistenceIdentity | None:
    """Lock and re-prove exact store-time Capture+Replay contents in chunks."""

    if batch_size <= 0:
        raise ValueError("replay persistence verification batch_size must be positive")
    if any(
        not isinstance(identity, CaptureReplayPersistenceIdentity)
        for identity in identities
    ):
        raise TypeError("Capture+Replay settlement requires typed identities")
    keys = [identity.key for identity in identities]
    if len(set(keys)) != len(keys):
        raise ReplayUrlkeyIndexPersistenceError(
            "Capture+Replay settlement contains duplicate identities"
        )
    # Commit must observe every pending ORM mutation even when authored code
    # disabled autoflush. Queries below then overwrite stale identity-map state
    # with the database values that the transaction would actually commit.
    db.flush()
    for start in range(0, len(identities), batch_size):
        chunk = list(identities[start : start + batch_size])
        fingerprints = _verified_capture_replay_fingerprints(
            db,
            [identity.key for identity in chunk],
            lock_for_settlement=True,
        )
        for identity in chunk:
            if fingerprints.get(identity.key) != identity.content_hash:
                return identity
    return None


def _verified_capture_replay_fingerprints(
    db: Session,
    identities: list[tuple[str, int]],
    *,
    lock_for_settlement: bool,
) -> dict[tuple[str, int], str]:
    """Load fresh bounded relationship graphs and hash only valid bundles."""

    requested = set(identities)
    captures: dict[tuple[str, int], object] = {}
    bind = db.get_bind()
    dialect = bind.dialect.name if bind is not None else ""
    for kind, model, table_name in (
        ("get", GetCapture, "get_captures"),
        ("post", PostCapture, "post_captures"),
    ):
        ids = sorted(
            capture_id
            for item_kind, capture_id in identities
            if item_kind == kind
        )
        if not ids:
            continue
        if lock_for_settlement and dialect == "sqlite":
            db.execute(
                text(
                    f"UPDATE {table_name} SET id = id "
                    "WHERE is_deleted = 0 AND id IN :capture_ids"
                ).bindparams(bindparam("capture_ids", expanding=True)),
                {"capture_ids": ids},
            )
        query = (
            db.query(model)
            .filter(model.id.in_(ids), model.is_deleted.is_(False))
            .order_by(model.id.asc())
            .populate_existing()
        )
        if lock_for_settlement and dialect != "sqlite":
            query = query.with_for_update()
        captures.update(
            {
                (kind, capture_id): row
                for row in query.all()
                if (capture_id := _positive_int(getattr(row, "id", None)))
                is not None
            }
        )

    replay_query = (
        db.query(ReplayUrlkeyCaptureIndex)
        .filter(
            ReplayUrlkeyCaptureIndex.capture_kind.in_(
                {kind for kind, _capture_id in identities}
            ),
            ReplayUrlkeyCaptureIndex.capture_id.in_(
                {capture_id for _kind, capture_id in identities}
            ),
        )
        .order_by(
            ReplayUrlkeyCaptureIndex.capture_kind.asc(),
            ReplayUrlkeyCaptureIndex.capture_id.asc(),
        )
        .populate_existing()
    )
    if lock_for_settlement and dialect != "sqlite":
        replay_query = replay_query.with_for_update()
    indexes = {
        (kind, capture_id): row
        for row in replay_query.all()
        if (
            isinstance(kind := getattr(row, "capture_kind", None), str)
            and (capture_id := _positive_int(getattr(row, "capture_id", None)))
            is not None
            and (kind, capture_id) in requested
        )
    }
    artifacts, content_types = _capture_replay_metadata(
        db,
        captures,
        populate_existing=True,
        lock_for_settlement=lock_for_settlement,
    )
    parent_urls = _capture_parent_url_payloads(
        db,
        captures,
        lock_for_settlement=lock_for_settlement,
    )
    requests = _post_request_payloads(
        db,
        captures,
        lock_for_settlement=lock_for_settlement,
    )
    fingerprints: dict[tuple[str, int], str] = {}
    for identity in identities:
        capture = captures.get(identity)
        index_row = indexes.get(identity)
        artifact = artifacts.get(identity)
        content_type = content_types.get(identity)
        if (
            capture is None
            or index_row is None
            or parent_urls.get(identity) is None
            or (identity[0] == "post" and requests.get(identity) is None)
            or not _capture_replay_metadata_is_complete(
                capture,
                capture_kind=identity[0],
                artifact=artifact,
                content_type=content_type,
            )
            or not _replay_index_identity_matches(
                capture,
                index_row,
                capture_kind=identity[0],
                artifact=artifact,
                content_type=content_type,
            )
        ):
            continue
        fingerprints[identity] = _capture_replay_content_hash(
            capture,
            index_row=index_row,
            capture_kind=identity[0],
            artifact=artifact,
            content_type=content_type,
            parent_url=parent_urls[identity],
            request=requests.get(identity),
        )
    return fingerprints


def _replay_index_identity_matches(
    capture: object,
    index_row: object,
    *,
    capture_kind: str,
    artifact: object | None = None,
    content_type: str | None = None,
) -> bool:
    expected = build_replay_urlkey_index_values(
        capture,
        capture_kind=capture_kind,
        artifact=artifact,
        content_type=content_type,
    )
    if expected is None:
        return False
    for field in (
        "urlkey_hash_prefix",
        "urlkey",
        "timestamp",
        "capture_kind",
        "capture_id",
        "url_id",
        "http_status",
        "mime",
        "digest",
    ):
        if getattr(index_row, field, None) != expected.get(field):
            return False
    return _datetime_or_none(getattr(index_row, "capture_datetime", None)) == (
        _datetime_or_none(expected.get("capture_datetime"))
    )


def _upsert_replay_urlkey_capture_index(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> ReplayUrlkeyCaptureIndex | None:
    capture = _capture_row(db, capture_kind=capture_kind, capture_id=capture_id)
    if capture is None:
        return None
    artifact = _response_artifact_row(db, capture=capture, capture_kind=capture_kind)
    content_type = _lookup_content_type_name(
        db,
        getattr(capture, "content_type_code", None),
    )
    if not _capture_replay_metadata_is_complete(
        capture,
        capture_kind=capture_kind,
        artifact=artifact,
        content_type=content_type,
    ):
        raise ReplayUrlkeyIndexPersistenceError(
            f"capture metadata is incomplete for {capture_kind} capture {capture_id}"
        )
    values = build_replay_urlkey_index_values(
        capture,
        capture_kind=capture_kind,
        artifact=artifact,
        content_type=content_type,
    )
    if values is None:
        return None
    row = (
        db.query(ReplayUrlkeyCaptureIndex)
        .filter(
            ReplayUrlkeyCaptureIndex.capture_kind == str(capture_kind),
            ReplayUrlkeyCaptureIndex.capture_id == int(capture_id),
        )
        .one_or_none()
    )
    if row is None:
        row = ReplayUrlkeyCaptureIndex(**values)
        db.add(row)
    else:
        for key, value in values.items():
            setattr(row, key, value)
    db.flush()
    return row


def replay_urlkey_index_timemap_entries(
    db: Session,
    url: str,
    *,
    limit: int = 1000,
    after: tuple[str, str, int] | None = None,
) -> list[ReplayUrlkeyIndexTimemapEntry]:
    urlkey = cdxj_urlkey(url)
    urlkey_hash_prefix = hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16]
    query = db.query(ReplayUrlkeyCaptureIndex).filter(
        ReplayUrlkeyCaptureIndex.urlkey_hash_prefix == urlkey_hash_prefix,
        ReplayUrlkeyCaptureIndex.urlkey == urlkey,
        _active_capture_exists(),
    )
    if after is not None:
        after_timestamp, after_capture_kind, after_capture_id = after
        query = query.filter(
            or_(
                ReplayUrlkeyCaptureIndex.timestamp > after_timestamp,
                (
                    (ReplayUrlkeyCaptureIndex.timestamp == after_timestamp)
                    & (ReplayUrlkeyCaptureIndex.capture_kind > after_capture_kind)
                ),
                (
                    (ReplayUrlkeyCaptureIndex.timestamp == after_timestamp)
                    & (ReplayUrlkeyCaptureIndex.capture_kind == after_capture_kind)
                    & (ReplayUrlkeyCaptureIndex.capture_id > after_capture_id)
                ),
            )
        )
    rows = (
        query.order_by(
            ReplayUrlkeyCaptureIndex.timestamp.asc(),
            ReplayUrlkeyCaptureIndex.capture_kind.asc(),
            ReplayUrlkeyCaptureIndex.capture_id.asc(),
        )
        .limit(limit)
        .all()
    )
    entries: list[ReplayUrlkeyIndexTimemapEntry] = []
    for row in rows:
        capture_datetime = _datetime_or_none(getattr(row, "capture_datetime", None))
        capture_kind = getattr(row, "capture_kind", None)
        capture_id = _positive_int(getattr(row, "capture_id", None))
        if capture_datetime is None or not isinstance(capture_kind, str) or capture_id is None:
            continue
        entries.append(
            ReplayUrlkeyIndexTimemapEntry(
                timemap_entry={
                    "capture_kind": capture_kind,
                    "capture_id": capture_id,
                    "datetime": format_datetime(capture_datetime.astimezone(timezone.utc), usegmt=True),
                    "memento_url": f"/api/replay/{capture_kind}/{capture_id}/render",
                },
                index_row=row,
                http_status=_http_status(row),
                mime=_optional_str(getattr(row, "mime", None)),
                digest=_optional_str(getattr(row, "digest", None)),
            )
        )
    return entries


def replay_urlkey_index_nearest_entry(
    db: Session,
    url: str,
    *,
    capture_datetime: datetime | None = None,
) -> ReplayUrlkeyIndexNearestEntry | None:
    urlkey = cdxj_urlkey(url)
    urlkey_hash_prefix = hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16]
    requested_datetime = _datetime_or_none(capture_datetime)
    requested_timestamp = cdxj_timestamp(requested_datetime) if requested_datetime is not None else None
    base_query = db.query(ReplayUrlkeyCaptureIndex).filter(
        ReplayUrlkeyCaptureIndex.urlkey_hash_prefix == urlkey_hash_prefix,
        ReplayUrlkeyCaptureIndex.urlkey == urlkey,
        _active_capture_exists(),
    )
    candidates: list[tuple[str, ReplayUrlkeyCaptureIndex]] = []
    if requested_timestamp is None:
        latest = (
            base_query.order_by(
                ReplayUrlkeyCaptureIndex.timestamp.desc(),
                ReplayUrlkeyCaptureIndex.capture_kind.asc(),
                ReplayUrlkeyCaptureIndex.capture_id.asc(),
            )
            .limit(1)
            .one_or_none()
        )
        if latest is not None:
            candidates.append(("latest", latest))
    else:
        before = (
            base_query.filter(ReplayUrlkeyCaptureIndex.timestamp <= requested_timestamp)
            .order_by(
                ReplayUrlkeyCaptureIndex.timestamp.desc(),
                ReplayUrlkeyCaptureIndex.capture_kind.asc(),
                ReplayUrlkeyCaptureIndex.capture_id.asc(),
            )
            .limit(1)
            .one_or_none()
        )
        after = (
            base_query.filter(ReplayUrlkeyCaptureIndex.timestamp > requested_timestamp)
            .order_by(
                ReplayUrlkeyCaptureIndex.timestamp.asc(),
                ReplayUrlkeyCaptureIndex.capture_kind.asc(),
                ReplayUrlkeyCaptureIndex.capture_id.asc(),
            )
            .limit(1)
            .one_or_none()
        )
        if before is not None:
            candidates.append(("before", before))
        if after is not None:
            candidates.append(("after", after))
    ranked: list[tuple[tuple[float, int, str, str, int], str, ReplayUrlkeyCaptureIndex, int | None]] = []
    for side, row in candidates:
        row_datetime = _datetime_or_none(getattr(row, "capture_datetime", None))
        capture_kind = getattr(row, "capture_kind", None)
        capture_id = _positive_int(getattr(row, "capture_id", None))
        timestamp = _optional_str(getattr(row, "timestamp", None))
        if row_datetime is None or not isinstance(capture_kind, str) or capture_id is None or timestamp is None:
            continue
        distance_seconds: int | None = None
        if requested_datetime is not None:
            distance_seconds = int(abs((row_datetime - requested_datetime).total_seconds()))
        side_rank = 0 if side in {"before", "latest"} else 1
        distance_rank = float(distance_seconds) if distance_seconds is not None else 0.0
        ranked.append(((distance_rank, side_rank, timestamp, capture_kind, capture_id), side, row, distance_seconds))
    if not ranked:
        return None
    _rank, selected_side, selected, distance_seconds = min(ranked, key=lambda item: item[0])
    return _nearest_entry_from_row(
        selected,
        urlkey=urlkey,
        urlkey_hash_prefix=urlkey_hash_prefix,
        requested_timestamp=requested_timestamp,
        selected_side=selected_side,
        distance_seconds=distance_seconds,
    )


def replay_urlkey_index_coverage_profile(db: Session, *, limit: int = 100) -> dict[str, object]:
    sample_limit = min(max(int(limit), 1), 500)
    sampled_captures = _recent_indexable_captures(db, limit=sample_limit + 1)
    capture_sample = sampled_captures[:sample_limit]
    capture_profiles: list[dict[str, object]] = []
    coverage_status_counts: dict[str, int] = {}
    capture_kind_counts: dict[str, int] = {}
    latest_capture_datetime: datetime | None = None
    captures_by_identity = {
        (capture_kind, capture_id): capture
        for capture_kind, capture in capture_sample
        if (capture_id := _positive_int(getattr(capture, "id", None))) is not None
    }
    artifacts, content_types = _capture_replay_metadata(db, captures_by_identity)
    replay_rows = (
        db.query(ReplayUrlkeyCaptureIndex)
        .filter(
            ReplayUrlkeyCaptureIndex.capture_kind.in_(
                {kind for kind, _capture_id in captures_by_identity}
            ),
            ReplayUrlkeyCaptureIndex.capture_id.in_(
                {capture_id for _kind, capture_id in captures_by_identity}
            ),
        )
        .all()
        if captures_by_identity
        else []
    )
    replay_by_identity = {
        (str(row.capture_kind), int(row.capture_id)): row
        for row in replay_rows
        if (str(row.capture_kind), int(row.capture_id)) in captures_by_identity
    }

    for capture_kind, capture in capture_sample:
        capture_id = _positive_int(getattr(capture, "id", None))
        if capture_id is None:
            continue
        identity = (capture_kind, capture_id)
        expected = build_replay_urlkey_index_values(
            capture,
            capture_kind=capture_kind,
            artifact=artifacts.get(identity),
            content_type=content_types.get(identity),
        )
        if expected is None:
            continue
        capture_datetime = _datetime_or_none(expected.get("capture_datetime"))
        if capture_datetime is not None and (
            latest_capture_datetime is None or capture_datetime > latest_capture_datetime
        ):
            latest_capture_datetime = capture_datetime
        capture_kind_counts[capture_kind] = capture_kind_counts.get(capture_kind, 0) + 1
        row = replay_by_identity.get(identity)
        mismatches = _replay_urlkey_index_mismatches(row, expected)
        if row is None:
            coverage_status = "missing_index_row"
        elif mismatches:
            coverage_status = "stale_index_metadata"
        else:
            coverage_status = "indexed_current"
        coverage_status_counts[coverage_status] = coverage_status_counts.get(coverage_status, 0) + 1
        capture_profiles.append(
            {
                "capture_kind": capture_kind,
                "capture_id": int(expected["capture_id"]),
                "urlkey_hash_prefix": expected["urlkey_hash_prefix"],
                "timestamp": expected["timestamp"],
                "capture_datetime": capture_datetime.isoformat() if capture_datetime is not None else None,
                "index_row_present": row is not None,
                "coverage_status": coverage_status,
                "metadata_mismatches": mismatches,
            }
        )

    recent_index_rows = _recent_replay_urlkey_index_rows(db, limit=sample_limit + 1)
    index_sample = recent_index_rows[:sample_limit]
    latest_index_datetime = _latest_replay_index_datetime(index_sample)
    sampled_capture_count = len(capture_profiles)
    indexed_current_count = coverage_status_counts.get("indexed_current", 0)
    missing_index_count = coverage_status_counts.get("missing_index_row", 0)
    stale_index_count = coverage_status_counts.get("stale_index_metadata", 0)
    if sampled_capture_count == 0:
        readiness_status = "no_indexable_captures"
    elif missing_index_count or stale_index_count:
        readiness_status = "coverage_gaps_present"
    else:
        readiness_status = "covered"
    return {
        "profile": REPLAY_URLKEY_INDEX_COVERAGE_PROFILE,
        "source": "recent_captures_and_replay_urlkey_capture_index",
        "sample_limit": sample_limit,
        "sampled_capture_count": sampled_capture_count,
        "capture_sample_truncated": len(sampled_captures) > sample_limit,
        "recent_index_row_count": len(index_sample),
        "recent_index_sample_truncated": len(recent_index_rows) > sample_limit,
        "coverage_status": readiness_status,
        "coverage_status_counts": dict(sorted(coverage_status_counts.items())),
        "capture_kind_counts": dict(sorted(capture_kind_counts.items())),
        "coverage_rates": {
            "indexed_current_rate": _safe_ratio(indexed_current_count, sampled_capture_count),
            "missing_index_rate": _safe_ratio(missing_index_count, sampled_capture_count),
            "stale_index_metadata_rate": _safe_ratio(stale_index_count, sampled_capture_count),
        },
        "freshness": {
            "latest_sampled_capture_datetime": latest_capture_datetime.isoformat()
            if latest_capture_datetime is not None
            else None,
            "latest_indexed_capture_datetime": latest_index_datetime.isoformat()
            if latest_index_datetime is not None
            else None,
            "index_lag_seconds": _datetime_lag_seconds(latest_capture_datetime, latest_index_datetime),
        },
        "capture_profiles": capture_profiles,
        "limitations": [
            "read_only_coverage_profile",
            "bounded_recent_capture_sample",
            "bounded_recent_index_sample",
            "not_full_index_scan",
            "not_index_repair_job",
            "not_global_cdx_server",
            "not_archive_record_locator",
            "not_payload_validation",
            "raw_url_not_returned",
            "artifact_paths_not_returned",
            "payload_bytes_not_returned",
        ],
    }


def _capture_row(db: Session, *, capture_kind: str, capture_id: int) -> object | None:
    if capture_kind == "get":
        return db.query(GetCapture).filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False)).one_or_none()
    if capture_kind == "post":
        return db.query(PostCapture).filter(PostCapture.id == capture_id, PostCapture.is_deleted.is_(False)).one_or_none()
    return None


def _assert_capture_requested_url(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
    capture_url_id: int | None,
    expected_url: str,
) -> None:
    url_model = GetUrl if capture_kind == "get" else PostUrl if capture_kind == "post" else None
    url_row = None
    if url_model is not None and capture_url_id is not None:
        url_row = (
            db.query(url_model)
            .filter(url_model.id == capture_url_id, url_model.is_deleted.is_(False))
            .one_or_none()
        )
    actual_url = getattr(url_row, "original_url", None) if url_row is not None else None
    try:
        matches = (
            isinstance(actual_url, str)
            and persisted_url_identity(actual_url) == persisted_url_identity(expected_url)
        )
    except ValueError:
        matches = False
    if not matches:
        raise ReplayCaptureIdentityMismatchError(
            f"{capture_kind} capture {capture_id} does not belong to the requested URL"
        )


def _recent_indexable_captures(db: Session, *, limit: int) -> list[tuple[str, object]]:
    rows: list[tuple[str, object]] = []
    for capture_kind, model in (("get", GetCapture), ("post", PostCapture)):
        query = db.query(model).filter(
            model.final_url.is_not(None),
            model.is_deleted.is_(False),
            or_(model.finished_at.is_not(None), model.started_at.is_not(None)),
        )
        captures = query.order_by(model.finished_at.desc(), model.started_at.desc(), model.id.desc()).limit(limit).all()
        rows.extend((capture_kind, capture) for capture in captures)
    rows.sort(
        key=lambda item: (
            _capture_datetime(item[1]) or datetime.min.replace(tzinfo=timezone.utc),
            _positive_int(getattr(item[1], "id", None)) or 0,
        ),
        reverse=True,
    )
    return rows[:limit]


def _recent_replay_urlkey_index_rows(db: Session, *, limit: int) -> list[ReplayUrlkeyCaptureIndex]:
    return (
        db.query(ReplayUrlkeyCaptureIndex)
        .filter(_active_capture_exists())
        .order_by(
            ReplayUrlkeyCaptureIndex.capture_datetime.desc(),
            ReplayUrlkeyCaptureIndex.capture_kind.asc(),
            ReplayUrlkeyCaptureIndex.capture_id.desc(),
        )
        .limit(limit)
        .all()
    )


def _active_capture_exists():
    """Keep serving queries closed over active Capture rows."""

    return or_(
        (ReplayUrlkeyCaptureIndex.capture_kind == "get")
        & exists().where(
            GetCapture.id == ReplayUrlkeyCaptureIndex.capture_id,
            GetCapture.is_deleted.is_(False),
        ),
        (ReplayUrlkeyCaptureIndex.capture_kind == "post")
        & exists().where(
            PostCapture.id == ReplayUrlkeyCaptureIndex.capture_id,
            PostCapture.is_deleted.is_(False),
        ),
    )


def _replay_urlkey_index_mismatches(row: object | None, expected: dict[str, object]) -> list[str]:
    if row is None:
        return []
    mismatches: list[str] = []
    for field in ("urlkey_hash_prefix", "urlkey", "timestamp", "capture_kind", "capture_id", "url_id", "http_status", "mime"):
        if getattr(row, field, None) != expected.get(field):
            mismatches.append(field)
    if expected.get("digest") is not None and getattr(row, "digest", None) != expected.get("digest"):
        mismatches.append("digest")
    row_datetime = _datetime_or_none(getattr(row, "capture_datetime", None))
    expected_datetime = _datetime_or_none(expected.get("capture_datetime"))
    if row_datetime != expected_datetime:
        mismatches.append("capture_datetime")
    return sorted(mismatches)


def _latest_replay_index_datetime(rows: list[object]) -> datetime | None:
    values = [_datetime_or_none(getattr(row, "capture_datetime", None)) for row in rows]
    dated = [value for value in values if value is not None]
    return max(dated) if dated else None


def _datetime_lag_seconds(latest_capture: datetime | None, latest_index: datetime | None) -> int | None:
    if latest_capture is None or latest_index is None:
        return None
    return max(0, int((latest_capture - latest_index).total_seconds()))


def _safe_ratio(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


def _response_artifact_row(db: Session, *, capture: object, capture_kind: str) -> object | None:
    artifact_id = getattr(capture, "response_artifact_id" if capture_kind == "post" else "artifact_id", None)
    artifact_id = _positive_int(artifact_id)
    if artifact_id is None:
        return None
    return db.query(Artifact).filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False)).one_or_none()


def _fresh_rows_by_id(
    db: Session,
    model: type,
    ids: set[int],
    *,
    active_only: bool,
    lock_for_settlement: bool,
) -> dict[int, object]:
    if not ids:
        return {}
    query = db.query(model).filter(model.id.in_(sorted(ids))).order_by(model.id.asc())
    if active_only:
        query = query.filter(model.is_deleted.is_(False))
    query = query.populate_existing()
    bind = db.get_bind()
    if (
        lock_for_settlement
        and bind is not None
        and bind.dialect.name != "sqlite"
    ):
        query = query.with_for_update()
    return {
        int(row.id): row
        for row in query.all()
        if _positive_int(getattr(row, "id", None)) is not None
    }


def _capture_parent_url_payloads(
    db: Session,
    captures: dict[tuple[str, int], object],
    *,
    lock_for_settlement: bool,
) -> dict[tuple[str, int], dict[str, object] | None]:
    """Resolve immutable URL identity chains for a bounded capture batch."""

    get_ids = {
        url_id
        for identity, capture in captures.items()
        if identity[0] == "get"
        and (url_id := _positive_int(getattr(capture, "url_id", None))) is not None
    }
    post_ids = {
        url_id
        for identity, capture in captures.items()
        if identity[0] == "post"
        and (url_id := _positive_int(getattr(capture, "url_id", None))) is not None
    }
    get_urls = _fresh_rows_by_id(
        db,
        GetUrl,
        get_ids,
        active_only=True,
        lock_for_settlement=lock_for_settlement,
    )
    post_urls = _fresh_rows_by_id(
        db,
        PostUrl,
        post_ids,
        active_only=True,
        lock_for_settlement=lock_for_settlement,
    )
    urls = [*get_urls.values(), *post_urls.values()]
    full_domains = _fresh_rows_by_id(
        db,
        FullDomain,
        {
            full_domain_id
            for row in urls
            if (
                full_domain_id := _positive_int(
                    getattr(row, "full_domain_id", None)
                )
            )
            is not None
        },
        active_only=True,
        lock_for_settlement=lock_for_settlement,
    )
    apex_domains = _fresh_rows_by_id(
        db,
        ApexDomain,
        {
            apex_id
            for row in full_domains.values()
            if (
                apex_id := _positive_int(getattr(row, "apex_domain_id", None))
            )
            is not None
        },
        active_only=True,
        lock_for_settlement=lock_for_settlement,
    )
    schemes = _fresh_rows_by_id(
        db,
        SchemeCode,
        {
            scheme_id
            for row in urls
            if (scheme_id := _positive_int(getattr(row, "scheme_code", None)))
            is not None
        },
        active_only=False,
        lock_for_settlement=lock_for_settlement,
    )
    post_content_types = _fresh_rows_by_id(
        db,
        ContentTypeCode,
        {
            content_type_id
            for row in post_urls.values()
            if (
                content_type_id := _positive_int(
                    getattr(row, "request_content_type_code", None)
                )
            )
            is not None
        },
        active_only=False,
        lock_for_settlement=lock_for_settlement,
    )

    payloads: dict[tuple[str, int], dict[str, object] | None] = {}
    for identity, capture in captures.items():
        url_id = _positive_int(getattr(capture, "url_id", None))
        row = (
            get_urls.get(url_id)
            if identity[0] == "get"
            else post_urls.get(url_id)
        )
        full_domain = (
            full_domains.get(
                _positive_int(getattr(row, "full_domain_id", None))
            )
            if row is not None
            else None
        )
        apex = (
            apex_domains.get(
                _positive_int(getattr(full_domain, "apex_domain_id", None))
            )
            if full_domain is not None
            else None
        )
        scheme = (
            schemes.get(_positive_int(getattr(row, "scheme_code", None)))
            if row is not None
            else None
        )
        post_content_type = None
        if identity[0] == "post" and row is not None:
            post_content_type = post_content_types.get(
                _positive_int(getattr(row, "request_content_type_code", None))
            )
        if (
            row is None
            or full_domain is None
            or apex is None
            or scheme is None
            or (identity[0] == "post" and post_content_type is None)
        ):
            payloads[identity] = None
            continue
        url_fields = [
            "id",
            "full_domain_id",
            "scheme_code",
            "path",
            "original_url",
            "is_deleted",
            "deleted_at",
        ]
        if identity[0] == "post":
            url_fields.append("request_content_type_code")
        payloads[identity] = {
            "url": _row_content(row, url_fields),
            "full_domain": _row_content(
                full_domain,
                ("id", "apex_domain_id", "subdomain", "is_deleted", "deleted_at"),
            ),
            "apex_domain": _row_content(
                apex,
                ("id", "apex_hostname", "is_deleted", "deleted_at"),
            ),
            "scheme": _row_content(scheme, ("id", "name")),
            "request_content_type": (
                _row_content(post_content_type, ("id", "name"))
                if post_content_type is not None
                else None
            ),
        }
    return payloads


def _post_request_payloads(
    db: Session,
    captures: dict[tuple[str, int], object],
    *,
    lock_for_settlement: bool,
) -> dict[tuple[str, int], dict[str, object] | None]:
    request_ids_by_identity = {
        identity: request_id
        for identity, capture in captures.items()
        if identity[0] == "post"
        and (
            request_id := _positive_int(getattr(capture, "request_body_id", None))
        )
        is not None
    }
    request_bodies = _fresh_rows_by_id(
        db,
        RequestBody,
        set(request_ids_by_identity.values()),
        active_only=False,
        lock_for_settlement=lock_for_settlement,
    )
    artifacts = _fresh_rows_by_id(
        db,
        Artifact,
        {
            artifact_id
            for row in request_bodies.values()
            if (
                artifact_id := _positive_int(getattr(row, "artifact_id", None))
            )
            is not None
        },
        active_only=True,
        lock_for_settlement=lock_for_settlement,
    )
    content_types = _fresh_rows_by_id(
        db,
        ContentTypeCode,
        {
            content_type_id
            for row in request_bodies.values()
            if (
                content_type_id := _positive_int(
                    getattr(row, "request_content_type_code", None)
                )
            )
            is not None
        },
        active_only=False,
        lock_for_settlement=lock_for_settlement,
    )
    payloads: dict[tuple[str, int], dict[str, object] | None] = {}
    for identity, request_id in request_ids_by_identity.items():
        request_body = request_bodies.get(request_id)
        artifact = (
            artifacts.get(
                _positive_int(getattr(request_body, "artifact_id", None))
            )
            if request_body is not None
            else None
        )
        content_type = (
            content_types.get(
                _positive_int(
                    getattr(request_body, "request_content_type_code", None)
                )
            )
            if request_body is not None
            else None
        )
        payloads[identity] = (
            {
                "request_body": _row_content(
                    request_body,
                    ("id", "artifact_id", "request_content_type_code"),
                ),
                "artifact": _artifact_content(artifact),
                "content_type": _row_content(content_type, ("id", "name")),
            }
            if request_body is not None
            and artifact is not None
            and content_type is not None
            else None
        )
    return payloads


def _capture_replay_content_hash(
    capture: object,
    *,
    index_row: object,
    capture_kind: str,
    artifact: object | None,
    content_type: str | None,
    parent_url: dict[str, object],
    request: dict[str, object] | None,
) -> str:
    capture_fields = [
        "id",
        "url_id",
        "script_id",
        "artifact_processor_script_id",
        "proxy_endpoint_id",
        "trigger_type",
        "status",
        "http_status",
        "content_type_code",
        "final_url",
        "started_at",
        "finished_at",
        "created_at",
        "updated_at",
        "is_deleted",
        "deleted_at",
    ]
    capture_fields.append(
        "response_artifact_id" if capture_kind == "post" else "artifact_id"
    )
    if capture_kind == "post":
        capture_fields.append("request_body_id")
    payload = {
        "capture_kind": capture_kind,
        "capture": _row_content(capture, capture_fields),
        "replay": _row_content(
            index_row,
            (
                "id",
                "urlkey_hash_prefix",
                "urlkey",
                "timestamp",
                "capture_datetime",
                "capture_kind",
                "capture_id",
                "url_id",
                "http_status",
                "mime",
                "digest",
                "created_at",
                "updated_at",
            ),
        ),
        "response_artifact": _artifact_content(artifact),
        "response_content_type": content_type,
        "parent_url": parent_url,
        "request": request,
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _artifact_content(row: object | None) -> dict[str, object] | None:
    if row is None:
        return None
    return _row_content(
        row,
        (
            "id",
            "file_id",
            "offset",
            "size_bytes",
            "content_hash",
            "created_at",
            "is_deleted",
            "deleted_at",
        ),
    )


def _row_content(row: object, fields: Any) -> dict[str, object]:
    return {
        str(field): _canonical_persistence_value(getattr(row, str(field), None))
        for field in fields
    }


def _canonical_persistence_value(value: object) -> object:
    if isinstance(value, datetime):
        normalized = _datetime_or_none(value)
        return normalized.isoformat() if normalized is not None else None
    if isinstance(value, Enum):
        return value.value
    return value


def _capture_replay_metadata(
    db: Session,
    captures: dict[tuple[str, int], object],
    *,
    populate_existing: bool = False,
    lock_for_settlement: bool = False,
) -> tuple[dict[tuple[str, int], Artifact], dict[tuple[str, int], str]]:
    """Resolve Artifact digests and MIME codebooks for a bounded capture batch."""

    artifact_ids_by_identity = {
        identity: artifact_id
        for identity, capture in captures.items()
        if (
            artifact_id := _positive_int(
                getattr(
                    capture,
                    "response_artifact_id" if identity[0] == "post" else "artifact_id",
                    None,
                )
            )
        )
        is not None
    }
    content_type_ids_by_identity = {
        identity: content_type_id
        for identity, capture in captures.items()
        if (
            content_type_id := _positive_int(
                getattr(capture, "content_type_code", None)
            )
        )
        is not None
    }
    artifact_query = db.query(Artifact).filter(
        Artifact.id.in_(set(artifact_ids_by_identity.values())),
        Artifact.is_deleted.is_(False),
    )
    content_type_query = db.query(ContentTypeCode).filter(
        ContentTypeCode.id.in_(set(content_type_ids_by_identity.values()))
    )
    if populate_existing:
        artifact_query = artifact_query.populate_existing()
        content_type_query = content_type_query.populate_existing()
    bind = db.get_bind()
    if (
        lock_for_settlement
        and bind is not None
        and bind.dialect.name != "sqlite"
    ):
        artifact_query = artifact_query.with_for_update()
        content_type_query = content_type_query.with_for_update()
    artifact_rows = artifact_query.all() if artifact_ids_by_identity else []
    content_type_rows = (
        content_type_query.all() if content_type_ids_by_identity else []
    )
    artifacts_by_id = {int(row.id): row for row in artifact_rows}
    content_types_by_id = {
        int(row.id): str(row.name)
        for row in content_type_rows
        if isinstance(row.name, str) and row.name.strip()
    }
    return (
        {
            identity: artifact
            for identity, artifact_id in artifact_ids_by_identity.items()
            if (artifact := artifacts_by_id.get(artifact_id)) is not None
        },
        {
            identity: content_type
            for identity, content_type_id in content_type_ids_by_identity.items()
            if (content_type := content_types_by_id.get(content_type_id)) is not None
        },
    )


def _capture_replay_metadata_is_complete(
    capture: object,
    *,
    capture_kind: str,
    artifact: object | None,
    content_type: str | None,
) -> bool:
    artifact_reference = getattr(
        capture,
        "response_artifact_id" if capture_kind == "post" else "artifact_id",
        None,
    )
    if artifact_reference is not None and (
        _positive_int(artifact_reference) is None
        or artifact is None
        or _artifact_digest(artifact) is None
    ):
        return False
    content_type_reference = getattr(capture, "content_type_code", None)
    return content_type_reference is None or (
        _positive_int(content_type_reference) is not None
        and isinstance(content_type, str)
        and bool(content_type.strip())
    )


def _capture_datetime(capture: object) -> datetime | None:
    return _datetime_or_none(getattr(capture, "finished_at", None) or getattr(capture, "started_at", None))


def _nearest_entry_from_row(
    row: ReplayUrlkeyCaptureIndex,
    *,
    urlkey: str,
    urlkey_hash_prefix: str,
    requested_timestamp: str | None,
    selected_side: str,
    distance_seconds: int | None,
) -> ReplayUrlkeyIndexNearestEntry | None:
    capture_datetime = _datetime_or_none(getattr(row, "capture_datetime", None))
    capture_kind = getattr(row, "capture_kind", None)
    capture_id = _positive_int(getattr(row, "capture_id", None))
    if capture_datetime is None or not isinstance(capture_kind, str) or capture_id is None:
        return None
    timestamp = _optional_str(getattr(row, "timestamp", None)) or cdxj_timestamp(capture_datetime)
    timemap_entry = {
        "capture_kind": capture_kind,
        "capture_id": capture_id,
        "datetime": format_datetime(capture_datetime.astimezone(timezone.utc), usegmt=True),
        "memento_url": f"/api/replay/{capture_kind}/{capture_id}/render",
    }
    return ReplayUrlkeyIndexNearestEntry(
        timemap_entry=timemap_entry,
        index_row=row,
        http_status=_http_status(row),
        mime=_optional_str(getattr(row, "mime", None)),
        digest=_optional_str(getattr(row, "digest", None)),
        distance_seconds=distance_seconds,
        lookup_evidence={
            "profile": "outbackcdx-inspired-urlkey-nearest-lookup-v1",
            "lookup_scope": "urlkey_timestamp_nearest",
            "urlkey": urlkey,
            "urlkey_hash_prefix": urlkey_hash_prefix,
            "requested_timestamp": requested_timestamp,
            "selected_timestamp": timestamp,
            "selected_side": selected_side,
            "distance_seconds": distance_seconds,
            "raw_url_returned": False,
        },
    )


def _datetime_or_none(value: object) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _capture_mime(capture: object, *, content_type: str | None = None) -> str | None:
    candidates: list[object] = [getattr(capture, "mime", None), content_type]
    headers = getattr(capture, "response_headers_json", None)
    if isinstance(headers, dict):
        for key, value in headers.items():
            if isinstance(key, str) and key.lower() == "content-type" and isinstance(value, str):
                candidates.append(value)
                break
    for candidate in candidates:
        value = _optional_str(candidate)
        if value is None:
            continue
        mime = value.split(";", 1)[0].strip().lower()
        if mime and len(mime) <= _MAX_REPLAY_MIME_CHARS:
            return mime
    return None


def _lookup_content_type_name(db: Session, code_id: int | None) -> str | None:
    code_id = _positive_int(code_id)
    if code_id is None:
        return None
    row = db.query(ContentTypeCode).filter(ContentTypeCode.id == code_id).one_or_none()
    name = getattr(row, "name", None) if row is not None else None
    return name if isinstance(name, str) and name.strip() else None


def _http_status(capture: object) -> int | None:
    value = getattr(capture, "http_status", None)
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _artifact_digest(artifact: object | None) -> str | None:
    digest = _optional_str(getattr(artifact, "content_hash", None))
    if digest is None:
        return None
    if len(digest) not in {32, 64}:
        return None
    if any(character not in "0123456789abcdef" for character in digest):
        return None
    return digest


def _positive_int(value: Any) -> int | None:
    return value if type(value) is int and 0 < value <= (2**63) - 1 else None


def _optional_str(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None
