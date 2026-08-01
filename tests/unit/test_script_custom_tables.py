from collections import deque
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import CrawlerScript
from webarchiver.db.session import (
    Base,
    SavepointSettlementError,
    bind_trial_schema,
    reset_trial_schema,
)
from webarchiver.script_runtime.custom_tables import (
    CustomTableLimitError,
    CustomTableLimits,
    CustomTablePersistenceError,
    CustomTableError,
    CustomTableUnitOfWork,
    SQLITE_EVALUATION_ENV_FLAG,
    _authorize_ddl,
    _custom_text,
    _where_clause,
    delete_custom_rows,
    ensure_custom_table,
    preview_custom_table_ddl,
    select_custom_rows,
    update_custom_rows,
    write_custom_rows,
)


class _Result:
    def __init__(self, values=(), *, mappings=()) -> None:
        self.values = list(values)
        self.mapping_values = list(mappings)
        self.closed = False

    def scalars(self):
        return self

    def all(self):
        return list(self.values)

    def mappings(self):
        return iter(self.mapping_values)

    def close(self):
        self.closed = True


class _Savepoint:
    def __init__(self) -> None:
        self.is_active = True
        self.committed = False
        self.rolled_back = False

    def commit(self) -> None:
        assert self.is_active
        self.is_active = False
        self.committed = True

    def rollback(self) -> None:
        assert self.is_active
        self.is_active = False
        self.rolled_back = True


class _PostgresDb:
    def __init__(self, *responses) -> None:
        self.responses = deque(responses)
        self.statements: list[tuple[str, dict[str, object]]] = []
        self.savepoints: list[_Savepoint] = []
        self.info: dict[str, object] = {}
        self.root_rollbacks = 0

    @staticmethod
    def get_bind():
        return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def begin_nested(self):
        savepoint = _Savepoint()
        self.savepoints.append(savepoint)
        return savepoint

    def rollback(self) -> None:
        self.root_rollbacks += 1
        for savepoint in self.savepoints:
            savepoint.is_active = False

    def execute(self, statement, params=None):
        self.statements.append((str(statement), dict(params or {})))
        response = self.responses.popleft()
        if isinstance(response, BaseException):
            raise response
        return response


def _tiny_limits(**overrides) -> CustomTableLimits:
    values = {
        "write_batch_rows": 2,
        "write_batch_bytes": 1024,
        "write_total_rows": 4,
        "write_total_bytes": 2048,
        "read_rows": 2,
        "mutation_rows": 2,
    }
    values.update(overrides)
    return CustomTableLimits(**values)


def _catalog_rows(*, title_type: str = "text") -> list[dict[str, object]]:
    common = {
        "relation_kind": "r",
        "relation_persistence": "p",
        "identity_kind": "",
        "generated_kind": "",
    }
    return [
        {
            **common,
            "column_name": "id",
            "data_type": "bigint",
            "not_null": True,
            "default_expression": "nextval('records_id_seq'::regclass)",
            "primary_key": True,
        },
        {
            **common,
            "column_name": "title",
            "data_type": title_type,
            "not_null": False,
            "default_expression": None,
            "primary_key": False,
        },
    ]


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def test_ensure_custom_table_skipped_on_non_postgres(db) -> None:
    result = ensure_custom_table(db, script_id=1, name="my_table", columns={"title": "text", "score": "int"})
    assert result["status"] == "skipped"
    assert result["reason"] == "postgresql_required"
    assert result["table"] == "my_table"
    assert result["physical_table"] == "wa_custom_1_my_table"
    assert result["columns"] == ["title", "score"]
    assert result["migration_id"].startswith("custom-table:")
    assert result["sql_preview"] == (
        'CREATE TABLE IF NOT EXISTS "wa_custom_1_my_table" '
        '(id BIGSERIAL PRIMARY KEY, "title" TEXT, "score" BIGINT)'
    )


