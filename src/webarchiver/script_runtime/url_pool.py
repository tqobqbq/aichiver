from __future__ import annotations

from collections import OrderedDict
import copy
from dataclasses import dataclass
from datetime import UTC, datetime
import time
from typing import Generic, TypeVar

from sqlalchemy import case, event, func
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from webarchiver.db.codebooks import scheme_codes
from webarchiver.db.models import ApexDomain, FullDomain, GetUrl
from webarchiver.scheduler.domain_identity import extract_domain_parts
from webarchiver.script_runtime.contracts import UrlAdmission, UrlState
from webarchiver.storage.shared import (
    find_get_url_by_identity,
    path_with_query,
    persisted_url_identity,
)
from webarchiver.url_identity import canonical_wire_url


K = TypeVar("K")
V = TypeVar("V")
_TRANSACTIONAL_CACHE_POOLS_KEY = "webarchiver.url_pool_transactional_caches"
MAX_URL_BATCH_BIND_PARAMETERS = 32_768
_APEX_DOMAIN_BINDS_PER_ROW = 11
_FULL_DOMAIN_BINDS_PER_ROW = 4
_GET_URL_BINDS_PER_ROW = 11
_URL_STATEMENT_FIXED_BINDS = 2


class UrlWriteSetFull(RuntimeError):
    """The bounded URL write-set must flush before accepting another row."""


