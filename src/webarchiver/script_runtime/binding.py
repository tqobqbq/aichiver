from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Callable, Iterator

import xxhash
from sqlalchemy import select
from sqlalchemy.orm import Session

from webarchiver.replay.urlkey_index import (
    CaptureReplayPersistenceIdentity,
    ReplayUrlkeyIndexPersistenceError,
    capture_replay_persistence_identity,
    first_changed_capture_replay_identity,
    replay_urlkey_capture_index_is_persisted,
)
from webarchiver.script_runtime.custom_tables import CustomTableUnitOfWork
from webarchiver.script_runtime.url_pool import UrlOperationPool
from webarchiver.settings import get_settings


class CapturePersistenceOrigin(StrEnum):
    """Trusted platform classification for a capture identity."""

    PLATFORM_STORE = "platform_store"


@dataclass(frozen=True, slots=True)
class CapturePersistenceReceipt:
    """Platform-issued evidence describing where persistence happened."""

    origin: CapturePersistenceOrigin


PLATFORM_STORE_RECEIPT = CapturePersistenceReceipt(CapturePersistenceOrigin.PLATFORM_STORE)
MAX_CAPTURE_ID = (2**63) - 1
DEFAULT_CAPTURE_TRANSACTION_MAX_ROWS = 4096
DEFAULT_ARTIFACT_TRACE_MAX_ROWS = 16_384
DEFAULT_RECORD_TRANSACTION_MAX_ROWS = 4096
_ARTIFACT_VERIFY_BATCH_SIZE = 500


class ScriptWriteBudgetExceeded(RuntimeError):
    """A root script transaction exceeded a fixed-size persistence ledger."""


class ScriptRecordPersistenceError(RuntimeError):
    """A platform record write could not be proven before root commit."""


class NestedCaptureRecordError(RuntimeError):
    """A nested capture tried to consume its root frame's record writer."""


def normalize_capture_id(value: object) -> int | None:
    """Accept only exact positive BIGINT identities."""

    if isinstance(value, int) and not isinstance(value, bool):
        return value if 0 < value <= MAX_CAPTURE_ID else None
    return None


@dataclass(frozen=True, slots=True)
class RecordedCapture:
    """One platform-stored capture, observed at the store primitive.

    The platform's own channel for "what did this script frame capture":
    execute_with_script and site_ai execution read it from the runtime
    instead of parsing the script's (free-form) return value. ``result`` is
    the platform-side evidence dict (capture identity, content type,
    discovery counts, codec assert, escalation outcome). The immutable
    persistence receipt identifies the platform store channel. Hand-constructed
    values have no receipt unless a platform persistence primitive explicitly
    supplies one; the receipt is still only a classification hint, while the
    UoW ledger and Capture+Replay database facts are authoritative.
    """

    kind: str
    id: int
    persistence_receipt: CapturePersistenceReceipt | None = field(
        default=None,
        kw_only=True,
    )
    result: dict = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CaptureRecordWriteRequest:
    """Private script-to-runtime record write issued by ``store_capture``."""

    capture_kind: str
    capture_id: int
    evidence: dict[str, object]
    record_view: dict[str, object] | None
    stored_artifact_ids: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class CaptureRecordWriteReceipt:
    """Platform proof that a capture's record write was validated and settled."""

    evidence: dict[str, object]
    record_count: int
    saved_record_count: int | None
    record_identities: tuple[RecordPersistenceIdentity, ...]


CaptureRecordWriter = Callable[[CaptureRecordWriteRequest], CaptureRecordWriteReceipt]


@dataclass(frozen=True, slots=True)
class RecordPersistenceIdentity:
    """Exact persisted row identity and platform-owned content proof."""

    row_id: int
    content_hash: str

    def __post_init__(self) -> None:
        if not _is_positive_int(self.row_id):
            raise ValueError("record persistence identity requires a positive row id")
        normalized_hash = str(self.content_hash).strip().casefold()
        if len(normalized_hash) != 32 or any(
            character not in "0123456789abcdef" for character in normalized_hash
        ):
            raise ValueError("record persistence identity requires an XXH3-128 hash")
        object.__setattr__(self, "content_hash", normalized_hash)