def test_opt_in_sqlite_evaluation_custom_tables_round_trip(
    db,
    monkeypatch,
) -> None:
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    created = ensure_custom_table(
        db,
        script_id=7,
        name="entities",
        columns={
            "stable_id": "text",
            "payload": "json",
            "fresh": "bool",
            "fetched_at": "timestamp",
        },
    )
    assert created["status"] == "applied"
    assert created["mode"] == "sqlite_evaluation"

    fetched_at = datetime(2026, 7, 26, 12, 30, tzinfo=UTC)
    uow = CustomTableUnitOfWork()
    written = write_custom_rows(
        db,
        script_id=7,
        name="entities",
        rows=[
            {
                "stable_id": "item-1",
                "payload": {"title": "first", "tags": ["a", "b"]},
                "fresh": True,
                "fetched_at": fetched_at,
            }
        ],
        uow=uow,
    )
    assert written["status"] == "written"
    assert written["written"] == 1
    assert uow.write_rows == 1
    assert select_custom_rows(
        db,
        script_id=7,
        name="entities",
        where={"stable_id": "item-1"},
        limit=1,
    ) == [
        {
            "id": 1,
            "stable_id": "item-1",
            "payload": {"tags": ["a", "b"], "title": "first"},
            "fresh": True,
            "fetched_at": fetched_at,
        }
    ]

    updated = update_custom_rows(
        db,
        script_id=7,
        name="entities",
        values={"payload": {"title": "updated"}, "fresh": False},
        where={"stable_id": "item-1"},
        uow=uow,
    )
    assert updated["updated"] == 1
    assert select_custom_rows(
        db,
        script_id=7,
        name="entities",
        limit=1,
    )[0]["payload"] == {"title": "updated"}

    deleted = delete_custom_rows(
        db,
        script_id=7,
        name="entities",
        where={"stable_id": "item-1"},
        uow=uow,
    )
    assert deleted["deleted"] == 1
    assert select_custom_rows(
        db,
        script_id=7,
        name="entities",
        limit=1,
    ) == []


def test_opt_in_sqlite_evaluation_rejects_incompatible_existing_schema(
    db,
    monkeypatch,
) -> None:
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    db.execute(
        text(
            'CREATE TABLE "wa_custom_7_entities" '
            '(id INTEGER PRIMARY KEY AUTOINCREMENT, "stable_id" REAL)'
        )
    )

    with pytest.raises(CustomTablePersistenceError, match="incompatible column"):
        ensure_custom_table(
            db,
            script_id=7,
            name="entities",
            columns={"stable_id": "text"},
        )


def test_preview_custom_table_ddl_returns_stable_migration_plan() -> None:
    first = preview_custom_table_ddl(
        script_id=7,
        name="records",
        columns=[("title", "text"), ("score", "int")],
    )
    second = preview_custom_table_ddl(
        script_id=7,
        name="records",
        columns=[("title", "text"), ("score", "int")],
    )

    assert first == second
    assert first["profile"] == "site-ai-script-custom-table-ddl-plan-v1"
    assert first["migration_id"].startswith("custom-table:")
    assert first["hash"].startswith("sha256:")
    assert first["table"] == "records"
    assert first["physical_table"] == "wa_custom_7_records"
    assert first["sql_preview"] == (
        'CREATE TABLE IF NOT EXISTS "wa_custom_7_records" '
        '(id BIGSERIAL PRIMARY KEY, "title" TEXT, "score" BIGINT)'
    )


def test_custom_table_physical_names_are_script_owned_and_collision_free() -> None:
    first = preview_custom_table_ddl(
        script_id=1,
        name="apex_domains",
        columns={"value": "text"},
    )
    second = preview_custom_table_ddl(
        script_id=2,
        name="apex_domains",
        columns={"value": "text"},
    )

    assert first["physical_table"] == "wa_custom_1_apex_domains"
    assert second["physical_table"] == "wa_custom_2_apex_domains"
    assert first["physical_table"] != second["physical_table"]
    assert first["migration_id"] != second["migration_id"]