class UrlWriteBudgetExceeded(RuntimeError):
    """The root script transaction exhausted its URL-write budget."""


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
        max_total_rows: int = 4096,
        max_total_bytes: int = 16 * 1_048_576,
        max_bind_parameters: int = MAX_URL_BATCH_BIND_PARAMETERS,
        max_delay_seconds: float = 0.1,
        read_cache_entries: int = 2048,
        read_cache_bytes: int = 1_048_576,
        read_ttl_seconds: float = 1.0,
    ) -> None:
        for name, value in (
            ("max_rows", max_rows),
            ("max_bytes", max_bytes),
            ("max_total_rows", max_total_rows),
            ("max_total_bytes", max_total_bytes),
            ("max_bind_parameters", max_bind_parameters),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"URL operation pool {name} must be a positive integer")
        if (
            isinstance(max_delay_seconds, bool)
            or not isinstance(max_delay_seconds, (int, float))
            or max_delay_seconds <= 0
        ):
            raise ValueError("URL operation pool max_delay_seconds must be positive")
        if max_total_rows < max_rows or max_total_bytes < max_bytes:
            raise ValueError("URL transaction limits must cover one complete batch")
        if max_bind_parameters < _URL_STATEMENT_FIXED_BINDS + max(
            _APEX_DOMAIN_BINDS_PER_ROW,
            _FULL_DOMAIN_BINDS_PER_ROW,
            _GET_URL_BINDS_PER_ROW,
        ):
            raise ValueError("URL bind parameter limit cannot hold one complete row")
        if max_bind_parameters > MAX_URL_BATCH_BIND_PARAMETERS:
            raise ValueError(
                "URL bind parameter limit cannot exceed the platform hard limit"
            )
        self.max_rows = max_rows
        self.max_bytes = max_bytes
        self.max_total_rows = max_total_rows
        self.max_total_bytes = max_total_bytes
        self.max_bind_parameters = max_bind_parameters
        self.max_delay_seconds = max_delay_seconds
        self._pending: dict[tuple[str, str, str], PendingUrlWrite] = {}
        self._pending_bytes = 0
        self._oldest_pending_at: float | None = None
        self._submitted_rows = 0
        self._submitted_bytes = 0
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
        try:
            key = self.stage(
                url,
                seen_at=seen_at,
                score=score,
                topic_score=topic_score,
                uncertainty=uncertainty,
            )
        except UrlWriteSetFull:
            self.flush(db)
            key = self.stage(
                url,
                seen_at=seen_at,
                score=score,
                topic_score=topic_score,
                uncertainty=uncertainty,
            )
        return self.flush(db).get(key) if self.should_flush() else None

    def stage(
        self,
        url: str,
        *,
        seen_at: datetime | None = None,
        score: int | None = None,
        topic_score: int | None = None,
        uncertainty: int | None = None,
    ) -> tuple[str, str, str]:
        """Add one write without I/O while enforcing the configured hard bounds."""

        url = canonical_wire_url(url)
        score = _score(score, field="score")
        topic_score = _score(topic_score, field="topic_score")
        uncertainty = _score(uncertainty, field="uncertainty")
        pending_size = _pending_url_bytes(url, max_bytes=self.max_bytes)
        key = persisted_url_identity(url)
        if key not in self._pending:
            if self._pending and (
                len(self._pending) >= self.max_rows
                or self._pending_bytes + pending_size > self.max_bytes
                or self._pending_delay_expired()
            ):
                raise UrlWriteSetFull("URL write-set must flush before staging another row")
        if (
            self._submitted_rows >= self.max_total_rows
            or self._submitted_bytes + pending_size > self.max_total_bytes
        ):
            raise UrlWriteBudgetExceeded(
                "root script transaction exceeded its URL-write budget"
            )
        now = _utc(seen_at or datetime.now(UTC))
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
        self._submitted_rows += 1
        self._submitted_bytes += pending_size
        self._read_cache.discard(key)
        return key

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
        self._cache_state(db, key, state)
        return state

    def invalidate(self, url: str) -> None:
        self._read_cache.discard(persisted_url_identity(url))

    def checkpoint(self):
        return (
            copy.deepcopy(self._pending),
            self._pending_bytes,
            self._oldest_pending_at,
            self._submitted_rows,
            self._submitted_bytes,
        )

    def restore(self, checkpoint) -> None:
        (
            pending,
            pending_bytes,
            oldest_pending_at,
            submitted_rows,
            submitted_bytes,
        ) = checkpoint
        self._pending = pending
        self._pending_bytes = pending_bytes
        self._oldest_pending_at = oldest_pending_at
        self._submitted_rows = submitted_rows
        self._submitted_bytes = submitted_bytes
        self._read_cache.clear()

    def should_flush(self) -> bool:
        if not self._pending:
            return False
        return (
            len(self._pending) >= self.max_rows
            or self._pending_bytes >= self.max_bytes
            or self._pending_delay_expired()
        )

    def _pending_delay_expired(self) -> bool:
        return (
            self._oldest_pending_at is not None
            and time.monotonic() - self._oldest_pending_at >= self.max_delay_seconds
        )

    def flush(self, db) -> dict[tuple[str, str, str], int]:
        return {
            key: admission.url_id
            for key, admission in self.flush_with_history(db).items()
        }

    def flush_with_history(
        self,
        db,
    ) -> dict[tuple[str, str, str], UrlAdmission]:
        """Flush once and retain the durable state seen before this insert."""

        if not self._pending:
            return {}
        pending = dict(self._pending)
        rows_by_group: dict[tuple[int, int], list[dict[str, object]]] = {}
        keys_by_group: dict[tuple[int, int], dict[str, tuple[str, str, str]]] = {}
        explicit_uncertainty_identities: set[tuple[int, int, str]] = set()
        domain_batches: dict[
            tuple[str, str | None],
            list[tuple[tuple[str, str, str], PendingUrlWrite]],
        ] = {}
        for key, item in pending.items():
            apex, subdomain = extract_domain_parts(item.url)
            if not apex:
                continue
            domain_batches.setdefault((apex, subdomain), []).append((key, item))

        full_domain_ids = _upsert_full_domain_batch(
            db,
            domain_batches,
            max_bind_parameters=self.max_bind_parameters,
        )
        for domain_key, domain_batch in domain_batches.items():
            full_domain_id = full_domain_ids[domain_key]
            for key, item in domain_batch:
                scheme_code = scheme_codes.get_or_create(db, key[0])
                group = (full_domain_id, int(scheme_code))
                path = path_with_query(item.url)
                identity = (full_domain_id, int(scheme_code), path)
                if item.uncertainty is not None:
                    explicit_uncertainty_identities.add(identity)
                rows_by_group.setdefault(group, []).append(
                    {
                        "full_domain_id": full_domain_id,
                        "scheme_code": scheme_code,
                        "path": path,
                        "original_url": item.url,
                        "first_seen_at": item.first_seen_at,
                        "last_seen_at": item.last_seen_at,
                        "score": item.score or 0,
                        "topic_score": item.topic_score or 0,
                        "uncertainty": (
                            item.uncertainty if item.uncertainty is not None else 100
                        ),
                    }
                )
                keys_by_group.setdefault(group, {})[path] = key

        all_url_values = [
            value
            for values in rows_by_group.values()
            for value in values
        ]
        result: dict[tuple[str, str, str], UrlAdmission] = {}
        rows_by_identity = _insert_urls_ignore_conflicts(
            db,
            all_url_values,
            max_bind_parameters=self.max_bind_parameters,
        )
        inserted = set(rows_by_identity)
        for update_uncertainty in (False, True):
            values = [
                value
                for value in all_url_values
                if _url_value_identity(value) not in inserted
                if (
                    _url_value_identity(value) in explicit_uncertainty_identities
                ) == update_uncertainty
            ]
            rows_by_identity.update(
                _upsert_url_values(
                    db,
                    values,
                    update_uncertainty=update_uncertainty,
                    max_bind_parameters=self.max_bind_parameters,
                )
            )
        expected_identities = {_url_value_identity(value) for value in all_url_values}
        if set(rows_by_identity) != expected_identities:
            raise RuntimeError("bulk URL upsert did not return every pending identity")
        for identity, row in rows_by_identity.items():
            key = keys_by_group[identity[:2]][identity[2]]
            result[key] = UrlAdmission(
                url_id=int(row.id),
                existed_before=identity not in inserted,
                last_success_at_before=(
                    row.last_success_at if identity not in inserted else None
                ),
            )
            self._cache_state(db, key, _url_state(row))
        if set(result) != set(pending):
            raise RuntimeError("bulk URL admission did not return every pending identity")
        self._pending.clear()
        self._pending_bytes = 0
        self._oldest_pending_at = None
        return result

    def clear(self) -> None:
        self._pending.clear()
        self._pending_bytes = 0
        self._oldest_pending_at = None
        self._submitted_rows = 0
        self._submitted_bytes = 0
        self._read_cache.clear()

    def _cache_state(
        self,
        db,
        key: tuple[str, str, str],
        state: UrlState,
    ) -> None:
        self._read_cache.put(key, state)
        if isinstance(db, Session) and db.in_transaction():
            db.info.setdefault(_TRANSACTIONAL_CACHE_POOLS_KEY, set()).add(self)

    def status(self) -> dict[str, object]:
        return {
            "pending_rows": len(self._pending),
            "pending_bytes": self._pending_bytes,
            "max_rows": self.max_rows,
            "max_bytes": self.max_bytes,
            "submitted_rows": self._submitted_rows,
            "submitted_bytes": self._submitted_bytes,
            "max_total_rows": self.max_total_rows,
            "max_total_bytes": self.max_total_bytes,
            "max_bind_parameters": self.max_bind_parameters,
            "max_delay_seconds": self.max_delay_seconds,
        }


