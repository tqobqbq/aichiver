from __future__ import annotations

from datetime import UTC, datetime, timedelta
import re
from threading import Lock
from types import MethodType

import pytest

from webarchiver.site_ai.db_broker import (
    BackendEndProof,
    BrokerSettlementProof,
    PlatformResult,
    TransactionState,
)
from webarchiver.site_ai.db_broker_transaction import (
    BackendIdentity,
    BrokeredTransaction,
    BrokerPhase,
)
from webarchiver.site_ai.production_trial_readback import (
    ProductionTrialReadbackUnavailable,
    consume_production_trial_readback_proof,
    prove_production_trial_readback,
    readback_value_sha256,
    revoke_production_trial_readback_proof,
)
from webarchiver.site_ai.trial_evidence_manifest import (
    parse_trial_evidence_manifest,
)

_OWNER = "wa_owner_readback"
_PID = 43127
_XID = "982451"
_STARTED = datetime(2026, 8, 14, 12, 0, tzinfo=UTC)
_BACKEND_STARTED = _STARTED - timedelta(seconds=10)
_SECRET_TITLE = "candidate content must not cross the proof"


def _manifest_document() -> dict[str, object]:
    return {
        "v": 1,
        "items": [
            {
                "entry": 0,
                "rows": {
                    "i": {"table": "site_items", "key": {"id": 11}},
                    "m": {"table": "site_media", "key": {"id": 31}},
                },
                "source": ["i", "source_url"],
                "owner": None,
                "observed": ["i", "fetched_at"],
                "text": [["i", "title"]],
                "media": [
                    {
                        "row": "m",
                        "url": ["m", "source_url"],
                        "artifact": ["m", "artifact_id"],
                        "capture": {"kind": "get", "id": ["m", "capture_id"]},
                        "observed": ["m", "fetched_at"],
                    }
                ],
                "links": [[["m", "item_id"], ["i", "id"]]],
                "plan": ["i", "plan_id"],
            }
        ],
    }


class _Catalog:
    def __init__(self) -> None:
        self.owner_role = _OWNER
        self.relkind = "r"
        self.persistence = "p"
        self.end_xid = _XID
        self.xmin = _XID
        self.tableoid_override: int | None = None
        self.primary_keys: dict[str, tuple[str, ...]] = {
            "site_items": ("id",),
            "site_media": ("id",),
        }
        self.rows: dict[str, dict[str, object]] = {
            "site_items": {
                "id": 11,
                "source_url": "https://example.invalid/entry",
                "fetched_at": _STARTED - timedelta(seconds=1),
                "title": _SECRET_TITLE,
                "plan_id": 701,
            },
            "site_media": {
                "id": 31,
                "item_id": 11,
                "source_url": "https://example.invalid/media.jpg",
                "artifact_id": 501,
                "capture_id": 601,
                "fetched_at": _STARTED - timedelta(milliseconds=500),
            },
        }
        self.calls: list[tuple[str, object, int]] = []
        self.identity_calls = 0

    @staticmethod
    def table_oid(table: str) -> int:
        return {"site_items": 81_001, "site_media": 81_002}[table]

    def execute(
        self,
        statement: str,
        parameters: object,
        *,
        max_rows: int,
    ) -> PlatformResult:
        self.calls.append((statement, parameters, max_rows))
        if "pg_current_xact_id" in statement:
            self.identity_calls += 1
            xid = _XID if self.identity_calls == 1 else self.end_xid
            clock = _STARTED + timedelta(milliseconds=self.identity_calls)
            return PlatformResult(
                columns=("backend_pid", "transaction_id", "database_clock"),
                rows=((_PID, xid, clock),),
                rowcount=1,
            )
        if "FROM pg_catalog.pg_class" in statement:
            assert isinstance(parameters, tuple)
            table = parameters[1]
            return PlatformResult(
                columns=(
                    "table_oid",
                    "relkind",
                    "persistence",
                    "owner_role",
                    "is_partition",
                ),
                rows=(
                    (
                        self.table_oid(table),
                        self.relkind,
                        self.persistence,
                        self.owner_role,
                        False,
                    ),
                ),
                rowcount=1,
            )
        if "FROM pg_catalog.pg_index" in statement:
            assert isinstance(parameters, tuple)
            oid = parameters[0]
            table = "site_items" if oid == 81_001 else "site_media"
            key = self.primary_keys[table]
            return PlatformResult(
                columns=(
                    "index_oid",
                    "is_valid",
                    "is_ready",
                    "key_count",
                    "key_columns",
                    "has_expressions",
                    "has_predicate",
                ),
                rows=((oid + 100, True, True, len(key), list(key), False, False),),
                rowcount=1,
            )
        if "FROM pg_catalog.pg_attribute" in statement:
            assert isinstance(parameters, tuple)
            _oid, column = parameters
            if column in {
                "id",
                "plan_id",
                "item_id",
                "artifact_id",
                "capture_id",
            }:
                metadata = (23, -1, "integer", "pg_catalog", "N", True)
            elif column == "fetched_at":
                metadata = (
                    1184,
                    -1,
                    "timestamp with time zone",
                    "pg_catalog",
                    "D",
                    True,
                )
            else:
                metadata = (25, -1, "text", "pg_catalog", "S", True)
            return PlatformResult(
                columns=(
                    "type_oid",
                    "type_modifier",
                    "type_name",
                    "type_namespace",
                    "type_category",
                    "not_null",
                ),
                rows=(metadata,),
                rowcount=1,
            )
        match = re.search(r'FROM ONLY public\."([a-z_]+)"', statement)
        assert match is not None
        table = match.group(1)
        selected = sorted(
            (
                int(index),
                column,
            )
            for column, index in re.findall(
                r'"([a-z_]+)" AS "__wa_value_([0-9]+)"',
                statement,
            )
        )
        aliases = tuple(f"__wa_value_{index}" for index, _column in selected)
        values = tuple(self.rows[table][column] for _index, column in selected)
        table_oid = self.table_oid(table)
        if self.tableoid_override is not None:
            table_oid = self.tableoid_override
        return PlatformResult(
            columns=("__wa_tableoid", "__wa_xmin", *aliases),
            rows=((table_oid, self.xmin, *values),),
            rowcount=1,
        )