def test_custom_table_crud_cannot_address_a_core_relation() -> None:
    write_db = _PostgresDb(_Result([1]))
    select_db = _PostgresDb(_Result(mappings=[]))
    update_db = _PostgresDb(_Result([1]), _Result([1]))
    delete_db = _PostgresDb(_Result([1]), _Result([1]))

    write_custom_rows(
        write_db,
        script_id=9,
        name="apex_domains",
        rows=[{"hostname": "example.com"}],
    )
    select_custom_rows(
        select_db,
        script_id=9,
        name="apex_domains",
        limit=1,
    )
    update_custom_rows(
        update_db,
        script_id=9,
        name="apex_domains",
        values={"hostname": "example.org"},
        where={"id": 1},
    )
    delete_custom_rows(
        delete_db,
        script_id=9,
        name="apex_domains",
        where={"id": 1},
    )

    statements = [
        *(sql for sql, _params in write_db.statements),
        *(sql for sql, _params in select_db.statements),
        *(sql for sql, _params in update_db.statements),
        *(sql for sql, _params in delete_db.statements),
    ]
    assert statements
    assert all('"wa_custom_9_apex_domains"' in sql for sql in statements)
    assert all('"apex_domains"' not in sql for sql in statements)


def test_custom_table_physical_name_is_postgres_63_byte_safe() -> None:
    maximum_name = "t" + "x" * 32
    plan = preview_custom_table_ddl(
        script_id=2**63 - 1,
        name=maximum_name,
        columns={"value": "text"},
    )

    assert len(plan["physical_table"].encode("ascii")) == 63
    with pytest.raises(CustomTableError, match="maximum is 33 bytes"):
        preview_custom_table_ddl(
            script_id=2**63 - 1,
            name=maximum_name + "x",
            columns={"value": "text"},
        )


@pytest.mark.parametrize("script_id", [True, -1, 2**63])
def test_custom_table_rejects_invalid_owner_ids(script_id) -> None:
    with pytest.raises(CustomTableError, match="script_id"):
        preview_custom_table_ddl(
            script_id=script_id,
            name="records",
            columns={"value": "text"},
        )


def test_ensure_custom_table_proves_the_visible_postgres_schema() -> None:
    db = _PostgresDb(_Result(), _Result(mappings=_catalog_rows()))
    token = bind_trial_schema("trial_pkg_1_run_1")
    try:
        result = ensure_custom_table(
            db,
            script_id=1,
            name="records",
            columns={"title": "text"},
        )
    finally:
        reset_trial_schema(token)

    assert result["status"] == "applied"
    assert len(db.statements) == 2
    assert db.statements[0][0].startswith("CREATE TABLE IF NOT EXISTS")
    assert "pg_catalog.pg_attribute" in db.statements[1][0]
    assert db.statements[1][1] == {"table_name": "wa_custom_1_records"}
    assert db.savepoints[0].committed is True


def test_ensure_custom_table_rejects_an_incompatible_existing_schema() -> None:
    db = _PostgresDb(
        _Result(),
        _Result(mappings=_catalog_rows(title_type="bigint")),
    )
    token = bind_trial_schema("trial_pkg_1_run_1")
    try:
        with pytest.raises(CustomTablePersistenceError, match="incompatible column"):
            ensure_custom_table(
                db,
                script_id=1,
                name="records",
                columns={"title": "text"},
            )
    finally:
        reset_trial_schema(token)

    assert db.savepoints[0].rolled_back is True


def test_write_custom_rows_skipped_on_non_postgres(db) -> None:
    result = write_custom_rows(db, script_id=1, name="my_table", rows=[{"title": "x"}])
    assert result["status"] == "skipped"
    assert result["reason"] == "postgresql_required"


def test_write_custom_rows_uses_bounded_bulk_and_one_savepoint() -> None:
    db = _PostgresDb(_Result([11, 12]), _Result([13]))

    result = write_custom_rows(
        db,
        script_id=1,
        name="records",
        rows=[{"title": "a"}, {"title": "b"}, {"title": "c"}],
        limits=_tiny_limits(),
    )

    assert result["written"] == 3
    inserts = [sql for sql, _params in db.statements if sql.startswith("INSERT")]
    assert len(inserts) == 2
    assert all('INSERT INTO "wa_custom_1_records"' in sql for sql in inserts)
    assert inserts[0].count("), (") == 1
    assert all('RETURNING "id"' in sql for sql in inserts)
    assert len(db.savepoints) == 1
    assert db.savepoints[0].committed is True
    assert db.savepoints[0].rolled_back is False


