from __future__ import annotations

from collections import OrderedDict
import copy
from dataclasses import dataclass
from datetime import UTC, datetime
import time
from typing import Generic, TypeVar
from urllib.parse import urlsplit

from sqlalchemy import insert
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from webarchiver.db.codebooks import scheme_codes
from webarchiver.db.models import GetUrl
from webarchiver.scheduler.domain_identity import extract_domain_parts
from webarchiver.script_runtime.contracts import UrlState
from webarchiver.storage.shared import (
    find_get_url_by_identity,
    get_or_create_full_domain,
    path_with_query,
    persisted_url_identity,
)


K = TypeVar("K")
V = TypeVar("V")


class TimedLruCache(Generic[K, V]):
    def __init__(
        self,
        *,
        max_entries: int = 2048,
        max_bytes: int = 1_048_576,
        ttl_seconds: float = 1.0,
    ) -> None:
        if max_entries < 1 or max_bytes < 1 or ttl_seconds <= 0:
            raise ValueError("cache limits must be positive")
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self.ttl_seconds = ttl_seconds
        self._items: OrderedDict[K, tuple[float, int, V]] = OrderedDict()
        self._bytes = 0

    def get(self, key: K) -> V | None:
        item = self._items.get(key)
        if item is None:
            return None
        created, size, value = item
        if time.monotonic() - created > self.ttl_seconds:
            self._items.pop(key, None)
            self._bytes -= size
            return None
        self._items.move_to_end(key)
        return value

    def put(self, key: K, value: V) -> None:
        previous = self._items.pop(key, None)
        if previous is not None:
            self._bytes -= previous[1]
        size = len(repr(key).encode("utf-8")) + len(repr(value).encode("utf-8"))
        self._items[key] = (time.monotonic(), size, value)
        self._bytes += size
        self._items.move_to_end(key)
        while len(self._items) > self.max_entries or self._bytes > self.max_bytes:
            _key, (_created, removed_size, _value) = self._items.popitem(last=False)
            self._bytes -= removed_size

    def discard(self, key: K) -> None:
        removed = self._items.pop(key, None)
        if removed is not None:
            self._bytes -= removed[1]

    def clear(self) -> None:
        self._items.clear()
        self._bytes = 0


@dataclass(slots=True)
class PendingUrlWrite:
    url: str
    first_seen_at: datetime
    last_seen_at: datetime
    score: int | None = None
    topic_score: int | None = None
    uncertainty: int | None = None

    def merge(
        self,
        *,
        seen_at: datetime,
        score: int | None,
        topic_score: int | None,
        uncertainty: int | None,
    ) -> None:
        self.first_seen_at = _earliest(self.first_seen_at, seen_at)
        self.last_seen_at = _latest(self.last_seen_at, seen_at)
        if score is not None:
            self.score = max(self.score or score, score)
        if topic_score is not None:
            self.topic_score = max(self.topic_score or topic_score, topic_score)
        if uncertainty is not None:
            self.uncertainty = uncertainty