def _pending_url_bytes(url: str, *, max_bytes: int | None = None) -> int:
    if not isinstance(url, str):
        raise TypeError("URL must be a string")
    # UTF-8 is never shorter than the Python character count. Reject an
    # obviously oversized authored value before encoding it, so the size guard
    # itself cannot allocate an arbitrarily large temporary byte string.
    if max_bytes is not None and len(url) > max_bytes - 128:
        raise ValueError("URL exceeds the write-set byte limit")
    size = len(url.encode("utf-8")) + 128
    if max_bytes is not None and size > max_bytes:
        raise ValueError("URL exceeds the write-set byte limit")
    return size


def _upsert_full_domain_batch(
    db,
    domain_batches: dict[
        tuple[str, str | None],
        list[tuple[tuple[str, str, str], PendingUrlWrite]],
    ],
    *,
    max_bind_parameters: int,
) -> dict[tuple[str, str | None], int]:
    """Resolve every discovery domain in dependency order with bounded SQL.

    Apex rows are written first because ``full_domains.apex_domain_id`` is a
    real foreign key.  Both levels use conflict-safe ``RETURNING`` statements;
    ids are never inferred from a local sequence or input order.  The caller
    retains its pending URL write-set until all later URL work succeeds.
    """

    if not domain_batches:
        return {}

    apex_schemes: dict[str, set[str]] = {}
    for (apex, _subdomain), items in domain_batches.items():
        schemes = apex_schemes.setdefault(apex, set())
        schemes.update(key[0] for key, _item in items)

    apex_values = [
        {
            "apex_hostname": apex,
            "seen_http": "http" in apex_schemes[apex],
            "seen_https": "https" in apex_schemes[apex],
            "is_deleted": False,
            "deleted_at": None,
        }
        for apex in sorted(apex_schemes)
    ]
    apex_rows = []
    for chunk in _bind_limited_chunks(
        apex_values,
        max_bind_parameters=max_bind_parameters,
        binds_per_row=_APEX_DOMAIN_BINDS_PER_ROW,
    ):
        apex_insert = _dialect_insert(db, ApexDomain).values(chunk)
        apex_statement = apex_insert.on_conflict_do_update(
            index_elements=["apex_hostname"],
            set_={
                # Concurrent batches observing different schemes must only add
                # evidence; neither writer may turn a previously true flag false.
                "seen_http": ApexDomain.seen_http | apex_insert.excluded.seen_http,
                "seen_https": ApexDomain.seen_https | apex_insert.excluded.seen_https,
                "is_deleted": False,
                "deleted_at": None,
                "updated_at": func.now(),
            },
        ).returning(ApexDomain)
        apex_rows.extend(
            db.scalars(
                apex_statement,
                execution_options={"populate_existing": True},
            ).all()
        )
    apex_ids = {
        str(row.apex_hostname): int(row.id)
        for row in apex_rows
    }
    if set(apex_ids) != set(apex_schemes):
        raise RuntimeError("bulk apex-domain upsert did not return every requested id")

    full_domain_values = [
        {
            "apex_domain_id": apex_ids[apex],
            "subdomain": subdomain,
            "is_deleted": False,
            "deleted_at": None,
        }
        for apex, subdomain in sorted(
            domain_batches,
            key=lambda item: (item[0], item[1] or ""),
        )
    ]
    root_values = [value for value in full_domain_values if value["subdomain"] is None]
    subdomain_values = [value for value in full_domain_values if value["subdomain"] is not None]

    full_domain_ids_by_db_key: dict[tuple[int, str | None], int] = {}
    for chunk in _bind_limited_chunks(
        root_values,
        max_bind_parameters=max_bind_parameters,
        binds_per_row=_FULL_DOMAIN_BINDS_PER_ROW,
    ):
        root_insert = _dialect_insert(db, FullDomain).values(chunk)
        root_statement = root_insert.on_conflict_do_update(
            index_elements=["apex_domain_id"],
            index_where=FullDomain.subdomain.is_(None),
            set_={
                "is_deleted": False,
                "deleted_at": None,
                "updated_at": func.now(),
            },
        ).returning(FullDomain)
        root_rows = db.scalars(
            root_statement,
            execution_options={"populate_existing": True},
        ).all()
        full_domain_ids_by_db_key.update(
            {
                (int(row.apex_domain_id), row.subdomain): int(row.id)
                for row in root_rows
            }
        )
    for chunk in _bind_limited_chunks(
        subdomain_values,
        max_bind_parameters=max_bind_parameters,
        binds_per_row=_FULL_DOMAIN_BINDS_PER_ROW,
    ):
        subdomain_insert = _dialect_insert(db, FullDomain).values(chunk)
        subdomain_statement = subdomain_insert.on_conflict_do_update(
            index_elements=["apex_domain_id", "subdomain"],
            index_where=FullDomain.subdomain.is_not(None),
            set_={
                "is_deleted": False,
                "deleted_at": None,
                "updated_at": func.now(),
            },
        ).returning(FullDomain)
        subdomain_rows = db.scalars(
            subdomain_statement,
            execution_options={"populate_existing": True},
        ).all()
        full_domain_ids_by_db_key.update(
            {
                (int(row.apex_domain_id), str(row.subdomain)): int(row.id)
                for row in subdomain_rows
            }
        )

    result = {
        (apex, subdomain): full_domain_ids_by_db_key[(apex_ids[apex], subdomain)]
        for apex, subdomain in domain_batches
        if (apex_ids[apex], subdomain) in full_domain_ids_by_db_key
    }
    if set(result) != set(domain_batches):
        raise RuntimeError("bulk full-domain upsert did not return every requested id")
    return result