def test_write_custom_rows_rolls_back_all_chunks_when_later_chunk_fails() -> None:
    db = _PostgresDb(_Result([11, 12]), RuntimeError("second chunk failed"))

    with pytest.raises(RuntimeError, match="second chunk failed"):
        write_custom_rows(
            db,
            script_id=1,
            name="records",
            rows=[{"title": "a"}, {"title": "b"}, {"title": "c"}],
            limits=_tiny_limits(),
        )

    assert len(db.savepoints) == 1
    assert db.savepoints[0].rolled_back is True
    assert db.savepoints[0].committed is False


def test_write_custom_rows_enforces_one_root_transaction_row_budget() -> None:
    limits = _tiny_limits(write_total_rows=3)
    uow = CustomTableUnitOfWork(limits)
    db = _PostgresDb(_Result([11]), _Result([12, 13]))

    write_custom_rows(
        db,
        script_id=1,
        name="records",
        rows=[{"title": "a"}],
        limits=limits,
        uow=uow,
    )
    write_custom_rows(
        db,
        script_id=1,
        name="records",
        rows=[{"title": "b"}, {"title": "c"}],
        limits=limits,
        uow=uow,
    )
    checkpoint = uow.checkpoint()

    with pytest.raises(CustomTableLimitError, match="root transaction row"):
        write_custom_rows(
            db,
            script_id=1,
            name="records",
            rows=[{"title": "d"}],
            limits=limits,
            uow=uow,
        )

    assert uow.checkpoint() == checkpoint
    assert uow.write_rows == 3
    assert len(db.statements) == 2
    assert db.savepoints[-1].rolled_back is True


def test_write_custom_rows_enforces_one_root_transaction_byte_budget() -> None:
    limits = _tiny_limits(write_batch_bytes=300, write_total_bytes=400)
    uow = CustomTableUnitOfWork(limits)
    db = _PostgresDb(_Result([11]))

    write_custom_rows(
        db,
        script_id=1,
        name="records",
        rows=[{"title": "a" * 100}],
        limits=limits,
        uow=uow,
    )
    checkpoint = uow.checkpoint()

    with pytest.raises(CustomTableLimitError, match="root transaction byte"):
        write_custom_rows(
            db,
            script_id=1,
            name="records",
            rows=[{"title": "b" * 100}],
            limits=limits,
            uow=uow,
        )

    assert uow.checkpoint() == checkpoint
    assert len(db.statements) == 1


def test_write_custom_rows_restores_budget_after_later_returning_mismatch() -> None:
    limits = _tiny_limits()
    uow = CustomTableUnitOfWork(limits)
    db = _PostgresDb(_Result([11, 12]), _Result())

    with pytest.raises(CustomTablePersistenceError, match="distinct id"):
        write_custom_rows(
            db,
            script_id=1,
            name="records",
            rows=[{"title": "a"}, {"title": "b"}, {"title": "c"}],
            limits=limits,
            uow=uow,
        )

    assert uow.checkpoint().write_rows == 0
    assert uow.checkpoint().write_bytes == 0
    assert db.savepoints[0].rolled_back is True


def test_uncertain_write_savepoint_settlement_clears_the_root_budget() -> None:
    limits = _tiny_limits()
    uow = CustomTableUnitOfWork(limits)
    uow.reserve_mutation(1)
    db = _PostgresDb(_Result([11]))

    class FailingRelease(_Savepoint):
        def commit(self) -> None:
            raise RuntimeError("release acknowledgement lost")

    def begin_nested():
        savepoint = FailingRelease()
        db.savepoints.append(savepoint)
        return savepoint

    db.begin_nested = begin_nested

    with pytest.raises(SavepointSettlementError, match="root transaction rolled back"):
        write_custom_rows(
            db,
            script_id=1,
            name="records",
            rows=[{"title": "a"}],
            limits=limits,
            uow=uow,
        )

    assert db.root_rollbacks == 1
    assert uow.write_rows == 0
    assert uow.write_bytes == 0
    assert uow.mutation_rows == 0