def record_persistence_identity(row: object) -> RecordPersistenceIdentity:
    """Capture the relationship-bearing content of one Site-AI record row."""

    row_id = getattr(row, "id", None)
    if not _is_positive_int(row_id):
        raise ScriptRecordPersistenceError(
            "record write did not return a durable row identity"
        )
    payload = {
        "apex_domain_id": getattr(row, "apex_domain_id", None),
        "site_package_id": getattr(row, "site_package_id", None),
        "script_id": getattr(row, "script_id", None),
        "source_url": getattr(row, "source_url", None),
        "record_key": getattr(row, "record_key", None),
        "record_type": getattr(row, "record_type", None),
        "stage": getattr(row, "stage", None),
        "staging_run_id": getattr(row, "staging_run_id", None),
        "record_json": getattr(row, "record_json", None),
        "artifact_refs_json": getattr(row, "artifact_refs_json", None),
        "is_deleted": getattr(row, "is_deleted", None),
        "deleted_at": getattr(row, "deleted_at", None),
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return RecordPersistenceIdentity(
        row_id=int(row_id),
        content_hash=xxhash.xxh3_128_hexdigest(encoded),
    )


def verify_record_persistence_identities(
    db: Session,
    identities: tuple[RecordPersistenceIdentity, ...],
) -> None:
    """Lock and re-prove every exact row immediately before settlement."""

    if any(not isinstance(identity, RecordPersistenceIdentity) for identity in identities):
        raise TypeError("record persistence proof must use typed identities")
    expected = {identity.row_id: identity for identity in identities}
    if len(expected) != len(identities):
        raise ScriptRecordPersistenceError(
            "record persistence proof contains duplicate row identities"
        )
    if not expected:
        return

    from sqlalchemy import select

    from webarchiver.db.models import SiteAiRecordView

    # Settlement must prove the values that commit would persist.  Do not
    # rely on Session autoflush: authored render code may disable it or leave
    # relationship-bearing ORM changes pending until the root commit.
    db.flush()
    rows = db.scalars(
        select(SiteAiRecordView)
        .where(
            SiteAiRecordView.id.in_(expected),
            SiteAiRecordView.is_deleted.is_(False),
        )
        .execution_options(populate_existing=True)
        .with_for_update()
    ).all()
    by_id = {int(row.id): row for row in rows}
    if set(by_id) != set(expected):
        raise ScriptRecordPersistenceError(
            "record write receipt is missing an active database row"
        )
    for row_id, identity in expected.items():
        if record_persistence_identity(by_id[row_id]) != identity:
            raise ScriptRecordPersistenceError(
                "record write changed before root transaction settlement"
            )


@dataclass(slots=True)
class RecordPersistenceUnitOfWork:
    """Root-shared Site-AI record identities awaiting the outer commit."""

    pending_records: list[RecordPersistenceIdentity] = field(default_factory=list)
    rejection_reason: str | None = field(default=None, init=False)
    max_rows: int = DEFAULT_RECORD_TRANSACTION_MAX_ROWS

    def __post_init__(self) -> None:
        if (
            isinstance(self.max_rows, bool)
            or not isinstance(self.max_rows, int)
            or self.max_rows <= 0
        ):
            raise ValueError("record transaction max_rows must be a positive integer")

    def checkpoint(self) -> int:
        return len(self.pending_records)

    def reject_nested_capture(self) -> None:
        self.rejection_reason = (
            "record-producing Site-AI captures must run in the root script frame"
        )
        self.require_writable()

    def require_writable(self) -> None:
        if self.rejection_reason is not None:
            raise NestedCaptureRecordError(self.rejection_reason)

    def record(self, identities: tuple[RecordPersistenceIdentity, ...]) -> None:
        self.require_writable()
        if any(not isinstance(identity, RecordPersistenceIdentity) for identity in identities):
            raise TypeError("record persistence requires typed identities")
        row_ids = [identity.row_id for identity in identities]
        if len(set(row_ids)) != len(row_ids):
            raise ValueError("record persistence receipt contains duplicate row ids")
        existing = {identity.row_id for identity in self.pending_records}
        if existing.intersection(row_ids):
            raise ValueError("record persistence row was recorded more than once")
        if len(self.pending_records) + len(identities) > self.max_rows:
            raise ScriptWriteBudgetExceeded(
                "root script transaction exceeded its record persistence budget"
            )
        self.pending_records.extend(identities)

    def restore(self, checkpoint: int) -> None:
        if (
            isinstance(checkpoint, bool)
            or not isinstance(checkpoint, int)
            or checkpoint < 0
            or checkpoint > len(self.pending_records)
        ):
            raise ValueError("record persistence checkpoint is invalid")
        del self.pending_records[checkpoint:]

    def verify_pending_records(self, db: Session) -> None:
        self.require_writable()
        verify_record_persistence_identities(
            db,
            tuple(self.pending_records),
        )

    def settle_root_transaction(self) -> None:
        self.pending_records.clear()
        self.rejection_reason = None


@dataclass(slots=True)
class CapturePersistenceUnitOfWork:
    """Root-shared platform-store identities awaiting the outer commit."""

    pending_platform_stores: list[CaptureSettlementReceipt] = field(
        default_factory=list
    )
    pending_reuses: list[CaptureSettlementReceipt] = field(
        default_factory=list
    )
    max_rows: int = DEFAULT_CAPTURE_TRANSACTION_MAX_ROWS

    def __post_init__(self) -> None:
        if isinstance(self.max_rows, bool) or not isinstance(self.max_rows, int) or self.max_rows <= 0:
            raise ValueError("capture transaction max_rows must be a positive integer")

    def checkpoint(self) -> tuple[int, int]:
        return len(self.pending_platform_stores), len(self.pending_reuses)

    def record_platform_store(
        self,
        receipt: CaptureSettlementReceipt,
    ) -> None:
        self._record(receipt, reused=False)

    def record_reuse(self, receipt: CaptureSettlementReceipt) -> None:
        self._record(receipt, reused=True)

    def _record(
        self,
        receipt: CaptureSettlementReceipt,
        *,
        reused: bool,
    ) -> None:
        if not isinstance(receipt, CaptureSettlementReceipt):
            raise TypeError("Capture persistence requires a typed settlement receipt")
        if len(self.pending_platform_stores) + len(self.pending_reuses) >= self.max_rows:
            raise ScriptWriteBudgetExceeded(
                "root script transaction exceeded its Capture persistence budget"
            )
        existing = {
            item.capture.key
            for item in (*self.pending_platform_stores, *self.pending_reuses)
        }
        if receipt.capture.key in existing:
            raise ValueError("Capture persistence identity was recorded more than once")
        (self.pending_reuses if reused else self.pending_platform_stores).append(receipt)

    def restore(self, checkpoint: tuple[int, int]) -> None:
        if (
            not isinstance(checkpoint, tuple)
            or len(checkpoint) != 2
            or any(isinstance(value, bool) or not isinstance(value, int) for value in checkpoint)
            or checkpoint[0] < 0
            or checkpoint[1] < 0
            or checkpoint[0] > len(self.pending_platform_stores)
            or checkpoint[1] > len(self.pending_reuses)
        ):
            raise ValueError("capture persistence checkpoint is invalid")
        del self.pending_platform_stores[checkpoint[0] :]
        del self.pending_reuses[checkpoint[1] :]

    def verify_pending_platform_stores(self, db: Session) -> None:
        """Reject missing or changed Capture+Replay relationship bundles."""

        if not isinstance(db, Session):
            for receipt in self.settlement_receipts():
                if replay_urlkey_capture_index_is_persisted(
                    db,
                    capture_kind=receipt.capture.capture_kind,
                    capture_id=receipt.capture.capture_id,
                ):
                    continue
                raise ReplayUrlkeyIndexPersistenceError(
                    "platform store is missing its capture or replay index row: "
                    f"{receipt.capture.capture_kind}:{receipt.capture.capture_id}"
                )
            return
        verify_capture_settlement_relationships(
            db,
            self.settlement_receipts(),
        )

    def settle_root_transaction(self) -> None:
        self.pending_platform_stores.clear()
        self.pending_reuses.clear()

    def contains_platform_store(self, capture_kind: str, capture_id: int) -> bool:
        return any(
            receipt.capture.key == (capture_kind, capture_id)
            for receipt in self.pending_platform_stores
        )

    def settlement_receipts(self) -> tuple[CaptureSettlementReceipt, ...]:
        return tuple((*self.pending_platform_stores, *self.pending_reuses))

    @property
    def has_pending_platform_store(self) -> bool:
        return bool(self.pending_platform_stores)


@dataclass(frozen=True, slots=True)
class ArtifactPersistenceIdentity:
    """Immutable Artifact metadata needed to re-prove one physical range."""

    artifact_id: int
    file_id: int
    offset: int
    size_bytes: int
    content_hash: str

    def __post_init__(self) -> None:
        if not _is_positive_int(self.artifact_id) or not _is_positive_int(self.file_id):
            raise ValueError("Artifact persistence identity requires positive ids")
        if (
            isinstance(self.offset, bool)
            or not isinstance(self.offset, int)
            or self.offset < 0
            or isinstance(self.size_bytes, bool)
            or not isinstance(self.size_bytes, int)
            or self.size_bytes < 0
        ):
            raise ValueError("Artifact persistence identity has an invalid range")
        normalized_hash = str(self.content_hash).strip().casefold()
        if len(normalized_hash) != 32 or any(
            character not in "0123456789abcdef" for character in normalized_hash
        ):
            raise ValueError("Artifact persistence identity requires an XXH3-128 hash")
        object.__setattr__(self, "content_hash", normalized_hash)

    @property
    def storage_path(self) -> str:
        return f"artifact-pack://{self.file_id}/{self.offset}/{self.size_bytes}"

    @property
    def physical_identity(self) -> tuple[int, int, int, str]:
        return self.file_id, self.offset, self.size_bytes, self.content_hash


def artifact_persistence_identity(row: object) -> ArtifactPersistenceIdentity:
    """Capture exact immutable metadata from a platform-returned Artifact."""

    try:
        return ArtifactPersistenceIdentity(
            artifact_id=int(getattr(row, "id")),
            file_id=int(getattr(row, "file_id")),
            offset=int(getattr(row, "offset")),
            size_bytes=int(getattr(row, "size_bytes")),
            content_hash=str(getattr(row, "content_hash")),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("platform artifact store returned invalid metadata") from exc


def verify_artifact_persistence_identities(
    db: Session,
    identities: tuple[ArtifactPersistenceIdentity, ...]
    | list[ArtifactPersistenceIdentity],
) -> None:
    """Lock metadata and stream-hash every unique physical range once."""

    from webarchiver.db.models import Artifact, ArtifactFile
    from webarchiver.storage.factory import build_artifact_storage
    from webarchiver.storage.shared import ArtifactReuseIntegrityError

    if any(not isinstance(identity, ArtifactPersistenceIdentity) for identity in identities):
        raise TypeError("Artifact settlement requires typed identities")
    expected_by_id: dict[int, ArtifactPersistenceIdentity] = {}
    for identity in identities:
        previous = expected_by_id.setdefault(identity.artifact_id, identity)
        if previous != identity:
            raise ArtifactReuseIntegrityError(
                "Artifact settlement contains conflicting metadata receipts"
            )
    if not expected_by_id:
        return

    # Authored code may turn autoflush off or mutate with raw SQL while ORM
    # rows remain cached. Flush first, then force every locked query to replace
    # identity-map state with the transaction's actual database values.
    db.flush()
    rows_by_id: dict[int, Artifact] = {}
    artifact_ids = sorted(expected_by_id)
    for start in range(0, len(artifact_ids), _ARTIFACT_VERIFY_BATCH_SIZE):
        chunk = artifact_ids[start : start + _ARTIFACT_VERIFY_BATCH_SIZE]
        rows = db.scalars(
            select(Artifact)
            .where(Artifact.id.in_(chunk), Artifact.is_deleted.is_(False))
            .order_by(Artifact.id.asc())
            .execution_options(populate_existing=True)
            .with_for_update()
        ).all()
        rows_by_id.update({int(row.id): row for row in rows})
    if set(rows_by_id) != set(expected_by_id):
        raise ArtifactReuseIntegrityError(
            "stored Artifact receipt is missing an active database row"
        )

    current_by_id = {
        artifact_id: artifact_persistence_identity(row)
        for artifact_id, row in rows_by_id.items()
    }
    for artifact_id, expected in expected_by_id.items():
        if current_by_id[artifact_id] != expected:
            raise ArtifactReuseIntegrityError(
                "stored Artifact metadata changed before root settlement"
            )

    file_ids = sorted({identity.file_id for identity in expected_by_id.values()})
    files_by_id: dict[int, ArtifactFile] = {}
    for start in range(0, len(file_ids), _ARTIFACT_VERIFY_BATCH_SIZE):
        chunk = file_ids[start : start + _ARTIFACT_VERIFY_BATCH_SIZE]
        rows = db.scalars(
            select(ArtifactFile)
            .where(ArtifactFile.id.in_(chunk))
            .order_by(ArtifactFile.id.asc())
            .execution_options(populate_existing=True)
            .with_for_update()
        ).all()
        files_by_id.update({int(row.id): row for row in rows})
    for identity in expected_by_id.values():
        file_row = files_by_id.get(identity.file_id)
        written_bytes = getattr(file_row, "written_bytes", None)
        if (
            isinstance(written_bytes, bool)
            or not isinstance(written_bytes, int)
            or written_bytes < identity.offset + identity.size_bytes
        ):
            raise ArtifactReuseIntegrityError(
                "stored Artifact range exceeds its database packfile extent"
            )

    try:
        storage = build_artifact_storage()
        unique_ranges = {
            identity.physical_identity: identity
            for identity in expected_by_id.values()
        }
        for identity in unique_ranges.values():
            matches_identity = getattr(storage, "matches_content_identity", None)
            if callable(matches_identity):
                matches = matches_identity(
                    identity.storage_path,
                    size_bytes=identity.size_bytes,
                    content_hash=identity.content_hash,
                )
            else:
                data = storage.get_bytes(identity.storage_path)
                matches = (
                    isinstance(data, bytes)
                    and len(data) == identity.size_bytes
                    and xxhash.xxh3_128_hexdigest(data) == identity.content_hash
                )
            if matches is not True:
                raise ArtifactReuseIntegrityError(
                    "stored Artifact bytes changed before root settlement"
                )
    except ArtifactReuseIntegrityError:
        raise
    except Exception as exc:
        raise ArtifactReuseIntegrityError(
            "stored Artifact bytes are unavailable during root settlement"
        ) from exc


@dataclass(frozen=True, slots=True)
class CaptureSettlementReceipt:
    """Compact store-time proof carried to later scheduling settlement."""

    capture: CaptureReplayPersistenceIdentity
    artifacts: tuple[ArtifactPersistenceIdentity, ...]


def capture_artifact_persistence_identities(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
    lock_for_settlement: bool = False,
) -> tuple[ArtifactPersistenceIdentity, ...]:
    """Resolve response and POST-request Artifact receipts for one Capture."""

    key = (str(capture_kind).strip().lower(), capture_id)
    if key[0] not in {"get", "post"} or not _is_positive_int(key[1]):
        raise ValueError("capture_kind must be get or post")
    db.flush()
    identities = _capture_artifact_identities_by_key(
        db,
        (key,),
        lock_for_settlement=lock_for_settlement,
    )
    if key not in identities:
        raise ReplayUrlkeyIndexPersistenceError(
            f"Capture disappeared while issuing Artifact receipts: {capture_kind}:{capture_id}"
        )
    return identities[key]


def _capture_artifact_identities_by_key(
    db: Session,
    keys: tuple[tuple[str, int], ...],
    *,
    lock_for_settlement: bool,
) -> dict[tuple[str, int], tuple[ArtifactPersistenceIdentity, ...]]:
    """Resolve Capture dependencies with fixed-query, fixed-bind chunks."""

    from webarchiver.db.models import Artifact, GetCapture, PostCapture, RequestBody

    bind = db.get_bind()
    lock_rows = (
        lock_for_settlement
        and bind is not None
        and bind.dialect.name != "sqlite"
    )
    captures: dict[tuple[str, int], object] = {}
    for kind, model in (("get", GetCapture), ("post", PostCapture)):
        ids = sorted(capture_id for item_kind, capture_id in keys if item_kind == kind)
        for start in range(0, len(ids), _ARTIFACT_VERIFY_BATCH_SIZE):
            statement = (
                select(model)
                .where(
                    model.id.in_(ids[start : start + _ARTIFACT_VERIFY_BATCH_SIZE]),
                    model.is_deleted.is_(False),
                )
                .order_by(model.id.asc())
                .execution_options(populate_existing=True)
            )
            if lock_rows:
                statement = statement.with_for_update()
            captures.update(
                {
                    (kind, int(row.id)): row
                    for row in db.scalars(statement).all()
                }
            )

    request_ids = sorted(
        {
            request_id
            for key, capture in captures.items()
            if key[0] == "post"
            and (
                request_id := normalize_capture_id(
                    getattr(capture, "request_body_id", None)
                )
            )
            is not None
        }
    )
    requests: dict[int, object] = {}
    for start in range(0, len(request_ids), _ARTIFACT_VERIFY_BATCH_SIZE):
        statement = (
            select(RequestBody)
            .where(RequestBody.id.in_(request_ids[start : start + _ARTIFACT_VERIFY_BATCH_SIZE]))
            .order_by(RequestBody.id.asc())
            .execution_options(populate_existing=True)
        )
        if lock_rows:
            statement = statement.with_for_update()
        requests.update(
            {int(row.id): row for row in db.scalars(statement).all()}
        )

    artifact_ids_by_key: dict[tuple[str, int], tuple[int, ...]] = {}
    all_artifact_ids: set[int] = set()
    for key, capture in captures.items():
        artifact_ids: list[int] = []
        response_reference = getattr(
            capture,
            "artifact_id" if key[0] == "get" else "response_artifact_id",
            None,
        )
        response_id = normalize_capture_id(response_reference)
        status = getattr(capture, "status", None)
        status_value = getattr(status, "value", status)
        if response_reference is not None and response_id is None:
            raise ReplayUrlkeyIndexPersistenceError(
                f"Capture has an invalid response Artifact reference: {key[0]}:{key[1]}"
            )
        if status_value == "completed" and response_id is None:
            raise ReplayUrlkeyIndexPersistenceError(
                f"completed {key[0].upper()} Capture has no response Artifact: {key[1]}"
            )
        if response_id is not None:
            artifact_ids.append(response_id)
        if key[0] == "post":
            request_id = normalize_capture_id(
                getattr(capture, "request_body_id", None)
            )
            request = requests.get(request_id)
            if request_id is None or request is None:
                raise ReplayUrlkeyIndexPersistenceError(
                    f"POST Capture has no persisted RequestBody: {key[1]}"
                )
            request_artifact_id = normalize_capture_id(
                getattr(request, "artifact_id", None)
            )
            if request_artifact_id is None:
                raise ReplayUrlkeyIndexPersistenceError(
                    f"POST RequestBody has no valid Artifact: {key[1]}"
                )
            artifact_ids.append(request_artifact_id)
        ordered = tuple(dict.fromkeys(artifact_ids))
        artifact_ids_by_key[key] = ordered
        all_artifact_ids.update(ordered)

    artifacts: dict[int, object] = {}
    sorted_artifact_ids = sorted(all_artifact_ids)
    for start in range(0, len(sorted_artifact_ids), _ARTIFACT_VERIFY_BATCH_SIZE):
        statement = (
            select(Artifact)
            .where(
                Artifact.id.in_(
                    sorted_artifact_ids[
                        start : start + _ARTIFACT_VERIFY_BATCH_SIZE
                    ]
                ),
                Artifact.is_deleted.is_(False),
            )
            .order_by(Artifact.id.asc())
            .execution_options(populate_existing=True)
        )
        if lock_rows:
            statement = statement.with_for_update()
        artifacts.update(
            {int(row.id): row for row in db.scalars(statement).all()}
        )
    for key, artifact_ids in artifact_ids_by_key.items():
        if any(artifact_id not in artifacts for artifact_id in artifact_ids):
            raise ReplayUrlkeyIndexPersistenceError(
                f"Capture references a missing active Artifact: {key[0]}:{key[1]}"
            )
    return {
        key: tuple(
            artifact_persistence_identity(artifacts[artifact_id])
            for artifact_id in artifact_ids
        )
        for key, artifact_ids in artifact_ids_by_key.items()
    }


def capture_settlement_receipt(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> CaptureSettlementReceipt:
    """Issue the compact Capture+Replay+Artifact receipt at store visibility."""

    return CaptureSettlementReceipt(
        capture=capture_replay_persistence_identity(
            db,
            capture_kind=capture_kind,
            capture_id=capture_id,
        ),
        artifacts=capture_artifact_persistence_identities(
            db,
            capture_kind=capture_kind,
            capture_id=capture_id,
        ),
    )


def verify_capture_settlement_receipts(
    db: Session,
    receipts: tuple[CaptureSettlementReceipt, ...]
    | list[CaptureSettlementReceipt],
) -> None:
    """Re-prove buffered outcomes before a scheduler may advance."""

    verify_capture_settlement_relationships(db, receipts)
    verify_artifact_persistence_identities(
        db,
        tuple(
            identity
            for receipt in receipts
            for identity in receipt.artifacts
        ),
    )


def verify_capture_settlement_relationships(
    db: Session,
    receipts: tuple[CaptureSettlementReceipt, ...]
    | list[CaptureSettlementReceipt],
) -> None:
    """Re-derive Capture Artifact dependencies and match store-time receipts."""

    if any(not isinstance(receipt, CaptureSettlementReceipt) for receipt in receipts):
        raise TypeError("Capture settlement requires typed receipts")
    if len(receipts) > DEFAULT_CAPTURE_TRANSACTION_MAX_ROWS:
        raise ReplayUrlkeyIndexPersistenceError(
            "Capture settlement exceeds its bounded receipt limit"
        )
    invalid = first_changed_capture_replay_identity(
        db,
        tuple(receipt.capture for receipt in receipts),
    )
    if invalid is not None:
        raise ReplayUrlkeyIndexPersistenceError(
            "buffered Capture+Replay state changed before settlement: "
            f"{invalid.capture_kind}:{invalid.capture_id}"
        )
    current_by_key = _capture_artifact_identities_by_key(
        db,
        tuple(receipt.capture.key for receipt in receipts),
        lock_for_settlement=True,
    )
    for receipt in receipts:
        if current_by_key.get(receipt.capture.key) != receipt.artifacts:
            raise ReplayUrlkeyIndexPersistenceError(
                "Capture Artifact dependencies changed before settlement: "
                f"{receipt.capture.capture_kind}:{receipt.capture.capture_id}"
            )


@dataclass(slots=True)
class StoredArtifactTrace:
    """Root-shared typed receipts for every platform-authorized Artifact."""

    identities: list[ArtifactPersistenceIdentity] = field(default_factory=list)
    max_rows: int = DEFAULT_ARTIFACT_TRACE_MAX_ROWS
    _by_artifact_id: dict[int, ArtifactPersistenceIdentity] = field(
        default_factory=dict,
        init=False,
        repr=False,
    )

    def __post_init__(self) -> None:
        if isinstance(self.max_rows, bool) or not isinstance(self.max_rows, int) or self.max_rows <= 0:
            raise ValueError("artifact trace max_rows must be a positive integer")
        initial = tuple(self.identities)
        self.identities = []
        for identity in initial:
            self.record(identity)

    def checkpoint(self) -> int:
        return len(self.identities)

    def record(self, identity: ArtifactPersistenceIdentity) -> None:
        if not isinstance(identity, ArtifactPersistenceIdentity):
            raise TypeError("stored Artifact trace requires a typed identity")
        existing = self._by_artifact_id.get(identity.artifact_id)
        if existing is not None and existing != identity:
            from webarchiver.storage.shared import ArtifactReuseIntegrityError

            raise ArtifactReuseIntegrityError(
                "Artifact metadata changed while recording its receipt"
            )
        if len(self.identities) >= self.max_rows:
            raise ScriptWriteBudgetExceeded(
                "root script transaction exceeded its Artifact receipt budget"
            )
        self.identities.append(identity)
        self._by_artifact_id.setdefault(identity.artifact_id, identity)

    def ensure(self, identity: ArtifactPersistenceIdentity) -> None:
        """Include a Capture dependency without duplicating an existing receipt."""

        if not isinstance(identity, ArtifactPersistenceIdentity):
            raise TypeError("stored Artifact trace requires a typed identity")
        existing = self._by_artifact_id.get(identity.artifact_id)
        if existing is None:
            self.record(identity)
        elif existing != identity:
            from webarchiver.storage.shared import ArtifactReuseIntegrityError

            raise ArtifactReuseIntegrityError(
                "Artifact metadata changed while issuing Capture receipts"
            )

    def ids_since(self, checkpoint: int) -> tuple[int, ...]:
        if (
            isinstance(checkpoint, bool)
            or not isinstance(checkpoint, int)
            or checkpoint < 0
            or checkpoint > len(self.identities)
        ):
            raise ValueError("stored artifact checkpoint is invalid")
        return tuple(identity.artifact_id for identity in self.identities[checkpoint:])

    def restore(self, checkpoint: int) -> None:
        """Forget store receipts produced by a rolled-back nested frame."""

        if (
            isinstance(checkpoint, bool)
            or not isinstance(checkpoint, int)
            or checkpoint < 0
            or checkpoint > len(self.identities)
        ):
            raise ValueError("stored artifact checkpoint is invalid")
        del self.identities[checkpoint:]
        self._by_artifact_id = {
            identity.artifact_id: identity for identity in self.identities
        }

    def verify_pending_artifacts(self, db: Session) -> None:
        if isinstance(db, Session):
            verify_artifact_persistence_identities(db, tuple(self.identities))

    def clear(self) -> None:
        self.identities.clear()
        self._by_artifact_id.clear()

    @property
    def returned_ids(self) -> list[int]:
        return [identity.artifact_id for identity in self.identities]


@dataclass(slots=True)
class ScriptRuntime:
    db: Session
    script_id: int
    script_path: str
    scripts_root: Path
    route_resolver: object
    url_pool: UrlOperationPool = field(default_factory=lambda: _default_url_pool())
    # One process-local, thread-safe limiter is shared by parent/child script
    # frames. A spawned plan process builds its own empty singleton by design.
    rate_limiter: object = field(default_factory=lambda: _default_rate_limiter())
    call_stack: tuple[tuple[str, str, str], ...] = ()
    max_route_depth: int = 16
    transaction_depth: int = 0
    # Plan runners set this so convenience capture helpers join the outer
    # scheduler transaction instead of committing independently.
    defer_commit: bool = False
    recorded_capture: RecordedCapture | None = None
    # Shared by every child frame. Child capture sinks remain isolated, while
    # persistence pending in any frame must reach the root execution boundary.
    persistence_uow: CapturePersistenceUnitOfWork = field(default_factory=lambda: _default_capture_uow())
    # Proof that this execution really invoked the platform store primitive.
    # The object is intentionally shared by child frames; a routed child may
    # download media on behalf of its parent while capture sinks stay local.
    stored_artifacts: StoredArtifactTrace = field(default_factory=lambda: _default_artifact_trace())
    # Insert and mutation budgets are cumulative across every child frame and
    # settle only with the root database transaction.
    custom_table_uow: CustomTableUnitOfWork = field(
        default_factory=CustomTableUnitOfWork
    )
    record_uow: RecordPersistenceUnitOfWork = field(
        default_factory=RecordPersistenceUnitOfWork
    )
    # Site-AI injects one platform-owned writer. The script calls it directly
    # from store_capture; full records never cross the execution result seam.
    capture_record_writer: CaptureRecordWriter | None = field(
        default=None,
        repr=False,
    )
    _capture_record_receipt: CaptureRecordWriteReceipt | None = field(
        default=None,
        init=False,
        repr=False,
    )
    # A caller can disable URL discovery for one capture execution while
    # retaining the normal fetch/store path.  This policy lives on the
    # runtime rather than the HTTP request spec so transport providers never
    # see scheduling strategy as request data.
    discovery_enabled: bool = True

    def child(self, *, script_id: int, script_path: str, action: str, url: str) -> "ScriptRuntime":
        frame = (action, url, script_path)
        if frame in self.call_stack:
            raise RuntimeError(f"recursive script route detected for {url}")
        if len(self.call_stack) >= self.max_route_depth:
            raise RuntimeError("script route depth exceeded")
        return replace(
            self,
            script_id=script_id,
            script_path=script_path,
            call_stack=(*self.call_stack, frame),
            transaction_depth=self.transaction_depth + 1,
            recorded_capture=None,  # per-frame sink: a child's capture is its own
        )

    def record_capture(self, capture: RecordedCapture) -> None:
        if not isinstance(capture, RecordedCapture):
            raise TypeError("runtime capture must be a RecordedCapture")
        self.recorded_capture = capture

    def record_platform_store(self, capture: RecordedCapture) -> None:
        if capture.persistence_receipt != PLATFORM_STORE_RECEIPT:
            raise ValueError("platform store capture requires a platform_store receipt")
        receipt = (
            capture_settlement_receipt(
                self.db,
                capture_kind=capture.kind,
                capture_id=capture.id,
            )
            if isinstance(self.db, Session)
            else _adapter_capture_settlement_receipt(capture)
        )
        self.persistence_uow.record_platform_store(receipt)
        for identity in receipt.artifacts:
            self.stored_artifacts.ensure(identity)
        self.recorded_capture = capture

    def record_reused_capture(self, capture: RecordedCapture) -> None:
        """Bind an existing Capture to fresh relational and byte receipts."""

        if capture.persistence_receipt != PLATFORM_STORE_RECEIPT:
            raise ValueError("reused capture requires a platform_store receipt")
        receipt = (
            capture_settlement_receipt(
                self.db,
                capture_kind=capture.kind,
                capture_id=capture.id,
            )
            if isinstance(self.db, Session)
            else _adapter_capture_settlement_receipt(capture)
        )
        self.persistence_uow.record_reuse(receipt)
        for identity in receipt.artifacts:
            self.stored_artifacts.ensure(identity)
        self.recorded_capture = capture

    def primary_capture(self) -> RecordedCapture | None:
        return self.recorded_capture

    def write_capture_record(
        self,
        capture: RecordedCapture,
        record_view: dict[str, object] | None,
    ) -> RecordedCapture:
        """Run the platform record writer and retain only its bounded receipt."""

        if not isinstance(capture, RecordedCapture):
            raise TypeError("capture record write requires a RecordedCapture")
        if record_view is not None and not isinstance(record_view, dict):
            raise TypeError("capture record_view must be a dictionary or None")
        writer = self.capture_record_writer
        if writer is None:
            if record_view is not None:
                raise RuntimeError(
                    "record-producing capture has no platform record writer"
                )
            return capture
        self.record_uow.require_writable()
        if self.transaction_depth > 0:
            if record_view is not None:
                self.record_uow.reject_nested_capture()
            # Auxiliary child captures remain first-class Capture+Replay facts,
            # but only the root frame owns the Site-AI record writer.
            return capture
        if self._capture_record_receipt is not None:
            raise RuntimeError("capture record writer was invoked more than once")

        receipt = writer(
            CaptureRecordWriteRequest(
                capture_kind=capture.kind,
                capture_id=capture.id,
                evidence=dict(capture.result),
                record_view=dict(record_view) if record_view is not None else None,
                stored_artifact_ids=tuple(self.stored_artifacts.returned_ids),
            )
        )
        if not isinstance(receipt, CaptureRecordWriteReceipt):
            raise TypeError("capture record writer returned an invalid receipt")
        if not isinstance(receipt.evidence, dict) or any(
            not isinstance(key, str) for key in receipt.evidence
        ):
            raise TypeError("capture record writer returned invalid evidence")
        if {"record_view", "saved_records"}.intersection(receipt.evidence):
            raise ValueError("capture record writer leaked private record payloads")
        if not _is_nonnegative_int(receipt.record_count):
            raise ValueError("capture record writer returned an invalid record count")
        if (
            receipt.saved_record_count is not None
            and not _is_nonnegative_int(receipt.saved_record_count)
        ):
            raise ValueError("capture record writer returned an invalid saved count")
        if not isinstance(receipt.record_identities, tuple) or any(
            not isinstance(identity, RecordPersistenceIdentity)
            for identity in receipt.record_identities
        ):
            raise ValueError("capture record writer returned invalid row identities")
        row_ids = [identity.row_id for identity in receipt.record_identities]
        if len(set(row_ids)) != len(row_ids):
            raise ValueError("capture record writer returned duplicate row identities")
        if (
            receipt.saved_record_count is not None
            and receipt.saved_record_count != len(receipt.record_identities)
        ):
            raise ValueError("capture record writer saved count does not match its rows")

        normalized = CaptureRecordWriteReceipt(
            evidence=dict(receipt.evidence),
            record_count=receipt.record_count,
            saved_record_count=receipt.saved_record_count,
            record_identities=receipt.record_identities,
        )
        self.record_uow.record(normalized.record_identities)
        recorded = replace(capture, result=dict(normalized.evidence))
        self._capture_record_receipt = normalized
        self.recorded_capture = recorded
        return recorded

    @property
    def capture_record_receipt(self) -> CaptureRecordWriteReceipt | None:
        return self._capture_record_receipt

    def stored_artifact_checkpoint(self) -> int:
        return self.stored_artifacts.checkpoint()

    def record_stored_artifact(self, artifact: object) -> None:
        self.stored_artifacts.record(artifact_persistence_identity(artifact))

    def record_stored_artifact_id(self, artifact_id: int) -> None:
        """Resolve a receipt by id for platform adapters lacking the row object."""

        if isinstance(self.db, Session):
            from webarchiver.db.models import Artifact

            artifact = self.db.get(Artifact, artifact_id)
            if artifact is None:
                raise ValueError("stored Artifact id has no database row")
            self.record_stored_artifact(artifact)
            return
        if not _is_positive_int(artifact_id):
            raise ValueError("stored Artifact id must be positive")
        self.stored_artifacts.record(
            ArtifactPersistenceIdentity(
                artifact_id=artifact_id,
                file_id=artifact_id,
                offset=0,
                size_bytes=0,
                content_hash=xxhash.xxh3_128_hexdigest(b""),
            )
        )

    def stored_artifact_ids_since(self, checkpoint: int) -> tuple[int, ...]:
        return self.stored_artifacts.ids_since(checkpoint)

    def restore_stored_artifacts(self, checkpoint: int) -> None:
        self.stored_artifacts.restore(checkpoint)

    def capture_settlement_receipts(self) -> tuple[CaptureSettlementReceipt, ...]:
        return self.persistence_uow.settlement_receipts()

    def settle_root_transaction(self) -> None:
        self.persistence_uow.settle_root_transaction()
        self.stored_artifacts.clear()
        self.custom_table_uow.settle_root_transaction()
        self.record_uow.settle_root_transaction()
        self._capture_record_receipt = None

    def verify_pending_artifacts(self, db: Session) -> None:
        """Prove Capture dependencies and standalone Artifact writes together."""

        if not isinstance(db, Session):
            return
        capture_artifacts = tuple(
            identity
            for receipt in self.persistence_uow.settlement_receipts()
            for identity in receipt.artifacts
        )
        verify_artifact_persistence_identities(
            db,
            (*capture_artifacts, *self.stored_artifacts.identities),
        )


@dataclass(frozen=True, slots=True)
class _RuntimeBinding:
    """Immutable platform snapshot of one bound script frame."""

    runtime: ScriptRuntime = field(repr=False)
    db: Session = field(repr=False)
    script_id: int
    persistence_uow: CapturePersistenceUnitOfWork = field(repr=False)
    stored_artifacts: StoredArtifactTrace = field(repr=False)
    custom_table_uow: CustomTableUnitOfWork = field(repr=False)
    record_uow: RecordPersistenceUnitOfWork = field(repr=False)
    capture_record_writer: CaptureRecordWriter | None = field(repr=False)

    @classmethod
    def capture(cls, runtime: ScriptRuntime) -> "_RuntimeBinding":
        if not isinstance(runtime, ScriptRuntime):
            raise TypeError("bound runtime must be a ScriptRuntime")
        return cls(
            runtime=runtime,
            db=runtime.db,
            script_id=runtime.script_id,
            persistence_uow=runtime.persistence_uow,
            stored_artifacts=runtime.stored_artifacts,
            custom_table_uow=runtime.custom_table_uow,
            record_uow=runtime.record_uow,
            capture_record_writer=runtime.capture_record_writer,
        )

    def verify(self) -> None:
        if (
            self.runtime.db is not self.db
            or self.runtime.script_id != self.script_id
            or self.runtime.persistence_uow is not self.persistence_uow
            or self.runtime.stored_artifacts is not self.stored_artifacts
            or self.runtime.custom_table_uow is not self.custom_table_uow
            or self.runtime.record_uow is not self.record_uow
            or self.runtime.capture_record_writer is not self.capture_record_writer
        ):
            raise RuntimeError("bound script runtime identity changed after binding")


_CURRENT_RUNTIME: ContextVar[_RuntimeBinding | None] = ContextVar(
    "webarchiver_script_runtime",
    default=None,
)


def _current_runtime_binding() -> _RuntimeBinding:
    binding = _CURRENT_RUNTIME.get()
    if binding is None:
        raise RuntimeError("script API called outside a bound script runtime")
    binding.verify()
    return binding


def current_runtime() -> ScriptRuntime:
    return _current_runtime_binding().runtime


@contextmanager
def bind_runtime(runtime: ScriptRuntime) -> Iterator[ScriptRuntime]:
    from webarchiver.db.session import bind_script_controlled_session

    token = _CURRENT_RUNTIME.set(_RuntimeBinding.capture(runtime))
    try:
        with bind_script_controlled_session(runtime.db):
            yield runtime
    finally:
        _CURRENT_RUNTIME.reset(token)


def commit_runtime_unit_of_work(
    db: Session,
    runtime: ScriptRuntime,
    *,
    commit: Callable[[], None] | None = None,
) -> None:
    """Verify every shared platform store, then settle one root transaction."""

    try:
        runtime.persistence_uow.verify_pending_platform_stores(db)
        runtime.record_uow.verify_pending_records(db)
        # Artifact proof is deliberately last: record validation/rendering may
        # have touched Artifact rows or pack bytes after Capture storage.
        runtime.verify_pending_artifacts(db)
        from webarchiver.db.session import authorize_script_session_commit

        with authorize_script_session_commit(db):
            (commit or db.commit)()
    except BaseException as failure:
        try:
            db.rollback()
        except BaseException as rollback_failure:
            raise BaseExceptionGroup(
                "root script transaction failed and rollback also failed",
                (failure, rollback_failure),
            )
        raise
    finally:
        runtime.settle_root_transaction()


def _default_capture_uow() -> CapturePersistenceUnitOfWork:
    return CapturePersistenceUnitOfWork(
        max_rows=get_settings().script_capture_transaction_max_rows,
    )


def _adapter_capture_settlement_receipt(
    capture: RecordedCapture,
) -> CaptureSettlementReceipt:
    """Represent lightweight non-SQLAlchemy adapters; production never uses it."""

    return CaptureSettlementReceipt(
        capture=CaptureReplayPersistenceIdentity(
            capture_kind=capture.kind,
            capture_id=capture.id,
            content_hash="0" * 64,
        ),
        artifacts=(),
    )


def _default_artifact_trace() -> StoredArtifactTrace:
    return StoredArtifactTrace(
        max_rows=get_settings().script_artifact_trace_max_rows,
    )


def _default_url_pool() -> UrlOperationPool:
    settings = get_settings()
    return UrlOperationPool(
        max_rows=settings.script_url_buffer_max_rows,
        max_bytes=settings.script_url_buffer_max_bytes,
        max_total_rows=settings.script_url_transaction_max_rows,
        max_total_bytes=settings.script_url_transaction_max_bytes,
        max_delay_seconds=settings.script_url_buffer_max_delay_ms / 1000.0,
        read_cache_entries=settings.script_url_read_cache_entries,
        read_cache_bytes=settings.script_url_read_cache_max_bytes,
        read_ttl_seconds=settings.script_url_read_cache_ttl_seconds,
    )


def _default_rate_limiter():
    from webarchiver.capture.politeness import apex_throttle

    return apex_throttle()


def _is_nonnegative_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


__all__ = [
    "ArtifactPersistenceIdentity",
    "CapturePersistenceOrigin",
    "CapturePersistenceReceipt",
    "CapturePersistenceUnitOfWork",
    "CaptureRecordWriteReceipt",
    "CaptureRecordWriteRequest",
    "CaptureRecordWriter",
    "CaptureSettlementReceipt",
    "CustomTableUnitOfWork",
    "NestedCaptureRecordError",
    "PLATFORM_STORE_RECEIPT",
    "RecordedCapture",
    "RecordPersistenceIdentity",
    "RecordPersistenceUnitOfWork",
    "ScriptRuntime",
    "ScriptRecordPersistenceError",
    "ScriptWriteBudgetExceeded",
    "StoredArtifactTrace",
    "artifact_persistence_identity",
    "bind_runtime",
    "capture_artifact_persistence_identities",
    "capture_settlement_receipt",
    "commit_runtime_unit_of_work",
    "current_runtime",
    "normalize_capture_id",
    "record_persistence_identity",
    "verify_artifact_persistence_identities",
    "verify_capture_settlement_receipts",
    "verify_capture_settlement_relationships",
    "verify_record_persistence_identities",
]