def _transaction(
    catalog: _Catalog,
    *,
    committable: bool = True,
) -> tuple[BrokeredTransaction, BrokerSettlementProof]:
    transaction = object.__new__(BrokeredTransaction)
    transaction._state_lock = Lock()
    transaction._phase = BrokerPhase.SETTLED
    transaction._active_parent_requests = 0
    transaction._identity = BackendIdentity("wa_test", _PID, _BACKEND_STARTED)
    settlement = BrokerSettlementProof(
        broker_id="a" * 32,
        db_backend_pid=_PID,
        ingress_sealed=True,
        rpc_thread_stopped=True,
        active_requests=0,
        had_inflight_at_seal=False,
        commit_forbidden=not committable,
    )
    transaction._settlement_proof = settlement
    transaction._backend_end_proof = None
    transaction._state = TransactionState.OPEN

    def control_execute(
        _transaction: BrokeredTransaction,
        statement: str,
        parameters: object = None,
        *,
        max_rows: int = 1,
    ) -> PlatformResult:
        return catalog.execute(statement, parameters, max_rows=max_rows)

    transaction.control_execute = MethodType(control_execute, transaction)
    return transaction, settlement


def _prove(catalog: _Catalog | None = None):
    selected = catalog or _Catalog()
    transaction, settlement = _transaction(selected)
    manifest = parse_trial_evidence_manifest(_manifest_document(), entry_count=1)
    proof = prove_production_trial_readback(
        transaction,
        manifest,
        expected_owner_role=_OWNER,
    )
    return selected, transaction, settlement, manifest, proof


def _prove_rollback(transaction: BrokeredTransaction) -> None:
    transaction._state = TransactionState.ROLLED_BACK
    transaction._phase = BrokerPhase.TERMINAL
    transaction._backend_end_proof = BackendEndProof(
        backend_pid=_PID,
        terminate_requested=False,
        backend_absent=True,
        application_name="wa_test",
        backend_start=_BACKEND_STARTED,
    )


def test_reads_catalog_rows_and_links_into_one_use_value_free_proof() -> None:
    catalog, transaction, settlement, manifest, proof = _prove()

    assert proof.backend_pid == _PID
    assert proof.expected_owner_role == _OWNER
    assert proof.row_count == 2
    assert proof.link_count == 1
    assert proof.items[0].row("i").value("title").value_sha256 == (
        readback_value_sha256(_SECRET_TITLE)
    )
    assert _SECRET_TITLE not in repr(proof)
    assert proof.tables[0].relkind == "r"
    assert proof.tables[0].primary_key == ("id",)
    assert proof.database_transaction_started == _BACKEND_STARTED
    assert proof.manifest is manifest
    assert proof.items[0].row("i").value("fetched_at").observed_at == (
        _STARTED - timedelta(seconds=1)
    )
    assert proof.items[0].observed(manifest.items[0].observed).value == (
        _STARTED - timedelta(seconds=1)
    )
    assert all(max_rows == 2 for _sql, _parameters, max_rows in catalog.calls)
    assert any('public."site_items"' in sql for sql, _params, _max in catalog.calls)

    with pytest.raises(ProductionTrialReadbackUnavailable):
        consume_production_trial_readback_proof(
            proof,
            transaction=transaction,
            settlement=settlement,
            manifest=manifest,
        )

    # A wrong or premature call cannot destroy the owner's proof.
    _prove_rollback(transaction)
    consume_production_trial_readback_proof(
        proof,
        transaction=transaction,
        settlement=settlement,
        manifest=manifest,
    )
    with pytest.raises(ProductionTrialReadbackUnavailable):
        consume_production_trial_readback_proof(
            proof,
            transaction=transaction,
            settlement=settlement,
            manifest=manifest,
        )