def test_write_custom_rows_rejects_unproved_returning_set() -> None:
    db = _PostgresDb(_Result([11]))

    with pytest.raises(CustomTablePersistenceError, match="distinct id"):
        write_custom_rows(
            db,
            script_id=1,
            name="records",
            rows=[{"title": "a"}, {"title": "b"}],
            limits=_tiny_limits(),
        )

    assert db.savepoints[0].rolled_back is True


def test_write_custom_rows_rejects_root_limit_before_sql() -> None:
    db = _PostgresDb()

    with pytest.raises(CustomTableLimitError, match="root row limit"):
        write_custom_rows(
            db,
            script_id=1,
            name="records",
            rows=[{"title": str(index)} for index in range(5)],
            limits=_tiny_limits(),
        )

    assert db.statements == []
    assert db.savepoints == []


def test_write_custom_rows_chunks_before_postgres_bind_parameter_limit() -> None:
    db = _PostgresDb(_Result([11, 12]), _Result([13]))

    result = write_custom_rows(
        db,
        script_id=1,
        name="records",
        rows=[
            {"title": "a", "status": "new"},
            {"title": "b", "status": "new"},
            {"title": "c", "status": "new"},
        ],
        limits=_tiny_limits(
            write_batch_rows=4,
            max_bind_parameters=4,
        ),
    )

    assert result["written"] == 3
    assert len(db.statements) == 2
    assert db.statements[0][0].count("), (") == 1


def test_write_custom_rows_rejects_column_overflow_and_normalized_duplicates() -> None:
    limits = _tiny_limits(max_columns_per_row=2)

    with pytest.raises(CustomTableLimitError, match="column limit"):
        write_custom_rows(
            _PostgresDb(),
            script_id=1,
            name="records",
            rows=[{"a": 1, "b": 2, "c": 3}],
            limits=limits,
        )

    with pytest.raises(CustomTableError, match="duplicate columns"):
        write_custom_rows(
            _PostgresDb(),
            script_id=1,
            name="records",
            rows=[{"title": "a", " title ": "b"}],
            limits=limits,
        )


def test_postgres_statement_types_json_and_expands_mutation_ids() -> None:
    statement = _custom_text(
        'UPDATE "records" SET "payload" = :payload '
        'WHERE "id" IN :ids RETURNING "id"',
        {"payload": {"kind": "article"}, "ids": [4, 7]},
        expanding=frozenset({"ids"}),
    ).params(payload={"kind": "article"}, ids=[4, 7])

    compiled = statement.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"render_postcompile": True},
    )
    sql = str(compiled)

    assert "%(payload)s::JSONB" in sql
    assert "IN (%(ids_1)s, %(ids_2)s)" in sql
    assert compiled.params == {
        "payload": {"kind": "article"},
        "ids_1": 4,
        "ids_2": 7,
    }

def test_select_custom_rows_empty_on_non_postgres(db) -> None:
    assert select_custom_rows(db, script_id=1, name="my_table") == []


def test_select_without_page_limit_fails_closed_above_hard_limit() -> None:
    db = _PostgresDb(
        _Result(mappings=[{"id": 1}, {"id": 2}, {"id": 3}])
    )

    with pytest.raises(CustomTableLimitError, match="hard row limit"):
        select_custom_rows(
            db,
            script_id=1,
            name="records",
            limits=_tiny_limits(),
        )

    sql, params = db.statements[0]
    assert 'FROM "wa_custom_1_records"' in sql
    assert "LIMIT :_limit" in sql
    assert params["_limit"] == 3


def test_select_explicit_page_limit_is_bounded() -> None:
    db = _PostgresDb(_Result(mappings=[{"id": 1}]))

    assert select_custom_rows(
        db,
        script_id=1,
        name="records",
        limit=1,
        limits=_tiny_limits(),
    ) == [{"id": 1}]

    with pytest.raises(CustomTableLimitError, match="exceeds the hard"):
        select_custom_rows(
            _PostgresDb(),
            script_id=1,
            name="records",
            limit=3,
            limits=_tiny_limits(),
        )