def _dialect_insert(db, model):
    bind = db.get_bind()
    dialect = bind.dialect.name if bind is not None else ""
    if dialect == "postgresql":
        return postgresql_insert(model)
    if dialect == "sqlite":
        return sqlite_insert(model)
    raise RuntimeError(f"atomic URL admission is unsupported for {dialect or 'unknown'}")


def _insert_urls_ignore_conflicts(
    db,
    values: list[dict[str, object]],
    *,
    max_bind_parameters: int,
) -> dict[tuple[int, int, str], GetUrl]:
    """Insert atomically and return the durable rows created by this call."""

    if not values:
        return {}
    rows = []
    for chunk in _bind_limited_chunks(
        values,
        max_bind_parameters=max_bind_parameters,
        binds_per_row=_GET_URL_BINDS_PER_ROW,
    ):
        statement = _dialect_insert(db, GetUrl).values(chunk).on_conflict_do_nothing(
            index_elements=["full_domain_id", "scheme_code", "path"]
        )
        rows.extend(
            db.scalars(
                statement.returning(GetUrl),
                execution_options={"populate_existing": True},
            ).all()
        )
    return {
        (int(row.full_domain_id), int(row.scheme_code), str(row.path)): row
        for row in rows
    }


def _upsert_url_values(
    db,
    values: list[dict[str, object]],
    *,
    update_uncertainty: bool,
    max_bind_parameters: int,
) -> dict[tuple[int, int, str], GetUrl]:
    """Atomically merge one bounded URL group and return every durable row."""

    if not values:
        return {}
    rows = []
    for chunk in _bind_limited_chunks(
        values,
        max_bind_parameters=max_bind_parameters,
        binds_per_row=_GET_URL_BINDS_PER_ROW,
    ):
        insert = _dialect_insert(db, GetUrl).values(chunk)
        excluded = insert.excluded
        first_seen_at = case(
            (GetUrl.first_seen_at.is_(None), excluded.first_seen_at),
            (excluded.first_seen_at < GetUrl.first_seen_at, excluded.first_seen_at),
            else_=GetUrl.first_seen_at,
        )
        last_seen_at = case(
            (GetUrl.last_seen_at.is_(None), excluded.last_seen_at),
            (excluded.last_seen_at > GetUrl.last_seen_at, excluded.last_seen_at),
            else_=GetUrl.last_seen_at,
        )
        score = case(
            (GetUrl.score.is_(None), excluded.score),
            (excluded.score > GetUrl.score, excluded.score),
            else_=GetUrl.score,
        )
        topic_score = case(
            (GetUrl.topic_score.is_(None), excluded.topic_score),
            (excluded.topic_score > GetUrl.topic_score, excluded.topic_score),
            else_=GetUrl.topic_score,
        )
        statement = insert.on_conflict_do_update(
            index_elements=["full_domain_id", "scheme_code", "path"],
            set_={
                "first_seen_at": first_seen_at,
                "last_seen_at": last_seen_at,
                "score": score,
                "topic_score": topic_score,
                "uncertainty": (
                    excluded.uncertainty
                    if update_uncertainty
                    else GetUrl.uncertainty
                ),
                "is_deleted": False,
                "deleted_at": None,
                "updated_at": func.now(),
            },
        ).returning(GetUrl)
        rows.extend(
            db.scalars(
                statement,
                execution_options={"populate_existing": True},
            ).all()
        )
    return {
        (int(row.full_domain_id), int(row.scheme_code), str(row.path)): row
        for row in rows
    }


