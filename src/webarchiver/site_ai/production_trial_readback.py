"""Host-only, same-transaction readback of trial locator manifests.

The candidate supplies navigation through :mod:`trial_evidence_manifest`; it
does not supply SQL, predicates, expected values, catalog facts, or an
acceptance verdict.  This module resolves that navigation while the exact
production broker transaction is cleanly settled but still open.  Returned
facts contain identifiers, bounded type metadata, low-cardinality value
shapes, and SHA-256 digests -- never candidate content values.

This module is production qualification authority and must remain excluded
from model reference snapshots.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time as datetime_time
from decimal import Decimal
import base64
import hashlib
import json
import math
import os
import re
from threading import Lock, Thread, current_thread
from typing import Any
from uuid import UUID

from webarchiver.db.roles import validate_database_role_name
from webarchiver.site_ai.db_broker import (
    BackendEndProof,
    BrokerSettlementProof,
    PlatformResult,
    TransactionState,
)
from webarchiver.site_ai.db_broker_transaction import (
    BrokeredTransaction,
    BrokerPhase,
)
from webarchiver.site_ai.trial_evidence_manifest import (
    FieldLocator,
    TrialEvidenceManifest,
)

_PROOF_ISSUER = object()
_PROOF_LOCK = Lock()
_LIVE_PROOFS: dict["ProductionTrialReadbackProof", "_ProofState"] = {}

_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_TRANSACTION_ID_RE = re.compile(r"[0-9]{1,32}\Z")
_MAX_TYPE_NAME_BYTES = 512
_MAX_VALUE_DEPTH = 16
_MAX_VALUE_ITEMS = 16_384
_MAX_VALUE_BYTES = 16 * 1024 * 1024
_MAX_LOCATOR_COLUMNS = 4_096


class ProductionTrialReadbackUnavailable(RuntimeError):
    """The same-transaction trial snapshot could not be proved safely."""


@dataclass(frozen=True, slots=True)
class ReadbackColumnFact:
    name: str
    type_oid: int
    type_modifier: int
    type_name: str
    type_namespace: str
    type_category: str
    not_null: bool


@dataclass(frozen=True, slots=True)
class ReadbackTableFact:
    name: str
    oid: int
    relkind: str
    persistence: str
    owner_role: str
    primary_index_oid: int
    primary_key: tuple[str, ...]
    columns: tuple[ReadbackColumnFact, ...]

    def column(self, name: str) -> ReadbackColumnFact:
        for column in self.columns:
            if column.name == name:
                return column
        raise KeyError(name)


@dataclass(frozen=True, slots=True)
class ReadbackValueFact:
    column: str
    value_kind: str
    value_sha256: str
    canonical_bytes: int
    is_null: bool
    is_empty: bool
    observed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ReadbackRowFact:
    entry: int
    alias: str
    table: str
    table_oid: int
    key_sha256: str
    xmin_sha256: str
    values: tuple[ReadbackValueFact, ...]

    def value(self, column: str) -> ReadbackValueFact:
        for value in self.values:
            if value.column == column:
                return value
        raise KeyError(column)


@dataclass(frozen=True, slots=True)
class ReadbackLinkFact:
    left_row: str
    left_column: str
    right_row: str
    right_column: str
    value_sha256: str


@dataclass(frozen=True, slots=True)
class ReadbackObservedTimeFact:
    item_index: int
    row: str
    column: str
    value: datetime
    value_sha256: str


@dataclass(frozen=True, slots=True)
class ReadbackItemFact:
    index: int
    entry: int
    rows: tuple[ReadbackRowFact, ...]
    links: tuple[ReadbackLinkFact, ...]
    observed_times: tuple[ReadbackObservedTimeFact, ...]

    def row(self, alias: str) -> ReadbackRowFact:
        for row in self.rows:
            if row.alias == alias:
                return row
        raise KeyError(alias)

    def observed(self, locator: FieldLocator) -> ReadbackObservedTimeFact:
        for fact in self.observed_times:
            if fact.row == locator.row and fact.column == locator.column:
                return fact
        raise KeyError((locator.row, locator.column))


@dataclass(frozen=True, slots=True, eq=False)
class ProductionTrialReadbackProof:
    """Value-free immutable facts from one exact settled root transaction."""

    transaction: BrokeredTransaction = field(repr=False)
    settlement: BrokerSettlementProof = field(repr=False)
    manifest: TrialEvidenceManifest = field(repr=False)
    expected_owner_role: str
    backend_pid: int
    transaction_id_sha256: str
    database_transaction_started: datetime
    database_clock_started: datetime
    database_clock_finished: datetime
    manifest_sha256: str
    tables: tuple[ReadbackTableFact, ...]
    items: tuple[ReadbackItemFact, ...]
    row_count: int
    link_count: int
    snapshot_sha256: str
    owner_pid: int
    owner_thread: Thread = field(repr=False)
    _issuer: object = field(repr=False)

    def __post_init__(self) -> None:
        if (
            self._issuer is not _PROOF_ISSUER
            or type(self.transaction) is not BrokeredTransaction
            or type(self.settlement) is not BrokerSettlementProof
            or type(self.manifest) is not TrialEvidenceManifest
            or self.transaction.settlement_proof is not self.settlement
            or self.transaction.phase is not BrokerPhase.SETTLED
            or not self.settlement.committable
            or self.owner_pid != os.getpid()
            or self.owner_thread is not current_thread()
            or self.backend_pid != self.settlement.db_backend_pid
            or self.transaction.backend_pid != self.backend_pid
            or _manifest_sha256(self.manifest) != self.manifest_sha256
            or not _aware_datetime(self.database_transaction_started)
            or not _aware_datetime(self.database_clock_started)
            or not _aware_datetime(self.database_clock_finished)
            or not (
                self.database_transaction_started
                <= self.database_clock_started
                <= self.database_clock_finished
            )
            or type(self.row_count) is not int
            or self.row_count != sum(len(item.rows) for item in self.items)
            or type(self.link_count) is not int
            or self.link_count != sum(len(item.links) for item in self.items)
            or any(
                type(value) is not str or _SHA256_RE.fullmatch(value) is None
                for value in (
                    self.transaction_id_sha256,
                    self.manifest_sha256,
                    self.snapshot_sha256,
                )
            )
            or not _proof_facts_valid(self)
        ):
            raise ValueError("production trial readback proof is unavailable")

    def __reduce__(self) -> object:
        raise ProductionTrialReadbackUnavailable(
            "production trial readback proof is unavailable"
        )


@dataclass(frozen=True, slots=True)
class _ProofState:
    proof: ProductionTrialReadbackProof
    transaction: BrokeredTransaction
    settlement: BrokerSettlementProof
    manifest: TrialEvidenceManifest
    manifest_sha256: str
    snapshot_sha256: str
    owner_pid: int
    owner_thread: Thread


@dataclass(slots=True)
class _ValueBudget:
    used_bytes: int = 0
    used_items: int = 0

    def digest(self, value: object) -> tuple[str, str, int, bool, bool]:
        canonical = _canonical_value(value, budget=self, depth=0)
        try:
            encoded = json.dumps(
                canonical,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        except (TypeError, ValueError, UnicodeEncodeError) as exc:
            raise ProductionTrialReadbackUnavailable(
                "trial row value is not canonical"
            ) from exc
        self.used_bytes += len(encoded)
        if self.used_bytes > _MAX_VALUE_BYTES:
            raise ProductionTrialReadbackUnavailable(
                "trial row values exceed the readback bound"
            )
        return (
            str(canonical[0]),
            hashlib.sha256(encoded).hexdigest(),
            len(encoded),
            value is None,
            _value_is_empty(value),
        )


def prove_production_trial_readback(
    transaction: BrokeredTransaction,
    manifest: TrialEvidenceManifest,
    *,
    expected_owner_role: str,
) -> ProductionTrialReadbackProof:
    """Read and seal every locator through one clean SETTLED transaction.

    The proof is a one-use authority.  Call
    :func:`consume_production_trial_readback_proof` after the surrounding
    lifecycle has rolled this exact transaction back.
    """

    if type(transaction) is not BrokeredTransaction:
        raise TypeError("production trial readback requires BrokeredTransaction")
    if type(manifest) is not TrialEvidenceManifest:
        raise TypeError("production trial readback requires a parsed manifest")
    owner_role = validate_database_role_name(expected_owner_role)
    if transaction.phase is not BrokerPhase.SETTLED:
        raise ProductionTrialReadbackUnavailable("trial transaction is not settled")
    try:
        settlement = transaction.assert_settled()
    except Exception:
        raise ProductionTrialReadbackUnavailable(
            "trial transaction settlement is unavailable"
        ) from None
    if (
        type(settlement) is not BrokerSettlementProof
        or transaction.settlement_proof is not settlement
        or not settlement.committable
        or transaction.backend_pid != settlement.db_backend_pid
    ):
        raise ProductionTrialReadbackUnavailable("trial transaction is not committable")

    manifest_sha256 = _manifest_sha256(manifest)
    backend_identity = transaction.backend_identity
    backend_started = (
        None if backend_identity is None else backend_identity.backend_start
    )
    if (
        backend_identity is None
        or backend_identity.backend_pid != settlement.db_backend_pid
        or not _aware_datetime(backend_started)
    ):
        raise ProductionTrialReadbackUnavailable(
            "trial database backend start identity is unavailable"
        )
    assert isinstance(backend_started, datetime)
    start_pid, transaction_id, started = _transaction_identity(transaction)
    if start_pid != settlement.db_backend_pid or started < backend_started:
        raise ProductionTrialReadbackUnavailable(
            "trial database backend identity changed"
        )

    columns_by_table = _locator_columns_by_table(manifest)
    if sum(len(columns) for columns in columns_by_table.values()) > (
        _MAX_LOCATOR_COLUMNS
    ):
        raise ProductionTrialReadbackUnavailable(
            "trial locator column count exceeds the readback bound"
        )
    tables = tuple(
        _read_table(
            transaction,
            table_name,
            tuple(sorted(columns)),
            expected_owner_role=owner_role,
        )
        for table_name, columns in sorted(columns_by_table.items())
    )
    table_by_name = {table.name: table for table in tables}

    value_budget = _ValueBudget()
    item_facts: list[ReadbackItemFact] = []
    for item_index, item in enumerate(manifest.items):
        row_facts: list[ReadbackRowFact] = []
        row_by_alias: dict[str, ReadbackRowFact] = {}
        item_columns = _locator_columns_by_alias(item)
        for alias, locator in item.rows:
            table = table_by_name.get(locator.table)
            if table is None:
                raise ProductionTrialReadbackUnavailable(
                    "trial row table is unavailable"
                )
            supplied_key = dict(locator.key)
            if set(supplied_key) != set(table.primary_key):
                raise ProductionTrialReadbackUnavailable(
                    "trial row locator is not a complete primary key"
                )
            row = _read_row(
                transaction,
                entry=item.entry,
                alias=alias,
                table=table,
                key=tuple(
                    (column, supplied_key[column]) for column in table.primary_key
                ),
                columns=tuple(sorted(item_columns[alias])),
                observed_columns=frozenset(
                    field.column
                    for field in _observed_fields(item)
                    if field.row == alias
                ),
                transaction_id=transaction_id,
                value_budget=value_budget,
            )
            if alias in row_by_alias:
                raise ProductionTrialReadbackUnavailable(
                    "trial row alias is duplicated"
                )
            row_by_alias[alias] = row
            row_facts.append(row)

        link_facts: list[ReadbackLinkFact] = []
        for link in item.links:
            left = _located_value(row_by_alias, link.left)
            right = _located_value(row_by_alias, link.right)
            if (
                left.is_null
                or right.is_null
                or left.value_sha256 != right.value_sha256
                or left.value_kind != right.value_kind
            ):
                raise ProductionTrialReadbackUnavailable(
                    "trial row link is not satisfied"
                )
            link_facts.append(
                ReadbackLinkFact(
                    left_row=link.left.row,
                    left_column=link.left.column,
                    right_row=link.right.row,
                    right_column=link.right.column,
                    value_sha256=left.value_sha256,
                )
            )
        observed_time_facts: list[ReadbackObservedTimeFact] = []
        for locator in _observed_fields(item):
            value = _located_value(row_by_alias, locator)
            if value.observed_at is None:
                raise ProductionTrialReadbackUnavailable(
                    "trial observed time is unavailable"
                )
            observed_time_facts.append(
                ReadbackObservedTimeFact(
                    item_index=item_index,
                    row=locator.row,
                    column=locator.column,
                    value=value.observed_at,
                    value_sha256=value.value_sha256,
                )
            )
        item_facts.append(
            ReadbackItemFact(
                index=item_index,
                entry=item.entry,
                rows=tuple(row_facts),
                links=tuple(link_facts),
                observed_times=tuple(observed_time_facts),
            )
        )

    finish_pid, finish_transaction_id, finished = _transaction_identity(transaction)
    if (
        finish_pid != start_pid
        or finish_transaction_id != transaction_id
        or finished < started
        or transaction.phase is not BrokerPhase.SETTLED
        or transaction.settlement_proof is not settlement
    ):
        raise ProductionTrialReadbackUnavailable(
            "trial database transaction identity changed during readback"
        )

    for item in item_facts:
        for observed in item.observed_times:
            if not backend_started <= observed.value <= finished:
                raise ProductionTrialReadbackUnavailable(
                    "trial observed time is outside the transaction window"
                )

    items = tuple(item_facts)
    transaction_id_sha256 = _text_sha256(transaction_id)
    snapshot_sha256 = _snapshot_sha256(
        owner_role=owner_role,
        backend_pid=start_pid,
        transaction_id_sha256=transaction_id_sha256,
        backend_started=backend_started,
        started=started,
        finished=finished,
        manifest_sha256=manifest_sha256,
        tables=tables,
        items=items,
    )
    proof = ProductionTrialReadbackProof(
        transaction=transaction,
        settlement=settlement,
        manifest=manifest,
        expected_owner_role=owner_role,
        backend_pid=start_pid,
        transaction_id_sha256=transaction_id_sha256,
        database_transaction_started=backend_started,
        database_clock_started=started,
        database_clock_finished=finished,
        manifest_sha256=manifest_sha256,
        tables=tables,
        items=items,
        row_count=sum(len(item.rows) for item in items),
        link_count=sum(len(item.links) for item in items),
        snapshot_sha256=snapshot_sha256,
        owner_pid=os.getpid(),
        owner_thread=current_thread(),
        _issuer=_PROOF_ISSUER,
    )
    state = _ProofState(
        proof=proof,
        transaction=transaction,
        settlement=settlement,
        manifest=manifest,
        manifest_sha256=proof.manifest_sha256,
        snapshot_sha256=proof.snapshot_sha256,
        owner_pid=os.getpid(),
        owner_thread=current_thread(),
    )
    with _PROOF_LOCK:
        _LIVE_PROOFS[proof] = state
    return proof


def consume_production_trial_readback_proof(
    proof: ProductionTrialReadbackProof,
    *,
    transaction: BrokeredTransaction,
    settlement: BrokerSettlementProof,
    manifest: TrialEvidenceManifest,
) -> None:
    """Consume one exact proof after a proved rollback; replay fails closed."""

    if type(proof) is not ProductionTrialReadbackProof:
        raise ProductionTrialReadbackUnavailable(
            "production trial readback proof is unavailable"
        )
    with _PROOF_LOCK:
        state = _LIVE_PROOFS.get(proof)
        backend_end_proof = transaction.backend_end_proof
        if (
            state is None
            or state.proof is not proof
            or state.transaction is not transaction
            or state.settlement is not settlement
            or state.manifest is not manifest
            or proof.transaction is not transaction
            or proof.settlement is not settlement
            or proof.manifest is not manifest
            or state.manifest_sha256 != proof.manifest_sha256
            or state.snapshot_sha256 != proof.snapshot_sha256
            or state.owner_pid != os.getpid()
            or state.owner_thread is not current_thread()
            or proof.owner_pid != state.owner_pid
            or proof.owner_thread is not state.owner_thread
            or transaction.state is not TransactionState.ROLLED_BACK
            or transaction.phase is not BrokerPhase.TERMINAL
            or type(backend_end_proof) is not BackendEndProof
            or not backend_end_proof.backend_absent
            or backend_end_proof.backend_pid != proof.backend_pid
            or backend_end_proof.backend_start != proof.database_transaction_started
            or not _proof_facts_valid(proof)
        ):
            raise ProductionTrialReadbackUnavailable(
                "production trial readback proof is unavailable"
            )
        removed = _LIVE_PROOFS.pop(proof, None)
        if removed is not state:
            raise ProductionTrialReadbackUnavailable(
                "production trial readback proof is unavailable"
            )


def revoke_production_trial_readback_proof(value: object) -> None:
    """Erase an unconsumed proof on every terminal failure path."""

    if type(value) is not ProductionTrialReadbackProof:
        return
    with _PROOF_LOCK:
        _LIVE_PROOFS.pop(value, None)


def readback_value_sha256(value: object) -> str:
    """Return the same type-sensitive digest used for locator row values."""

    _kind, digest, _size, _is_null, _is_empty = _ValueBudget().digest(value)
    return digest


def _transaction_identity(
    transaction: BrokeredTransaction,
) -> tuple[int, str, datetime]:
    result = _control_execute_exactly_one(
        transaction,
        "SELECT pg_backend_pid() AS backend_pid, "
        "pg_current_xact_id()::text AS transaction_id, "
        "clock_timestamp() AS database_clock",
        None,
        columns=("backend_pid", "transaction_id", "database_clock"),
    )
    backend_pid, transaction_id, database_clock = result
    if (
        type(backend_pid) is not int
        or backend_pid <= 0
        or type(transaction_id) is not str
        or _TRANSACTION_ID_RE.fullmatch(transaction_id) is None
        or type(database_clock) is not datetime
        or database_clock.tzinfo is None
        or database_clock.utcoffset() is None
    ):
        raise ProductionTrialReadbackUnavailable(
            "trial database transaction identity is invalid"
        )
    return backend_pid, transaction_id, database_clock


def _read_table(
    transaction: BrokeredTransaction,
    table_name: str,
    columns: tuple[str, ...],
    *,
    expected_owner_role: str,
) -> ReadbackTableFact:
    table_row = _control_execute_exactly_one(
        transaction,
        "SELECT c.oid::bigint AS table_oid, c.relkind::text AS relkind, "
        "c.relpersistence::text AS persistence, r.rolname::text AS owner_role, "
        "c.relispartition AS is_partition "
        "FROM pg_catalog.pg_class AS c "
        "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
        "JOIN pg_catalog.pg_roles AS r ON r.oid = c.relowner "
        "WHERE n.nspname = %s AND c.relname = %s",
        ("public", table_name),
        columns=(
            "table_oid",
            "relkind",
            "persistence",
            "owner_role",
            "is_partition",
        ),
    )
    table_oid, relkind, persistence, owner_role, is_partition = table_row
    if (
        type(table_oid) is not int
        or table_oid <= 0
        or relkind != "r"
        or persistence != "p"
        or owner_role != expected_owner_role
        or type(is_partition) is not bool
        or is_partition
    ):
        raise ProductionTrialReadbackUnavailable(
            "trial locator does not name an owned ordinary table"
        )

    primary_row = _control_execute_exactly_one(
        transaction,
        "SELECT i.indexrelid::bigint AS index_oid, i.indisvalid AS is_valid, "
        "i.indisready AS is_ready, i.indnkeyatts::integer AS key_count, "
        "ARRAY(SELECT a.attname::text "
        "FROM unnest(i.indkey::smallint[]) WITH ORDINALITY AS k(attnum, position) "
        "JOIN pg_catalog.pg_attribute AS a "
        "ON a.attrelid = i.indrelid AND a.attnum = k.attnum "
        "WHERE k.position <= i.indnkeyatts ORDER BY k.position) AS key_columns, "
        "(i.indexprs IS NOT NULL) AS has_expressions, "
        "(i.indpred IS NOT NULL) AS has_predicate "
        "FROM pg_catalog.pg_index AS i "
        "WHERE i.indrelid = %s AND i.indisprimary",
        (table_oid,),
        columns=(
            "index_oid",
            "is_valid",
            "is_ready",
            "key_count",
            "key_columns",
            "has_expressions",
            "has_predicate",
        ),
    )
    (
        index_oid,
        is_valid,
        is_ready,
        key_count,
        raw_primary_key,
        has_expressions,
        has_predicate,
    ) = primary_row
    if type(raw_primary_key) not in {list, tuple}:
        raise ProductionTrialReadbackUnavailable("trial table primary key is invalid")
    primary_key = tuple(raw_primary_key)
    if (
        type(index_oid) is not int
        or index_oid <= 0
        or is_valid is not True
        or is_ready is not True
        or type(key_count) is not int
        or not 1 <= key_count <= 4
        or len(primary_key) != key_count
        or len(set(primary_key)) != key_count
        or any(type(column) is not str or not column for column in primary_key)
        or has_expressions is not False
        or has_predicate is not False
    ):
        raise ProductionTrialReadbackUnavailable("trial table primary key is invalid")

    column_facts = tuple(
        _read_column(transaction, table_oid=table_oid, column=column)
        for column in columns
    )
    return ReadbackTableFact(
        name=table_name,
        oid=table_oid,
        relkind=relkind,
        persistence=persistence,
        owner_role=owner_role,
        primary_index_oid=index_oid,
        primary_key=primary_key,
        columns=column_facts,
    )


def _read_column(
    transaction: BrokeredTransaction,
    *,
    table_oid: int,
    column: str,
) -> ReadbackColumnFact:
    row = _control_execute_exactly_one(
        transaction,
        "SELECT a.atttypid::bigint AS type_oid, a.atttypmod::integer AS type_modifier, "
        "pg_catalog.format_type(a.atttypid, a.atttypmod) AS type_name, "
        "tn.nspname::text AS type_namespace, t.typcategory::text AS type_category, "
        "a.attnotnull AS not_null "
        "FROM pg_catalog.pg_attribute AS a "
        "JOIN pg_catalog.pg_type AS t ON t.oid = a.atttypid "
        "JOIN pg_catalog.pg_namespace AS tn ON tn.oid = t.typnamespace "
        "WHERE a.attrelid = %s AND a.attname = %s "
        "AND a.attnum > 0 AND NOT a.attisdropped",
        (table_oid, column),
        columns=(
            "type_oid",
            "type_modifier",
            "type_name",
            "type_namespace",
            "type_category",
            "not_null",
        ),
    )
    type_oid, type_modifier, type_name, type_namespace, type_category, not_null = row
    if (
        type(type_oid) is not int
        or type_oid <= 0
        or type(type_modifier) is not int
        or not _bounded_text(type_name, _MAX_TYPE_NAME_BYTES)
        or not _bounded_text(type_namespace, 63)
        or type(type_category) is not str
        or len(type_category) != 1
        or type(not_null) is not bool
    ):
        raise ProductionTrialReadbackUnavailable(
            "trial locator column metadata is invalid"
        )
    return ReadbackColumnFact(
        name=column,
        type_oid=type_oid,
        type_modifier=type_modifier,
        type_name=type_name,
        type_namespace=type_namespace,
        type_category=type_category,
        not_null=not_null,
    )


def _read_row(
    transaction: BrokeredTransaction,
    *,
    entry: int,
    alias: str,
    table: ReadbackTableFact,
    key: tuple[tuple[str, int | str], ...],
    columns: tuple[str, ...],
    observed_columns: frozenset[str],
    transaction_id: str,
    value_budget: _ValueBudget,
) -> ReadbackRowFact:
    if set(columns) - {column.name for column in table.columns}:
        raise ProductionTrialReadbackUnavailable(
            "trial row references an unavailable column"
        )
    aliases = tuple(f"__wa_value_{index}" for index in range(len(columns)))
    projection = ", ".join(
        f"{_quote_identifier(column)} AS {_quote_identifier(output_alias)}"
        for column, output_alias in zip(columns, aliases, strict=True)
    )
    statement = (
        "SELECT tableoid::oid::bigint AS __wa_tableoid, "
        "xmin::text AS __wa_xmin"
        + (", " + projection if projection else "")
        + f" FROM ONLY public.{_quote_identifier(table.name)} WHERE "
        + " AND ".join(f"{_quote_identifier(column)} = %s" for column, _value in key)
    )
    row = _control_execute_exactly_one(
        transaction,
        statement,
        tuple(value for _column, value in key),
        columns=("__wa_tableoid", "__wa_xmin", *aliases),
    )
    table_oid, xmin, *raw_values = row
    # ``pg_current_xact_id`` is an epoch-aware xid8 while a heap tuple's
    # ``xmin`` is the low 32-bit xid.  Comparing their text directly becomes
    # wrong after the first PostgreSQL transaction-id epoch wraps.
    expected_xmin = str(int(transaction_id) & 0xFFFF_FFFF)
    if table_oid != table.oid or xmin != expected_xmin:
        raise ProductionTrialReadbackUnavailable(
            "trial row was not authored in the settled transaction"
        )
    facts: list[ReadbackValueFact] = []
    raw_by_column: dict[str, object] = {}
    for column, value in zip(columns, raw_values, strict=True):
        kind, digest, size, is_null, is_empty = value_budget.digest(value)
        observed_at: datetime | None = None
        if column in observed_columns:
            if not _aware_datetime(value):
                raise ProductionTrialReadbackUnavailable(
                    "trial observed value is not an aware database timestamp"
                )
            assert isinstance(value, datetime)
            observed_at = value
        raw_by_column[column] = value
        facts.append(
            ReadbackValueFact(
                column=column,
                value_kind=kind,
                value_sha256=digest,
                canonical_bytes=size,
                is_null=is_null,
                is_empty=is_empty,
                observed_at=observed_at,
            )
        )
    for column, supplied in key:
        if column not in raw_by_column:
            raise ProductionTrialReadbackUnavailable(
                "trial primary key was not read back"
            )
        if readback_value_sha256(raw_by_column[column]) != readback_value_sha256(
            supplied
        ):
            raise ProductionTrialReadbackUnavailable(
                "trial primary key readback differs from its locator"
            )
    key_sha256 = _json_sha256(
        [
            [column, readback_value_sha256(raw_by_column[column])]
            for column, _supplied in key
        ]
    )
    return ReadbackRowFact(
        entry=entry,
        alias=alias,
        table=table.name,
        table_oid=table.oid,
        key_sha256=key_sha256,
        xmin_sha256=_text_sha256(xmin),
        values=tuple(facts),
    )


def _control_execute_exactly_one(
    transaction: BrokeredTransaction,
    statement: str,
    parameters: object,
    *,
    columns: tuple[str, ...],
) -> tuple[object, ...]:
    try:
        result = transaction.control_execute(
            statement,
            parameters,
            max_rows=2,
        )
    except Exception:
        raise ProductionTrialReadbackUnavailable(
            "trial readback query failed"
        ) from None
    if (
        type(result) is not PlatformResult
        or result.columns != columns
        or type(result.rows) is not tuple
        or len(result.rows) != 1
        or type(result.rows[0]) is not tuple
        or len(result.rows[0]) != len(columns)
    ):
        raise ProductionTrialReadbackUnavailable(
            "trial readback query did not return exactly one row"
        )
    return result.rows[0]


def _locator_columns_by_table(
    manifest: TrialEvidenceManifest,
) -> dict[str, set[str]]:
    by_table: dict[str, set[str]] = {}
    for item in manifest.items:
        by_alias = _locator_columns_by_alias(item)
        for alias, row in item.rows:
            columns = by_table.setdefault(row.table, set())
            columns.update(column for column, _value in row.key)
            columns.update(by_alias[alias])
    return by_table


def _locator_columns_by_alias(item: Any) -> dict[str, set[str]]:
    by_alias = {
        alias: {column for column, _value in row.key} for alias, row in item.rows
    }
    fields: list[FieldLocator] = [item.source, item.observed, *item.text]
    if item.owner is not None:
        fields.append(item.owner)
    if item.plan is not None:
        fields.append(item.plan)
    for media in item.media:
        fields.extend(
            (
                media.url,
                media.artifact,
                media.capture.identifier,
                media.observed,
            )
        )
    for link in item.links:
        fields.extend((link.left, link.right))
    for locator in fields:
        try:
            by_alias[locator.row].add(locator.column)
        except (AttributeError, KeyError):
            raise ProductionTrialReadbackUnavailable(
                "trial locator manifest is inconsistent"
            ) from None
    return by_alias


def _observed_fields(item: Any) -> tuple[FieldLocator, ...]:
    return (item.observed, *(media.observed for media in item.media))


def _located_value(
    rows: dict[str, ReadbackRowFact],
    locator: FieldLocator,
) -> ReadbackValueFact:
    try:
        return rows[locator.row].value(locator.column)
    except (KeyError, AttributeError):
        raise ProductionTrialReadbackUnavailable(
            "trial link locator is unavailable"
        ) from None


def _quote_identifier(value: str) -> str:
    # The manifest parser has already limited identifiers.  Quoting remains
    # mandatory: valid identifiers may still be PostgreSQL keywords.
    return '"' + value.replace('"', '""') + '"'


def _canonical_value(
    value: object,
    *,
    budget: _ValueBudget,
    depth: int,
) -> list[object]:
    budget.used_items += 1
    if budget.used_items > _MAX_VALUE_ITEMS or depth > _MAX_VALUE_DEPTH:
        raise ProductionTrialReadbackUnavailable(
            "trial row value exceeds the structural bound"
        )
    if value is None:
        return ["null"]
    if type(value) is bool:
        return ["bool", value]
    if type(value) is int:
        return ["int", str(value)]
    if type(value) is float:
        if not math.isfinite(value):
            raise ProductionTrialReadbackUnavailable("trial row value is not finite")
        return ["float", value.hex()]
    if type(value) is str:
        return ["str", value]
    if type(value) is bytes:
        return ["bytes", base64.b64encode(value).decode("ascii")]
    if type(value) is Decimal:
        return ["decimal", str(value)]
    if type(value) is datetime:
        return ["datetime", value.isoformat()]
    if type(value) is date:
        return ["date", value.isoformat()]
    if type(value) is datetime_time:
        return ["time", value.isoformat()]
    if type(value) is UUID:
        return ["uuid", str(value)]
    if type(value) in {list, tuple}:
        return [
            "sequence",
            [_canonical_value(item, budget=budget, depth=depth + 1) for item in value],
        ]
    if type(value) is dict and all(type(key) is str for key in value):
        return [
            "mapping",
            [
                [
                    key,
                    _canonical_value(value[key], budget=budget, depth=depth + 1),
                ]
                for key in sorted(value)
            ],
        ]
    raise ProductionTrialReadbackUnavailable("trial row value type is unsupported")


def _value_is_empty(value: object) -> bool:
    if value is None:
        return True
    if type(value) in {str, bytes, list, tuple, dict}:
        return len(value) == 0  # type: ignore[arg-type]
    return False


def _manifest_sha256(manifest: TrialEvidenceManifest) -> str:
    items: list[dict[str, object]] = []
    for item in manifest.items:
        items.append(
            {
                "entry": item.entry,
                "rows": [
                    {
                        "alias": alias,
                        "table": row.table,
                        "key": [[column, value] for column, value in row.key],
                    }
                    for alias, row in item.rows
                ],
                "source": _field_document(item.source),
                "owner": (None if item.owner is None else _field_document(item.owner)),
                "observed": _field_document(item.observed),
                "text": [_field_document(value) for value in item.text],
                "media": [
                    {
                        "row": media.row,
                        "url": _field_document(media.url),
                        "artifact": _field_document(media.artifact),
                        "capture": {
                            "kind": media.capture.kind,
                            "id": _field_document(media.capture.identifier),
                        },
                        "observed": _field_document(media.observed),
                    }
                    for media in item.media
                ],
                "links": [
                    [
                        _field_document(link.left),
                        _field_document(link.right),
                    ]
                    for link in item.links
                ],
                "plan": None if item.plan is None else _field_document(item.plan),
            }
        )
    return _json_sha256({"version": manifest.version, "items": items})


def _field_document(locator: FieldLocator) -> list[str]:
    return [locator.row, locator.column]


def _snapshot_sha256(
    *,
    owner_role: str,
    backend_pid: int,
    transaction_id_sha256: str,
    backend_started: datetime,
    started: datetime,
    finished: datetime,
    manifest_sha256: str,
    tables: tuple[ReadbackTableFact, ...],
    items: tuple[ReadbackItemFact, ...],
) -> str:
    return _json_sha256(
        {
            "owner_role": owner_role,
            "backend_pid": backend_pid,
            "transaction_id_sha256": transaction_id_sha256,
            "database_transaction_started": backend_started.isoformat(),
            "database_clock_started": started.isoformat(),
            "database_clock_finished": finished.isoformat(),
            "manifest_sha256": manifest_sha256,
            "tables": [
                {
                    "name": table.name,
                    "oid": table.oid,
                    "relkind": table.relkind,
                    "persistence": table.persistence,
                    "owner_role": table.owner_role,
                    "primary_index_oid": table.primary_index_oid,
                    "primary_key": list(table.primary_key),
                    "columns": [
                        {
                            "name": column.name,
                            "type_oid": column.type_oid,
                            "type_modifier": column.type_modifier,
                            "type_name": column.type_name,
                            "type_namespace": column.type_namespace,
                            "type_category": column.type_category,
                            "not_null": column.not_null,
                        }
                        for column in table.columns
                    ],
                }
                for table in tables
            ],
            "items": [
                {
                    "index": item.index,
                    "entry": item.entry,
                    "rows": [
                        {
                            "alias": row.alias,
                            "table": row.table,
                            "table_oid": row.table_oid,
                            "key_sha256": row.key_sha256,
                            "xmin_sha256": row.xmin_sha256,
                            "values": [
                                {
                                    "column": value.column,
                                    "value_kind": value.value_kind,
                                    "value_sha256": value.value_sha256,
                                    "canonical_bytes": value.canonical_bytes,
                                    "is_null": value.is_null,
                                    "is_empty": value.is_empty,
                                    "observed_at": (
                                        None
                                        if value.observed_at is None
                                        else value.observed_at.isoformat()
                                    ),
                                }
                                for value in row.values
                            ],
                        }
                        for row in item.rows
                    ],
                    "links": [
                        {
                            "left": [link.left_row, link.left_column],
                            "right": [link.right_row, link.right_column],
                            "value_sha256": link.value_sha256,
                        }
                        for link in item.links
                    ],
                    "observed_times": [
                        {
                            "item_index": observed.item_index,
                            "row": observed.row,
                            "column": observed.column,
                            "value": observed.value.isoformat(),
                            "value_sha256": observed.value_sha256,
                        }
                        for observed in item.observed_times
                    ],
                }
                for item in items
            ],
        }
    )


def _proof_facts_valid(proof: ProductionTrialReadbackProof) -> bool:
    """Revalidate the entire immutable projection before authority transfer."""

    try:
        if (
            type(proof.tables) is not tuple
            or type(proof.items) is not tuple
            or type(proof.manifest) is not TrialEvidenceManifest
            or proof.manifest_sha256 != _manifest_sha256(proof.manifest)
            or type(proof.expected_owner_role) is not str
            or validate_database_role_name(proof.expected_owner_role)
            != proof.expected_owner_role
        ):
            return False

        expected_columns = _locator_columns_by_table(proof.manifest)
        expected_table_names = tuple(sorted(expected_columns))
        if tuple(table.name for table in proof.tables) != expected_table_names:
            return False
        tables: dict[str, ReadbackTableFact] = {}
        for table in proof.tables:
            if (
                type(table) is not ReadbackTableFact
                or table.name in tables
                or type(table.name) is not str
                or type(table.oid) is not int
                or table.oid <= 0
                or table.relkind != "r"
                or table.persistence != "p"
                or table.owner_role != proof.expected_owner_role
                or type(table.primary_index_oid) is not int
                or table.primary_index_oid <= 0
                or type(table.primary_key) is not tuple
                or not 1 <= len(table.primary_key) <= 4
                or len(set(table.primary_key)) != len(table.primary_key)
                or any(
                    type(value) is not str or not value for value in table.primary_key
                )
                or type(table.columns) is not tuple
                or tuple(column.name for column in table.columns)
                != tuple(sorted(expected_columns[table.name]))
            ):
                return False
            for column in table.columns:
                if (
                    type(column) is not ReadbackColumnFact
                    or type(column.name) is not str
                    or not column.name
                    or type(column.type_oid) is not int
                    or column.type_oid <= 0
                    or type(column.type_modifier) is not int
                    or not _bounded_text(column.type_name, _MAX_TYPE_NAME_BYTES)
                    or not _bounded_text(column.type_namespace, 63)
                    or type(column.type_category) is not str
                    or len(column.type_category) != 1
                    or type(column.not_null) is not bool
                ):
                    return False
            tables[table.name] = table

        if len(proof.items) != len(proof.manifest.items):
            return False
        for item_index, (item, locator_item) in enumerate(
            zip(proof.items, proof.manifest.items, strict=True)
        ):
            if (
                type(item) is not ReadbackItemFact
                or item.index != item_index
                or item.entry != locator_item.entry
                or type(item.rows) is not tuple
                or type(item.links) is not tuple
                or type(item.observed_times) is not tuple
                or tuple(row.alias for row in item.rows)
                != tuple(alias for alias, _row in locator_item.rows)
            ):
                return False
            expected_by_alias = _locator_columns_by_alias(locator_item)
            rows: dict[str, ReadbackRowFact] = {}
            for row, (alias, locator) in zip(item.rows, locator_item.rows, strict=True):
                table = tables.get(locator.table)
                if (
                    type(row) is not ReadbackRowFact
                    or table is None
                    or row.entry != item.entry
                    or row.alias != alias
                    or row.alias in rows
                    or row.table != locator.table
                    or row.table_oid != table.oid
                    or type(row.values) is not tuple
                    or tuple(value.column for value in row.values)
                    != tuple(sorted(expected_by_alias[alias]))
                    or _SHA256_RE.fullmatch(row.key_sha256) is None
                    or _SHA256_RE.fullmatch(row.xmin_sha256) is None
                    or set(column for column, _value in locator.key)
                    != set(table.primary_key)
                ):
                    return False
                observed_columns = {
                    field.column
                    for field in _observed_fields(locator_item)
                    if field.row == alias
                }
                values: dict[str, ReadbackValueFact] = {}
                for value in row.values:
                    if (
                        type(value) is not ReadbackValueFact
                        or value.column in values
                        or type(value.column) is not str
                        or type(value.value_kind) is not str
                        or value.value_kind
                        not in {
                            "null",
                            "bool",
                            "int",
                            "float",
                            "str",
                            "bytes",
                            "decimal",
                            "datetime",
                            "date",
                            "time",
                            "uuid",
                            "sequence",
                            "mapping",
                        }
                        or _SHA256_RE.fullmatch(value.value_sha256) is None
                        or type(value.canonical_bytes) is not int
                        or not 1 <= value.canonical_bytes <= _MAX_VALUE_BYTES
                        or type(value.is_null) is not bool
                        or type(value.is_empty) is not bool
                        or value.is_null != (value.value_kind == "null")
                        or (
                            value.column in observed_columns
                            and not _aware_datetime(value.observed_at)
                        )
                        or (
                            value.column not in observed_columns
                            and value.observed_at is not None
                        )
                    ):
                        return False
                    values[value.column] = value
                expected_key_sha256 = _json_sha256(
                    [
                        [column, values[column].value_sha256]
                        for column in table.primary_key
                    ]
                )
                if row.key_sha256 != expected_key_sha256:
                    return False
                rows[alias] = row

            if len(item.links) != len(locator_item.links):
                return False
            for link, locator_link in zip(item.links, locator_item.links, strict=True):
                if (
                    type(link) is not ReadbackLinkFact
                    or (link.left_row, link.left_column)
                    != (locator_link.left.row, locator_link.left.column)
                    or (link.right_row, link.right_column)
                    != (locator_link.right.row, locator_link.right.column)
                ):
                    return False
                left = rows[link.left_row].value(link.left_column)
                right = rows[link.right_row].value(link.right_column)
                if (
                    left.is_null
                    or right.is_null
                    or left.value_kind != right.value_kind
                    or left.value_sha256 != right.value_sha256
                    or link.value_sha256 != left.value_sha256
                ):
                    return False

            observed_locators = _observed_fields(locator_item)
            if len(item.observed_times) != len(observed_locators):
                return False
            for observed, locator in zip(
                item.observed_times, observed_locators, strict=True
            ):
                value = rows[locator.row].value(locator.column)
                if (
                    type(observed) is not ReadbackObservedTimeFact
                    or observed.item_index != item_index
                    or (observed.row, observed.column) != (locator.row, locator.column)
                    or not _aware_datetime(observed.value)
                    or observed.value != value.observed_at
                    or observed.value_sha256 != value.value_sha256
                    or not proof.database_transaction_started
                    <= observed.value
                    <= proof.database_clock_finished
                ):
                    return False

        if proof.row_count != sum(
            len(item.rows) for item in proof.items
        ) or proof.link_count != sum(len(item.links) for item in proof.items):
            return False
        recomputed = _snapshot_sha256(
            owner_role=proof.expected_owner_role,
            backend_pid=proof.backend_pid,
            transaction_id_sha256=proof.transaction_id_sha256,
            backend_started=proof.database_transaction_started,
            started=proof.database_clock_started,
            finished=proof.database_clock_finished,
            manifest_sha256=proof.manifest_sha256,
            tables=proof.tables,
            items=proof.items,
        )
        return recomputed == proof.snapshot_sha256
    except Exception:
        return False


def _json_sha256(value: object) -> str:
    try:
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise ProductionTrialReadbackUnavailable(
            "trial readback facts are not canonical"
        ) from exc
    return hashlib.sha256(encoded).hexdigest()


def _text_sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _bounded_text(value: object, maximum_bytes: int) -> bool:
    if (
        type(value) is not str
        or not value
        or not all(character.isprintable() for character in value)
    ):
        return False
    try:
        return len(value.encode("utf-8")) <= maximum_bytes
    except UnicodeEncodeError:
        return False


def _aware_datetime(value: object) -> bool:
    return bool(
        type(value) is datetime
        and value.tzinfo is not None
        and value.utcoffset() is not None
    )


def _prepare_fork() -> None:
    _PROOF_LOCK.acquire()


def _finish_fork_parent() -> None:
    _PROOF_LOCK.release()


def _clear_inherited_proofs() -> None:
    global _PROOF_LOCK
    _LIVE_PROOFS.clear()
    _PROOF_LOCK = Lock()


os.register_at_fork(
    before=_prepare_fork,
    after_in_parent=_finish_fork_parent,
    after_in_child=_clear_inherited_proofs,
)


__all__: list[str] = []