def test_select_enforces_total_bytes_incrementally_and_closes_result() -> None:
    result = _Result(
        mappings=[
            {"id": 1, "payload": "x" * 100},
            {"id": 2, "payload": "y" * 100},
        ]
    )
    db = _PostgresDb(result)

    with pytest.raises(CustomTableLimitError, match="hard byte limit"):
        select_custom_rows(
            db,
            script_id=1,
            name="records",
            limit=2,
            limits=_tiny_limits(read_total_bytes=180),
        )

    assert result.closed is True
    statement = db.statements[0][0]
    assert "LIMIT :_limit" in statement


def test_select_rejects_more_columns_than_the_result_contract() -> None:
    result = _Result(mappings=[{"id": 1, "a": 1, "b": 2, "c": 3}])

    with pytest.raises(CustomTableLimitError, match="column limit"):
        select_custom_rows(
            _PostgresDb(result),
            script_id=1,
            name="records",
            limit=1,
            limits=_tiny_limits(max_columns_per_row=2),
        )

    assert result.closed is True


def test_update_and_delete_skipped_on_non_postgres(db) -> None:
    updated = update_custom_rows(
        db, script_id=1, name="my_table", values={"title": "y"}, where={"id": 1}
    )
    deleted = delete_custom_rows(db, script_id=1, name="my_table", where={"id": 1})
    assert updated["status"] == "skipped"
    assert deleted["status"] == "skipped"


def test_update_locks_a_bounded_id_set_then_mutates_exactly_that_set() -> None:
    db = _PostgresDb(_Result([4, 7]), _Result([7, 4]))

    result = update_custom_rows(
        db,
        script_id=1,
        name="records",
        values={"status": "done"},
        where={"status": "new"},
        limits=_tiny_limits(),
    )

    assert result["updated"] == 2
    select_sql, select_params = db.statements[0]
    update_sql, update_params = db.statements[1]
    assert "ORDER BY \"id\" LIMIT :_mutation_limit FOR UPDATE" in select_sql
    assert select_params["_mutation_limit"] == 3
    assert 'WHERE "id" IN' in update_sql
    assert 'UPDATE "wa_custom_1_records"' in update_sql
    assert '"status" = :w_status' not in update_sql
    assert update_params["_target_ids"] == [4, 7]
    assert db.savepoints[0].committed is True


def test_update_returning_mismatch_rolls_back_the_primitive() -> None:
    db = _PostgresDb(_Result([4, 7]), _Result([4]))

    with pytest.raises(CustomTablePersistenceError, match="locked row set"):
        update_custom_rows(
            db,
            script_id=1,
            name="records",
            values={"status": "done"},
            where={"status": "new"},
            limits=_tiny_limits(),
        )

    assert db.savepoints[0].rolled_back is True


def test_update_and_delete_share_one_root_transaction_mutation_budget() -> None:
    limits = _tiny_limits(mutation_rows=3)
    uow = CustomTableUnitOfWork(limits)
    db = _PostgresDb(
        _Result([4, 7]),
        _Result([7, 4]),
        _Result([9]),
        _Result([9]),
        _Result([10]),
    )

    update_custom_rows(
        db,
        script_id=1,
        name="records",
        values={"status": "done"},
        where={"status": "new"},
        limits=limits,
        uow=uow,
    )
    delete_custom_rows(
        db,
        script_id=1,
        name="records",
        where={"status": "old"},
        limits=limits,
        uow=uow,
    )
    checkpoint = uow.checkpoint()

    with pytest.raises(CustomTableLimitError, match="root transaction row"):
        delete_custom_rows(
            db,
            script_id=1,
            name="records",
            where={"status": "stale"},
            limits=limits,
            uow=uow,
        )

    assert uow.checkpoint() == checkpoint
    assert uow.mutation_rows == 3
    assert len(db.statements) == 5
    assert 'FROM "wa_custom_1_records"' in db.statements[2][0]
    assert 'DELETE FROM "wa_custom_1_records"' in db.statements[3][0]
    assert db.statements[-1][0].startswith("SELECT")
    assert db.savepoints[-1].rolled_back is True