def test_parsed_manifest_is_detached_from_mutable_trial_result() -> None:
    document = _manifest_document()
    manifest = parse_trial_evidence_manifest(document, entry_count=1)
    document["items"][0]["rows"]["i"]["table"] = "changed"  # type: ignore[index]
    catalog = _Catalog()
    transaction, settlement = _transaction(catalog)

    proof = prove_production_trial_readback(
        transaction,
        manifest,
        expected_owner_role=_OWNER,
    )

    assert proof.items[0].row("i").table == "site_items"
    _prove_rollback(transaction)
    consume_production_trial_readback_proof(
        proof,
        transaction=transaction,
        settlement=settlement,
        manifest=manifest,
    )


@pytest.mark.parametrize(
    "mutation",
    [
        lambda catalog: setattr(catalog, "owner_role", "another_owner"),
        lambda catalog: setattr(catalog, "relkind", "v"),
        lambda catalog: setattr(catalog, "persistence", "u"),
        lambda catalog: catalog.primary_keys.__setitem__(
            "site_items", ("id", "source_url")
        ),
        lambda catalog: setattr(catalog, "tableoid_override", 99_999),
        lambda catalog: setattr(catalog, "xmin", "982450"),
        lambda catalog: setattr(catalog, "end_xid", "982452"),
        lambda catalog: catalog.rows["site_media"].__setitem__("item_id", 12),
        lambda catalog: catalog.rows["site_items"].__setitem__(
            "fetched_at", _BACKEND_STARTED - timedelta(microseconds=1)
        ),
        lambda catalog: catalog.rows["site_media"].__setitem__(
            "fetched_at", _STARTED + timedelta(seconds=5)
        ),
    ],
)
def test_rejects_catalog_row_transaction_or_link_mismatch(mutation) -> None:
    catalog = _Catalog()
    mutation(catalog)
    transaction, _settlement = _transaction(catalog)
    manifest = parse_trial_evidence_manifest(_manifest_document(), entry_count=1)

    with pytest.raises(ProductionTrialReadbackUnavailable):
        prove_production_trial_readback(
            transaction,
            manifest,
            expected_owner_role=_OWNER,
        )


def test_rejects_noncommittable_or_nonsettled_transaction() -> None:
    catalog = _Catalog()
    transaction, _settlement = _transaction(catalog, committable=False)
    manifest = parse_trial_evidence_manifest(_manifest_document(), entry_count=1)
    with pytest.raises(ProductionTrialReadbackUnavailable, match="committable"):
        prove_production_trial_readback(
            transaction,
            manifest,
            expected_owner_role=_OWNER,
        )

    transaction, _settlement = _transaction(_Catalog())
    transaction._phase = BrokerPhase.RUNNING
    with pytest.raises(ProductionTrialReadbackUnavailable, match="not settled"):
        prove_production_trial_readback(
            transaction,
            manifest,
            expected_owner_role=_OWNER,
        )


def test_fork_registry_clear_and_wrong_identity_fail_closed() -> None:
    import webarchiver.site_ai.production_trial_readback as readback

    _catalog, transaction, settlement, manifest, proof = _prove()
    other_manifest = parse_trial_evidence_manifest(_manifest_document(), entry_count=1)
    with pytest.raises(ProductionTrialReadbackUnavailable):
        consume_production_trial_readback_proof(
            proof,
            transaction=transaction,
            settlement=settlement,
            manifest=other_manifest,
        )
    _prove_rollback(transaction)
    consume_production_trial_readback_proof(
        proof,
        transaction=transaction,
        settlement=settlement,
        manifest=manifest,
    )

    _catalog, transaction, settlement, manifest, proof = _prove()
    readback._clear_inherited_proofs()
    with pytest.raises(ProductionTrialReadbackUnavailable):
        consume_production_trial_readback_proof(
            proof,
            transaction=transaction,
            settlement=settlement,
            manifest=manifest,
        )
    revoke_production_trial_readback_proof(proof)


@pytest.mark.parametrize("target", ["value", "snapshot", "shape"])
def test_nested_or_top_level_fact_tampering_cannot_be_consumed(target: str) -> None:
    _catalog, transaction, settlement, manifest, proof = _prove()
    if target == "value":
        object.__setattr__(
            proof.items[0].rows[0].values[0],
            "value_sha256",
            "0" * 64,
        )
    elif target == "snapshot":
        object.__setattr__(proof, "snapshot_sha256", "0" * 64)
    else:
        object.__setattr__(proof.items[0], "rows", list(proof.items[0].rows))
    _prove_rollback(transaction)

    with pytest.raises(ProductionTrialReadbackUnavailable):
        consume_production_trial_readback_proof(
            proof,
            transaction=transaction,
            settlement=settlement,
            manifest=manifest,
        )
    revoke_production_trial_readback_proof(proof)