class UrlOperationPool:
    def __init__(
        self,
        *,
        max_rows: int = 256,
        max_bytes: int = 1_048_576,
        max_delay_seconds: float = 0.1,
        read_cache_entries: int = 2048,
        read_cache_bytes: int = 1_048_576,
        read_ttl_seconds: float = 1.0,
    ) -> None:
        if max_rows < 1 or max_bytes < 1 or max_delay_seconds <= 0:
            raise ValueError("URL operation pool limits must be positive")
        self.max_rows = max_rows
        self.max_bytes = max_bytes
        self.max_delay_seconds = max_delay_seconds
        self._pending: dict[tuple[str, str, str], PendingUrlWrite] = {}
        self._pending_bytes = 0
        self._oldest_pending_at: float | None = None
        self._read_cache: TimedLruCache[tuple[str, str, str], UrlState] = TimedLruCache(
            max_entries=read_cache_entries,
            max_bytes=read_cache_bytes,
            ttl_seconds=read_ttl_seconds,
        )

    def submit(
        self,
        db,
        url: str,
        *,
        seen_at: datetime | None = None,
        score: int | None = None,
        topic_score: int | None = None,
        uncertainty: int | None = None,
    ) -> int | None:
        key = persisted_url_identity(url)
        now = seen_at or datetime.now(UTC)
        pending = self._pending.get(key)
        if pending is None:
            self._pending[key] = PendingUrlWrite(url, now, now, score, topic_score, uncertainty)
            self._pending_bytes += len(url.encode("utf-8")) + 128
            self._oldest_pending_at = self._oldest_pending_at or time.monotonic()
        else:
            pending.merge(
                seen_at=now,
                score=score,
                topic_score=topic_score,
                uncertainty=uncertainty,
            )
        self._read_cache.discard(key)
        if self.should_flush():
            return self.flush(db).get(key)
        return None

    def lookup(self, db, url: str) -> UrlState | None:
        key = persisted_url_identity(url)
        pending = self._pending.get(key)
        if pending is not None:
            return UrlState(url=pending.url, pending=True)
        cached = self._read_cache.get(key)
        if cached is not None:
            return cached
        row = find_get_url_by_identity(db, url)
        if row is None:
            return None
        state = _url_state(row)
        self._read_cache.put(key, state)
        return state

    def invalidate(self, url: str) -> None:
        self._read_cache.discard(persisted_url_identity(url))

    def checkpoint(self):
        return (
            copy.deepcopy(self._pending),
            self._pending_bytes,
            self._oldest_pending_at,
        )

    def restore(self, checkpoint) -> None:
        pending, pending_bytes, oldest_pending_at = checkpoint
        self._pending = pending
        self._pending_bytes = pending_bytes
        self._oldest_pending_at = oldest_pending_at
        self._read_cache.clear()

    def should_flush(self) -> bool:
        if not self._pending:
            return False
        oldest = self._oldest_pending_at or time.monotonic()
        return (
            len(self._pending) >= self.max_rows
            or self._pending_bytes >= self.max_bytes
            or time.monotonic() - oldest >= self.max_delay_seconds
        )

    def flush(self, db) -> dict[tuple[str, str, str], int]:
        if not self._pending:
            return {}
        pending = dict(self._pending)
        rows_by_group: dict[tuple[int, int], list[dict[str, object]]] = {}
        keys_by_group: dict[tuple[int, int], dict[str, tuple[str, str, str]]] = {}
        for key, item in pending.items():
            apex, _subdomain = extract_domain_parts(item.url)
            if not apex:
                continue
            full_domain = get_or_create_full_domain(db, item.url)
            scheme = urlsplit(item.url).scheme.lower()
            scheme_code = scheme_codes.get_or_create(db, scheme)
            group = (int(full_domain.id), int(scheme_code))
            path = path_with_query(item.url)
            rows_by_group.setdefault(group, []).append(
                {
                    "full_domain_id": full_domain.id,
                    "scheme_code": scheme_code,
                    "path": path,
                    "original_url": item.url,
                    "first_seen_at": item.first_seen_at,
                    "last_seen_at": item.last_seen_at,
                    "score": item.score or 0,
                    "topic_score": item.topic_score or 0,
                    "uncertainty": item.uncertainty if item.uncertainty is not None else 100,
                }
            )
            keys_by_group.setdefault(group, {})[path] = key

        for values in rows_by_group.values():
            _insert_urls_ignore_conflicts(db, values)

        result: dict[tuple[str, str, str], int] = {}
        for (full_domain_id, scheme_code), path_keys in keys_by_group.items():
            rows = (
                db.query(GetUrl)
                .filter(
                    GetUrl.full_domain_id == full_domain_id,
                    GetUrl.scheme_code == scheme_code,
                    GetUrl.path.in_(tuple(path_keys)),
                )
                .all()
            )
            for row in rows:
                key = path_keys[row.path]
                item = pending[key]
                row.first_seen_at = _earliest(row.first_seen_at, item.first_seen_at)
                row.last_seen_at = _latest(row.last_seen_at, item.last_seen_at)
                if item.score is not None:
                    row.score = max(row.score or 0, item.score)
                if item.topic_score is not None:
                    row.topic_score = max(row.topic_score or 0, item.topic_score)
                if item.uncertainty is not None:
                    row.uncertainty = item.uncertainty
                row.is_deleted = False
                row.deleted_at = None
                result[key] = int(row.id)
                self._read_cache.put(key, _url_state(row))
        db.flush()
        self._pending.clear()
        self._pending_bytes = 0
        self._oldest_pending_at = None
        return result

    def clear(self) -> None:
        self._pending.clear()
        self._pending_bytes = 0
        self._oldest_pending_at = None
        self._read_cache.clear()

    def status(self) -> dict[str, object]:
        return {
            "pending_rows": len(self._pending),
            "pending_bytes": self._pending_bytes,
            "max_rows": self.max_rows,
            "max_bytes": self.max_bytes,
            "max_delay_seconds": self.max_delay_seconds,
        }


def _insert_urls_ignore_conflicts(db, values: list[dict[str, object]]) -> None:
    bind = db.get_bind()
    dialect = bind.dialect.name if bind is not None else ""
    if dialect == "postgresql":
        statement = postgresql_insert(GetUrl).values(values).on_conflict_do_nothing(
            index_elements=["full_domain_id", "scheme_code", "path"]
        )
    elif dialect == "sqlite":
        statement = sqlite_insert(GetUrl).values(values).on_conflict_do_nothing(
            index_elements=["full_domain_id", "scheme_code", "path"]
        )
    else:
        statement = insert(GetUrl).values(values)
    db.execute(statement)


def _url_state(row: GetUrl) -> UrlState:
    return UrlState(
        url=str(row.original_url),
        url_id=int(row.id),
        last_attempted_at=row.last_attempted_at,
        last_success_at=row.last_success_at,
        last_capture_id=row.last_capture_id,
        last_http_status=row.last_http_status,
        last_error_kind=row.last_error_kind,
        consecutive_failures=int(row.consecutive_failures or 0),
        content_signature=row.content_signature,
    )


def _earliest(left: datetime | None, right: datetime) -> datetime:
    return right if left is None or _utc(right) < _utc(left) else left


def _latest(left: datetime | None, right: datetime) -> datetime:
    return right if left is None or _utc(right) > _utc(left) else left


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


__all__ = ["TimedLruCache", "UrlOperationPool"]