def test_update_restores_only_its_reservation_after_returning_mismatch() -> None:
    limits = _tiny_limits()
    uow = CustomTableUnitOfWork(limits)
    uow.reserve_mutation(1)
    checkpoint = uow.checkpoint()
    db = _PostgresDb(_Result([4]), _Result())

    with pytest.raises(CustomTablePersistenceError, match="locked row set"):
        update_custom_rows(
            db,
            script_id=1,
            name="records",
            values={"status": "done"},
            where={"status": "new"},
            limits=limits,
            uow=uow,
        )

    assert uow.checkpoint() == checkpoint


def test_update_rejects_bind_overflow_before_locking_rows() -> None:
    db = _PostgresDb()

    with pytest.raises(CustomTableLimitError, match="bind parameter limit"):
        update_custom_rows(
            db,
            script_id=1,
            name="records",
            values={"status": "done", "title": "fixed"},
            where={"kind": "article"},
            limits=_tiny_limits(max_bind_parameters=3),
        )

    assert db.statements == []
    assert db.savepoints == []


def test_update_uses_remaining_bind_capacity_without_reducing_accuracy() -> None:
    db = _PostgresDb(_Result([4]), _Result([4]))

    result = update_custom_rows(
        db,
        script_id=1,
        name="records",
        values={"status": "done"},
        where={"kind": "article"},
        limits=_tiny_limits(max_bind_parameters=3),
    )

    assert result["updated"] == 1
    assert db.statements[0][1]["_mutation_limit"] == 2


def test_delete_rejects_over_limit_before_mutation() -> None:
    db = _PostgresDb(_Result([1, 2, 3]))

    with pytest.raises(CustomTableLimitError, match="mutation exceeds"):
        delete_custom_rows(
            db,
            script_id=1,
            name="records",
            where={"status": "old"},
            limits=_tiny_limits(),
        )

    assert len(db.statements) == 1
    assert db.statements[0][0].startswith("SELECT")
    assert db.savepoints[0].rolled_back is True


def test_where_clause_builds_parameterized_conjunction() -> None:
    condition, params = _where_clause({"status": "new", "score": (">=", 5)})
    assert condition == ' WHERE "status" = :w_status AND "score" >= :w_score'
    assert params == {"w_status": "new", "w_score": 5}


def test_where_clause_accepts_list_conditions() -> None:
    condition, params = _where_clause({"title": ["like", "%kw%"]})
    assert condition == ' WHERE "title" LIKE :w_title'
    assert params == {"w_title": "%kw%"}


def test_where_clause_uses_sql_null_semantics_without_a_bind() -> None:
    condition, params = _where_clause(
        {"deleted_at": None, "published_at": ("!=", None)}
    )

    assert condition == (
        ' WHERE "deleted_at" IS NULL AND "published_at" IS NOT NULL'
    )
    assert params == {}


def test_where_clause_rejects_normalized_duplicate_columns() -> None:
    with pytest.raises(CustomTableError, match="duplicate columns"):
        _where_clause({"status": "new", " status ": "old"})


def test_where_clause_rejects_unsupported_operator() -> None:
    with pytest.raises(CustomTableError):
        _where_clause({"status": ("in", [1, 2])})


def test_where_clause_rejects_unsafe_column() -> None:
    with pytest.raises(ValueError):
        _where_clause({"a; drop table x": 1})


def test_update_requires_where_condition(db) -> None:
    with pytest.raises(CustomTableError):
        update_custom_rows(db, script_id=1, name="t", values={"a": 1}, where={})


def test_update_rejects_id_assignment(db) -> None:
    with pytest.raises(CustomTableError):
        update_custom_rows(db, script_id=1, name="t", values={"id": 9}, where={"a": 1})


def test_update_requires_values(db) -> None:
    with pytest.raises(CustomTableError):
        update_custom_rows(db, script_id=1, name="t", values={}, where={"a": 1})


