"""Process-local cached name<->id codebooks (append-only reference tables).

Cache correctness rests on two rules. Entries are published only after the
owning session commits (``add_or_get_on_conflict`` merely flushes a savepoint,
so an id observed mid-transaction may vanish on rollback). Buckets are keyed
by the active trial schema because trial staging clones these tables and ids
differ per schema.
"""

from __future__ import annotations

from collections.abc import Callable
from threading import RLock

from sqlalchemy import event
from sqlalchemy.orm import Session

from webarchiver.db.concurrency import add_or_get_on_conflict
from webarchiver.db.models import ContentTypeCode, SchemeCode
from webarchiver.db.session import current_trial_schema
from webarchiver.http_content_type import normalize_content_type_header

_PENDING_INFO_KEY = "webarchiver_pending_codebook_cache"
_LOCK = RLock()
_REGISTRY: list[BidirectionalCodebook] = []


class BidirectionalCodebook:
    def __init__(self, model, *, normalize: Callable[[object], str | None] | None = None) -> None:
        self.model = model
        self._normalize = normalize or _normalize_token
        self._ids_by_name: dict[str, dict[str, int]] = {}
        self._names_by_id: dict[str, dict[int, str]] = {}
        _REGISTRY.append(self)

    def get_or_create(self, db: Session, name: str) -> int:
        normalized_name = self._normalize(name)
        if not normalized_name:
            raise ValueError("codebook name must not be empty")
        bucket = current_trial_schema() or "public"
        with _LOCK:
            cached = self._ids_by_name.get(bucket, {}).get(normalized_name)
        if cached is not None:
            return cached
        pending = _pending_value(db, self, bucket, "name", normalized_name)
        if isinstance(pending, int):
            return pending

        def lookup():
            return db.query(self.model).filter(self.model.name == normalized_name).one_or_none()

        row = lookup()
        if row is None:
            row = add_or_get_on_conflict(db, self.model(name=normalized_name), lookup)
        _stage_publish(db, self, bucket, normalized_name, row.id)
        return row.id

    def name_for(self, db: Session, code_id: int) -> str | None:
        bucket = current_trial_schema() or "public"
        with _LOCK:
            cached = self._names_by_id.get(bucket, {}).get(code_id)
        if cached is not None:
            return cached
        pending = _pending_value(db, self, bucket, "id", code_id)
        if isinstance(pending, str):
            return pending
        row = db.get(self.model, code_id)
        if row is None:
            return None
        _stage_publish(db, self, bucket, row.name, row.id)
        return row.name

    def _publish(self, bucket: str, name: str, code_id: int) -> None:
        self._ids_by_name.setdefault(bucket, {})[name] = code_id
        self._names_by_id.setdefault(bucket, {})[code_id] = name

    def _cached_entries(self) -> int:
        return sum(len(names) for names in self._ids_by_name.values())

    def _clear(self) -> None:
        self._ids_by_name.clear()
        self._names_by_id.clear()


def _stage_publish(
    db: Session,
    codebook: BidirectionalCodebook,
    bucket: str,
    name: str,
    code_id: int,
) -> None:
    info = getattr(db, "info", None)
    if info is None:  # non-Session test double: no commit event, so never publish
        return
    pending = info.setdefault(_PENDING_INFO_KEY, {})
    pending[(codebook, bucket, "name", name)] = code_id
    pending[(codebook, bucket, "id", code_id)] = name


def _pending_value(
    db: Session,
    codebook: BidirectionalCodebook,
    bucket: str,
    direction: str,
    value: str | int,
) -> str | int | None:
    info = getattr(db, "info", None)
    pending = info.get(_PENDING_INFO_KEY) if isinstance(info, dict) else None
    return pending.get((codebook, bucket, direction, value)) if isinstance(pending, dict) else None


@event.listens_for(Session, "after_commit")
def _publish_committed_codebook_entries(session: Session) -> None:
    if session.in_nested_transaction():
        return
    pending = session.info.pop(_PENDING_INFO_KEY, None)
    if not pending:
        return
    with _LOCK:
        for (codebook, bucket, direction, name), code_id in pending.items():
            if direction == "name":
                codebook._publish(bucket, name, code_id)


@event.listens_for(Session, "after_rollback")
def _discard_uncommitted_codebook_entries(session: Session) -> None:
    session.info.pop(_PENDING_INFO_KEY, None)


@event.listens_for(Session, "after_transaction_end")
def _discard_unsettled_codebook_entries(session: Session, transaction: object) -> None:
    if getattr(transaction, "parent", None) is None:
        session.info.pop(_PENDING_INFO_KEY, None)


def codebook_cache_info() -> dict[str, object]:
    with _LOCK:
        return {
            "profile": "webarchiver-codebook-cache-v1",
            "scope": "single_process_memory",
            "cached_entries": {
                codebook.model.__tablename__: codebook._cached_entries() for codebook in _REGISTRY
            },
        }


def clear_codebook_caches() -> None:
    with _LOCK:
        for codebook in _REGISTRY:
            codebook._clear()


def _normalize_token(value: object) -> str | None:
    normalized = str(value or "").strip().lower()
    return normalized or None


scheme_codes = BidirectionalCodebook(SchemeCode)
content_type_codes = BidirectionalCodebook(
    ContentTypeCode,
    normalize=normalize_content_type_header,
)