def _bind_limited_chunks(
    values: list[dict[str, object]],
    *,
    max_bind_parameters: int,
    binds_per_row: int,
):
    chunk_size = (
        max_bind_parameters - _URL_STATEMENT_FIXED_BINDS
    ) // binds_per_row
    if chunk_size < 1:
        raise ValueError("SQL bind parameter limit cannot hold one complete row")
    for offset in range(0, len(values), chunk_size):
        yield values[offset : offset + chunk_size]


def _url_value_identity(value: dict[str, object]) -> tuple[int, int, str]:
    return (
        int(value["full_domain_id"]),
        int(value["scheme_code"]),
        str(value["path"]),
    )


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
    )


def _earliest(left: datetime | None, right: datetime) -> datetime:
    return right if left is None or _utc(right) < _utc(left) else left


def _latest(left: datetime | None, right: datetime) -> datetime:
    return right if left is None or _utc(right) > _utc(left) else left


def _score(value: int | None, *, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
        raise ValueError(f"URL {field} must be an integer between 0 and 100")
    return value


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


@event.listens_for(Session, "after_commit")
def _settle_committed_url_pool_caches(session: Session) -> None:
    if not session.in_nested_transaction():
        session.info.pop(_TRANSACTIONAL_CACHE_POOLS_KEY, None)


@event.listens_for(Session, "after_rollback")
def _discard_rolled_back_url_pool_caches(session: Session) -> None:
    pools = session.info.pop(_TRANSACTIONAL_CACHE_POOLS_KEY, ())
    for pool in pools:
        pool._read_cache.clear()


@event.listens_for(Session, "after_transaction_end")
def _discard_unsettled_url_pool_caches(session: Session, transaction: object) -> None:
    if getattr(transaction, "parent", None) is not None:
        return
    pools = session.info.pop(_TRANSACTIONAL_CACHE_POOLS_KEY, ())
    for pool in pools:
        pool._read_cache.clear()


__all__ = [
    "TimedLruCache",
    "UrlOperationPool",
    "UrlWriteBudgetExceeded",
    "UrlWriteSetFull",
]