def test_delete_requires_where_condition(db) -> None:
    with pytest.raises(CustomTableError):
        delete_custom_rows(db, script_id=1, name="t", where={})


def test_validation_rejects_unsafe_table_name(db) -> None:
    with pytest.raises(ValueError):
        ensure_custom_table(db, script_id=1, name="bad-name; drop table", columns={"a": "text"})


def test_validation_rejects_unknown_column_type(db) -> None:
    with pytest.raises(CustomTableError, match="use one of:.*integer"):
        ensure_custom_table(db, script_id=1, name="t", columns={"a": "blob"})


def test_validation_rejects_reserved_id_column(db) -> None:
    with pytest.raises(CustomTableError):
        ensure_custom_table(db, script_id=1, name="t", columns={"id": "int"})


def test_validation_requires_at_least_one_column(db) -> None:
    with pytest.raises(CustomTableError):
        ensure_custom_table(db, script_id=1, name="t", columns={})


def test_validation_accepts_common_sql_type_aliases(db) -> None:
    result = ensure_custom_table(
        db,
        script_id=1,
        name="t",
        columns={
            "count": "INTEGER",
            "enabled": "BOOLEAN",
            "payload": "JSONB",
        },
    )
    assert result["status"] == "skipped"
    assert result["columns"] == ["count", "enabled", "payload"]
    assert result["sql_preview"] == (
        'CREATE TABLE IF NOT EXISTS "wa_custom_1_t" (id BIGSERIAL PRIMARY KEY, '
        '"count" BIGINT, "enabled" BOOLEAN, "payload" JSONB)'
    )
    assert result["migration_id"] == preview_custom_table_ddl(
        script_id=1,
        name="t",
        columns={"count": "int", "enabled": "bool", "payload": "json"},
    )["migration_id"]


def test_authorize_trial_sandbox_allows_without_production_gate(db) -> None:
    token = bind_trial_schema("trial_pkg_1_run_1")
    try:
        auth = _authorize_ddl(db, 1)
    finally:
        reset_trial_schema(token)
    assert auth["allowed"] is True
    assert auth["mode"] == "trial_sandbox"


def test_authorize_production_blocked_without_env_flag(db, monkeypatch) -> None:
    monkeypatch.delenv("WEBARCHIVER_SITE_AI_APPLY_SCRIPT_DDL", raising=False)
    auth = _authorize_ddl(db, 1)
    assert auth["allowed"] is False
    assert auth["reason"] == "ddl_apply_disabled"


def test_authorize_production_blocked_when_review_gate_not_met(db, monkeypatch) -> None:
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_APPLY_SCRIPT_DDL", "1")
    script = CrawlerScript(script_path="/tmp/custom_table_script.py", status=ScriptStatus.TRIAL, is_active=False)
    db.add(script)
    db.commit()
    auth = _authorize_ddl(db, script.id)
    assert auth["allowed"] is False
    assert auth["reason"] == "ddl_gate_not_met"


# -- WS8: trial search_path is re-pinned from the ContextVar (survives intra-trial commit) --
def test_after_begin_repins_search_path_from_contextvar() -> None:
    from types import SimpleNamespace

    from webarchiver.db import session as session_mod

    executed: list[str] = []

    class _FakeConn:
        def execute(self, statement) -> None:
            executed.append(str(statement))

    fake_session = SimpleNamespace(info={})  # info unset -> must fall back to the ContextVar
    token = bind_trial_schema("trial_pkg_1_run_2")
    try:
        session_mod._apply_trial_schema_after_transaction_begin(fake_session, None, _FakeConn())
    finally:
        reset_trial_schema(token)

    assert any("trial_pkg_1_run_2" in sql and "search_path" in sql for sql in executed)


def test_after_begin_is_noop_without_trial_context() -> None:
    from types import SimpleNamespace

    from webarchiver.db import session as session_mod

    executed: list[str] = []

    class _FakeConn:
        def execute(self, statement) -> None:
            executed.append(str(statement))

    session_mod._apply_trial_schema_after_transaction_begin(SimpleNamespace(info={}), None, _FakeConn())
    assert executed == []
