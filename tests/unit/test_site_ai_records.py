from __future__ import annotations

from types import SimpleNamespace

import pytest
import xxhash
from sqlalchemy import create_engine, event
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Query, sessionmaker

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    CrawlerScript,
    SiteAiPackage,
    SiteAiRecordView,
)
from webarchiver.db.session import Base
from webarchiver.site_ai.contracts import (
    RecordSchemaContract,
    RuntimeRecordAsserts,
    SemanticPolicyContract,
    TemplateContract,
    TemplateContractMeta,
)
from webarchiver.site_ai.records import (
    MAX_RECORD_VIEW_BIND_PARAMETERS,
    PRODUCTION_STAGE,
    STAGING_STAGE,
    RecordViewBatchLimitError,
    RecordViewBatchLimits,
    RecordViewPersistenceError,
    _record_key,
    _record_view_upsert_statement,
    clear_staging_records,
    promote_staging_records,
    records_for_url,
    record_views_from_result,
    store_record_views,
)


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


def _listing_contract(record_type: str) -> TemplateContract:
    meta = TemplateContractMeta(
        apex_hostname="example.test",
        record_schema=RecordSchemaContract(
            record_type=record_type,
            required_fields=["source_url", "tag", "page", "works"],
            optional_fields=[],
            key_fields=["tag", "page"],
        ),
        semantic_policy=SemanticPolicyContract(
            useful_data=["tag", "page", "works"],
            noise_even_if_variable=["ads"],
        ),
        # Listing rows have no body field; disable the default body_not_empty assert.
        runtime_asserts=RuntimeRecordAsserts(body_not_empty=False),
    )
    return TemplateContract(meta=meta)


def _package(db) -> SiteAiPackage:
    apex = ApexDomain(apex_hostname="example.test", status="active", route_script_id=0)
    script = CrawlerScript(
        script_path="/tmp/listing.py",
        status=ScriptStatus.TRIAL,
        is_active=False,
    )
    db.add_all([apex, script])
    db.flush()
    package = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=script.id,
        apex_hostname="example.test",
        package_path="/tmp/pkg",
        package_version="staging",
        status="staging",
        staging_run_id="run-r2",
        manifest_json={},
        contract_json={},
    )
    db.add(package)
    db.flush()
    return package


def test_record_key_preserves_contract_key_format() -> None:
    payload = {"tag": "マリア様がみてる", "page": "1", "source_url": "https://x/"}
    key = _record_key(payload, ["tag", "page"])
    assert key.startswith("record-key-v1:")
    assert "マリア様がみてる" in key
    assert _record_key({"source_url": "https://x/a"}, []).startswith(
        "record-key-v1:"
    )


def test_record_key_is_type_preserving_and_delimiter_safe() -> None:
    assert _record_key({"left": "x | y", "right": "z"}, ["left", "right"]) != (
        _record_key({"left": "x", "right": "y | z"}, ["left", "right"])
    )
    assert _record_key({"value": 1}, ["value"]) != _record_key(
        {"value": "1"}, ["value"]
    )
    assert _record_key({"value": 0}, ["value"]) != _record_key(
        {"value": False}, ["value"]
    )


def test_store_record_views_keeps_distinct_types_with_shared_key_fields(db) -> None:
    """Multi-entity packages reusing tag|page must not overwrite across types."""

    package = _package(db)
    novels = {
        "source_url": "https://example.test/tags/novels",
        "tag": "マリア様がみてる",
        "page": 1,
        "works": [{"id": "n1"}],
    }
    manga = {
        "source_url": "https://example.test/tags/manga",
        "tag": "マリア様がみてる",
        "page": 1,
        "works": [{"id": "m1"}],
    }
    illustrations = {
        "source_url": "https://example.test/tags/illustrations",
        "tag": "マリア様がみてる",
        "page": 1,
        "works": [{"id": "i1"}],
    }

    store_record_views(
        db,
        package=package,
        contract=_listing_contract("tag_novels_listing"),
        records=[novels],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
        script_id=package.script_id,
    )
    store_record_views(
        db,
        package=package,
        contract=_listing_contract("tag_manga_listing"),
        records=[manga],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
        script_id=package.script_id,
    )
    store_record_views(
        db,
        package=package,
        contract=_listing_contract("tag_illustrations_listing"),
        records=[illustrations],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
        script_id=package.script_id,
    )
    db.flush()

    rows = (
        db.query(SiteAiRecordView)
        .filter(
            SiteAiRecordView.site_package_id == package.id,
            SiteAiRecordView.is_deleted.is_(False),
        )
        .order_by(SiteAiRecordView.record_type.asc())
        .all()
    )
    types = [row.record_type for row in rows]
    assert types == [
        "tag_illustrations_listing",
        "tag_manga_listing",
        "tag_novels_listing",
    ]
    assert {row.record_key for row in rows} == {
        _record_key(novels, ["tag", "page"])
    }
    by_type = {row.record_type: row.record_json for row in rows}
    assert by_type["tag_novels_listing"]["works"] == [{"id": "n1"}]
    assert by_type["tag_manga_listing"]["works"] == [{"id": "m1"}]
    assert by_type["tag_illustrations_listing"]["works"] == [{"id": "i1"}]


def test_store_record_views_upserts_same_type_and_key(db) -> None:
    package = _package(db)
    first = {
        "source_url": "https://example.test/tags/novels",
        "tag": "マリア様がみてる",
        "page": 1,
        "works": [{"id": "old"}],
    }
    second = {
        "source_url": "https://example.test/tags/novels?page=1",
        "tag": "マリア様がみてる",
        "page": 1,
        "works": [{"id": "new"}],
    }
    store_record_views(
        db,
        package=package,
        contract=_listing_contract("tag_novels_listing"),
        records=[first],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
        script_id=package.script_id,
    )
    store_record_views(
        db,
        package=package,
        contract=_listing_contract("tag_novels_listing"),
        records=[second],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
        script_id=package.script_id,
    )
    db.flush()

    rows = db.query(SiteAiRecordView).filter(SiteAiRecordView.is_deleted.is_(False)).all()
    assert len(rows) == 1
    assert rows[0].record_type == "tag_novels_listing"
    assert rows[0].record_json["works"] == [{"id": "new"}]
    assert rows[0].source_url == "https://example.test/tags/novels?page=1"


def _record(tag: str, *, source_suffix: str | None = None, work_id: str | None = None):
    return {
        "source_url": f"https://example.test/{source_suffix or tag}",
        "tag": tag,
        "page": 1,
        "works": [{"id": work_id or tag}],
    }


def test_record_views_from_result_bounds_raw_rows_before_copying() -> None:
    with pytest.raises(RecordViewBatchLimitError, match="record input row limit"):
        record_views_from_result(
            {"saved_records": [_record("a"), _record("a"), _record("a")]},
            url="https://example.test/a",
            limits=RecordViewBatchLimits(
                max_rows=1,
                max_bytes=1024,
                max_total_rows=2,
                max_total_bytes=4096,
            ),
        )


def test_record_views_from_result_bounds_raw_bytes_before_copying() -> None:
    with pytest.raises(RecordViewBatchLimitError, match="root transaction byte limit"):
        record_views_from_result(
            {
                "saved_records": [
                    _record("a", work_id="x" * 250),
                    _record("a", work_id="y" * 250),
                ]
            },
            url="https://example.test/a",
            limits=RecordViewBatchLimits(
                max_rows=2,
                max_bytes=700,
                max_total_rows=2,
                max_total_bytes=800,
            ),
        )


def test_record_input_estimator_uses_the_callers_byte_limit(monkeypatch) -> None:
    from webarchiver.site_ai import records as records_module

    # Reproduce the former undercount without allocating a multi-megabyte test
    # value: the old implementation saturated at this module default even when
    # the caller configured a larger admissible item.
    monkeypatch.setattr(records_module, "DEFAULT_RECORD_VIEW_TOTAL_MAX_BYTES", 16)

    with pytest.raises(RecordViewBatchLimitError, match="batch byte limit"):
        record_views_from_result(
            {"saved_records": [{"value": "x" * 400}]},
            url="https://example.test/a",
            limits=RecordViewBatchLimits(
                max_rows=1,
                max_bytes=300,
                max_total_rows=1,
                max_total_bytes=300,
            ),
        )


def test_record_input_estimator_rejects_excessive_json_depth() -> None:
    nested: object = "leaf"
    for _index in range(66):
        nested = {"child": nested}

    with pytest.raises(ValueError, match="JSON nesting limit"):
        record_views_from_result(
            {"saved_records": [{"nested": nested}]},
            url="https://example.test/a",
        )


def _record_insert_counter(db):
    statements: list[str] = []

    def before_cursor_execute(_conn, _cursor, statement, _parameters, _context, _many):
        normalized = statement.lstrip().upper()
        if normalized.startswith("INSERT INTO SITE_AI_RECORD_VIEWS"):
            statements.append(statement)

    event.listen(db.get_bind(), "before_cursor_execute", before_cursor_execute)
    return statements, before_cursor_execute


def test_store_record_views_writes_many_rows_with_one_statement_and_no_select(db) -> None:
    package = _package(db)
    statements: list[str] = []

    def capture_statements(_conn, _cursor, statement, _parameters, _context, _many):
        if "site_ai_record_views" in statement.lower():
            statements.append(statement)

    event.listen(db.get_bind(), "before_cursor_execute", capture_statements)
    try:
        rows = store_record_views(
            db,
            package=package,
            contract=_listing_contract("listing"),
            records=[_record(f"tag-{index}") for index in range(12)],
            stage=STAGING_STAGE,
            staging_run_id="run-r2",
        )
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", capture_statements)

    assert len(rows) == 12
    assert len(statements) == 1
    assert statements[0].lstrip().upper().startswith("INSERT INTO SITE_AI_RECORD_VIEWS")


def test_store_record_views_chunks_by_row_limit(db) -> None:
    package = _package(db)
    statements, listener = _record_insert_counter(db)
    try:
        rows = store_record_views(
            db,
            package=package,
            contract=_listing_contract("listing"),
            records=[_record(f"tag-{index}") for index in range(5)],
            stage=STAGING_STAGE,
            staging_run_id="run-r2",
            limits=RecordViewBatchLimits(max_rows=2, max_bytes=1024 * 1024),
        )
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", listener)

    assert len(rows) == 5
    assert len(statements) == 3


def test_store_record_views_chunks_by_bind_parameter_limit(db) -> None:
    package = _package(db)
    statements, listener = _record_insert_counter(db)
    try:
        rows = store_record_views(
            db,
            package=package,
            contract=_listing_contract("listing"),
            records=[_record(f"tag-{index}") for index in range(5)],
            stage=STAGING_STAGE,
            staging_run_id="run-r2",
            limits=RecordViewBatchLimits(
                max_rows=100,
                max_bytes=1024 * 1024,
                max_bind_parameters=25,
            ),
        )
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", listener)

    assert len(rows) == 5
    assert len(statements) == 3


def test_record_view_limits_reject_bind_budget_above_platform_limit() -> None:
    with pytest.raises(ValueError, match="cannot exceed the platform hard limit"):
        RecordViewBatchLimits(
            max_bind_parameters=MAX_RECORD_VIEW_BIND_PARAMETERS + 1
        )


def test_store_record_views_chunks_by_estimated_byte_limit(db, monkeypatch) -> None:
    from webarchiver.site_ai import records as records_module

    package = _package(db)
    monkeypatch.setattr(
        records_module,
        "_estimated_record_input_bytes",
        lambda _values, **_kwargs: 5,
    )
    monkeypatch.setattr(
        records_module,
        "_estimated_record_view_bytes",
        lambda _values, **_kwargs: 10,
    )
    statements, listener = _record_insert_counter(db)
    try:
        rows = store_record_views(
            db,
            package=package,
            contract=_listing_contract("listing"),
            records=[_record(f"tag-{index}") for index in range(3)],
            stage=STAGING_STAGE,
            staging_run_id="run-r2",
            limits=RecordViewBatchLimits(max_rows=100, max_bytes=19),
        )
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", listener)

    assert len(rows) == 3
    assert len(statements) == 3


def _stored_artifact(
    db,
    *,
    artifact_id: int,
    file_id: int,
    offset: int,
    payload: bytes,
) -> Artifact:
    file_row = db.get(ArtifactFile, file_id)
    if file_row is None:
        db.add(ArtifactFile(id=file_id, written_bytes=offset + len(payload)))
    row = Artifact(
        id=artifact_id,
        file_id=file_id,
        offset=offset,
        size_bytes=len(payload),
        content_hash=xxhash.xxh3_128_hexdigest(payload),
    )
    db.add(row)
    db.flush()
    return row


def test_store_record_views_bulk_proves_artifact_ids_locations_and_pairs(db) -> None:
    package = _package(db)
    first = _stored_artifact(
        db,
        artifact_id=71,
        file_id=17,
        offset=0,
        payload=b"first",
    )
    second = _stored_artifact(
        db,
        artifact_id=72,
        file_id=17,
        offset=5,
        payload=b"second",
    )
    statements: list[str] = []

    def capture_statements(_conn, _cursor, statement, _parameters, _context, _many):
        statements.append(statement.lower())

    event.listen(db.get_bind(), "before_cursor_execute", capture_statements)
    try:
        record = _record("artifacts")
        record["artifact_refs"] = {
            "id": {"artifact_id": first.id},
            "path": second.storage_path,
            "paired": {
                "artifact_id": second.id,
                "storage_path": second.storage_path,
            },
        }
        rows = store_record_views(
            db,
            package=package,
            contract=_listing_contract("listing"),
            records=[record],
            stage=STAGING_STAGE,
            staging_run_id="run-r2",
        )
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", capture_statements)

    assert len(rows) == 1
    assert sum("from artifacts" in statement for statement in statements) == 2
    assert sum(
        statement.lstrip().startswith("insert into site_ai_record_views")
        for statement in statements
    ) == 1


def test_store_record_views_rejects_mismatched_artifact_pair_before_write(db) -> None:
    package = _package(db)
    first = _stored_artifact(
        db,
        artifact_id=81,
        file_id=18,
        offset=0,
        payload=b"first",
    )
    second = _stored_artifact(
        db,
        artifact_id=82,
        file_id=18,
        offset=5,
        payload=b"second",
    )
    record = _record("mismatch")
    record["artifact_refs"] = {
        "payload": {
            "artifact_id": first.id,
            "storage_path": second.storage_path,
        }
    }
    statements, listener = _record_insert_counter(db)
    try:
        with pytest.raises(RecordViewPersistenceError, match="mismatched Artifacts"):
            store_record_views(
                db,
                package=package,
                contract=_listing_contract("listing"),
                records=[record],
                stage=STAGING_STAGE,
                staging_run_id="run-r2",
            )
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", listener)

    assert statements == []


def test_store_record_views_bounds_artifact_refs_before_database_io(db) -> None:
    package = _package(db)
    record = _record("too-many-artifacts")
    record["artifact_refs"] = {
        str(index): {"artifact_id": index + 1}
        for index in range(257)
    }
    statements: list[str] = []

    def capture_statements(_conn, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(db.get_bind(), "before_cursor_execute", capture_statements)
    try:
        with pytest.raises(RecordViewBatchLimitError, match="distinct artifact"):
            store_record_views(
                db,
                package=package,
                contract=_listing_contract("listing"),
                records=[record],
                stage=STAGING_STAGE,
                staging_run_id="run-r2",
            )
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", capture_statements)

    assert statements == []


def test_store_record_views_rejects_malformed_artifact_ref_without_io(db) -> None:
    package = _package(db)
    record = _record("bad-artifact")
    record["artifact_refs"] = {"payload": {"artifact_id": True}}
    statements: list[str] = []

    def capture_statements(_conn, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(db.get_bind(), "before_cursor_execute", capture_statements)
    try:
        with pytest.raises(RecordViewPersistenceError, match="invalid Artifact"):
            store_record_views(
                db,
                package=package,
                contract=_listing_contract("listing"),
                records=[record],
                stage=STAGING_STAGE,
                staging_run_id="run-r2",
            )
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", capture_statements)

    assert statements == []


def test_store_record_views_rejects_one_oversized_record_before_any_write(db) -> None:
    package = _package(db)
    statements, listener = _record_insert_counter(db)
    try:
        with pytest.raises(RecordViewBatchLimitError, match="exceeds the batch byte limit"):
            store_record_views(
                db,
                package=package,
                contract=_listing_contract("listing"),
                records=[_record("large", work_id="x" * 10_000)],
                stage=STAGING_STAGE,
                staging_run_id="run-r2",
                limits=RecordViewBatchLimits(max_rows=10, max_bytes=256),
            )
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", listener)

    assert statements == []


def test_store_record_views_rejects_root_row_limit_before_any_write(db) -> None:
    package = _package(db)
    statements, listener = _record_insert_counter(db)
    try:
        with pytest.raises(RecordViewBatchLimitError, match="root transaction row limit"):
            store_record_views(
                db,
                package=package,
                contract=_listing_contract("listing"),
                records=[_record(f"tag-{index}") for index in range(4)],
                stage=STAGING_STAGE,
                staging_run_id="run-r2",
                limits=RecordViewBatchLimits(
                    max_rows=2,
                    max_bytes=1024 * 1024,
                    max_total_rows=3,
                    max_total_bytes=1024 * 1024,
                ),
            )
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", listener)

    assert statements == []


def test_store_record_views_rejects_root_byte_limit_before_any_write(
    db,
    monkeypatch,
) -> None:
    from webarchiver.site_ai import records as records_module

    package = _package(db)
    monkeypatch.setattr(
        records_module,
        "_estimated_record_input_bytes",
        lambda _values, **_kwargs: 5,
    )
    monkeypatch.setattr(
        records_module,
        "_estimated_record_view_bytes",
        lambda _values, **_kwargs: 10,
    )
    statements, listener = _record_insert_counter(db)
    try:
        with pytest.raises(RecordViewBatchLimitError, match="root transaction byte limit"):
            store_record_views(
                db,
                package=package,
                contract=_listing_contract("listing"),
                records=[_record(f"tag-{index}") for index in range(3)],
                stage=STAGING_STAGE,
                staging_run_id="run-r2",
                limits=RecordViewBatchLimits(
                    max_rows=2,
                    max_bytes=20,
                    max_total_rows=10,
                    max_total_bytes=25,
                ),
            )
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", listener)

    assert statements == []


def test_store_record_views_duplicate_identity_cannot_bypass_input_row_limit(db) -> None:
    package = _package(db)
    statements, listener = _record_insert_counter(db)
    try:
        with pytest.raises(RecordViewBatchLimitError, match="root transaction row limit"):
            store_record_views(
                db,
                package=package,
                contract=_listing_contract("listing"),
                records=[_record("a"), _record("a"), _record("a")],
                stage=STAGING_STAGE,
                staging_run_id="run-r2",
                limits=RecordViewBatchLimits(
                    max_rows=1,
                    max_bytes=1024 * 1024,
                    max_total_rows=2,
                    max_total_bytes=1024 * 1024,
                ),
            )
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", listener)

    assert statements == []


def test_store_record_views_duplicate_identity_cannot_bypass_input_byte_limit(
    db,
    monkeypatch,
) -> None:
    from webarchiver.site_ai import records as records_module

    package = _package(db)
    monkeypatch.setattr(
        records_module,
        "_estimated_record_input_bytes",
        lambda _values, **_kwargs: 5,
    )
    monkeypatch.setattr(
        records_module,
        "_estimated_record_view_bytes",
        lambda _values, **_kwargs: 10,
    )
    statements, listener = _record_insert_counter(db)
    try:
        with pytest.raises(RecordViewBatchLimitError, match="root transaction byte limit"):
            store_record_views(
                db,
                package=package,
                contract=_listing_contract("listing"),
                records=[_record("a"), _record("a"), _record("a")],
                stage=STAGING_STAGE,
                staging_run_id="run-r2",
                limits=RecordViewBatchLimits(
                    max_rows=2,
                    max_bytes=20,
                    max_total_rows=3,
                    max_total_bytes=25,
                ),
            )
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", listener)

    assert statements == []


def test_store_record_views_duplicate_identity_is_last_wins_with_stable_order(db) -> None:
    package = _package(db)
    rows = store_record_views(
        db,
        package=package,
        contract=_listing_contract("listing"),
        records=[
            _record("a", source_suffix="a-old", work_id="old"),
            _record("b"),
            _record("a", source_suffix="a-new", work_id="new"),
        ],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
    )

    assert [row.record_key for row in rows] == [
        _record_key(_record("a"), ["tag", "page"]),
        _record_key(_record("b"), ["tag", "page"]),
    ]
    assert rows[0].source_url == "https://example.test/a-new"
    assert rows[0].record_json["works"] == [{"id": "new"}]


def test_store_record_views_upserts_active_row_in_place(db) -> None:
    package = _package(db)
    first = store_record_views(
        db,
        package=package,
        contract=_listing_contract("listing"),
        records=[_record("a", source_suffix="old", work_id="old")],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
    )[0]
    first_id = first.id

    updated = store_record_views(
        db,
        package=package,
        contract=_listing_contract("listing"),
        records=[_record("a", source_suffix="new", work_id="new")],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
    )[0]

    assert updated.id == first_id
    assert updated.source_url == "https://example.test/new"
    assert updated.record_json["works"] == [{"id": "new"}]


def test_store_record_views_does_not_revive_soft_deleted_history(db) -> None:
    package = _package(db)
    deleted = store_record_views(
        db,
        package=package,
        contract=_listing_contract("listing"),
        records=[_record("a", source_suffix="old", work_id="old")],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
    )[0]
    deleted_id = deleted.id
    deleted.is_deleted = True
    db.flush()

    active = store_record_views(
        db,
        package=package,
        contract=_listing_contract("listing"),
        records=[_record("a", source_suffix="new", work_id="new")],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
    )[0]

    db.refresh(deleted)
    assert active.id != deleted_id
    assert deleted.is_deleted is True
    assert deleted.source_url == "https://example.test/old"
    assert active.is_deleted is False
    assert active.source_url == "https://example.test/new"


def test_record_identity_supports_repeated_soft_delete_and_recreation(db) -> None:
    package = _package(db)
    contract = _listing_contract("listing")

    first = store_record_views(
        db,
        package=package,
        contract=contract,
        records=[_record("a", source_suffix="first")],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
    )[0]
    first.is_deleted = True
    db.flush()

    second = store_record_views(
        db,
        package=package,
        contract=contract,
        records=[_record("a", source_suffix="second")],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
    )[0]
    second.is_deleted = True
    db.flush()

    third = store_record_views(
        db,
        package=package,
        contract=contract,
        records=[_record("a", source_suffix="third")],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
    )[0]
    db.flush()

    rows = db.query(SiteAiRecordView).order_by(SiteAiRecordView.id).all()
    assert [row.id for row in rows] == [first.id, second.id, third.id]
    assert [row.is_deleted for row in rows] == [True, True, False]
    assert [row.source_url for row in rows] == [
        "https://example.test/first",
        "https://example.test/second",
        "https://example.test/third",
    ]

    updated = store_record_views(
        db,
        package=package,
        contract=contract,
        records=[_record("a", source_suffix="updated")],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
    )[0]
    assert updated.id == third.id
    assert db.query(SiteAiRecordView).count() == 3


def test_store_record_views_second_chunk_failure_can_be_rolled_back_as_one_unit(db) -> None:
    package = _package(db)
    db.commit()
    insert_count = 0

    def fail_second_insert(_conn, _cursor, statement, _parameters, _context, _many):
        nonlocal insert_count
        if statement.lstrip().upper().startswith("INSERT INTO SITE_AI_RECORD_VIEWS"):
            insert_count += 1
            if insert_count == 2:
                raise RuntimeError("synthetic second chunk failure")

    event.listen(db.get_bind(), "before_cursor_execute", fail_second_insert)
    try:
        with pytest.raises(RuntimeError, match="second chunk failure"):
            store_record_views(
                db,
                package=package,
                contract=_listing_contract("listing"),
                records=[_record("a"), _record("b")],
                stage=STAGING_STAGE,
                staging_run_id="run-r2",
                limits=RecordViewBatchLimits(max_rows=1, max_bytes=1024 * 1024),
            )
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", fail_second_insert)

    db.rollback()
    assert db.query(SiteAiRecordView).count() == 0


def test_store_record_views_returning_failure_cannot_leak_earlier_chunks(
    db,
    monkeypatch,
) -> None:
    package = _package(db)
    db.commit()
    real_scalars = db.scalars
    insert_count = 0

    def omit_second_returning_row(*args, **kwargs):
        nonlocal insert_count
        result = real_scalars(*args, **kwargs)
        insert_count += 1
        if insert_count != 2:
            return result
        rows = result.all()
        return SimpleNamespace(all=lambda: rows[:-1])

    monkeypatch.setattr(db, "scalars", omit_second_returning_row)

    with pytest.raises(RecordViewPersistenceError, match="every requested identity"):
        store_record_views(
            db,
            package=package,
            contract=_listing_contract("listing"),
            records=[_record("a"), _record("b")],
            stage=STAGING_STAGE,
            staging_run_id="run-r2",
            limits=RecordViewBatchLimits(max_rows=1, max_bytes=1024 * 1024),
        )

    # The application-level proof failure does not poison the root
    # transaction. A caller may catch it and commit unrelated work; neither
    # the first nor second chunk may leak into that commit.
    db.commit()
    assert db.query(SiteAiRecordView).count() == 0


def test_store_record_views_success_remains_owned_by_outer_transaction(db) -> None:
    package = _package(db)
    db.commit()

    store_record_views(
        db,
        package=package,
        contract=_listing_contract("listing"),
        records=[_record("a")],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
    )
    db.rollback()

    assert db.query(SiteAiRecordView).count() == 0


def test_store_record_views_never_commits(db) -> None:
    package = _package(db)

    def unexpected_commit():
        pytest.fail("store_record_views must not commit")

    db.commit = unexpected_commit
    rows = store_record_views(
        db,
        package=package,
        contract=_listing_contract("listing"),
        records=[_record("a")],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
    )
    assert len(rows) == 1


def test_clear_staging_records_uses_one_bounded_bulk_update(db) -> None:
    package = _package(db)
    store_record_views(
        db,
        package=package,
        contract=_listing_contract("listing"),
        records=[_record("a"), _record("b"), _record("c")],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
    )
    statements: list[str] = []

    def capture_updates(_conn, _cursor, statement, _parameters, _context, _many):
        if statement.lstrip().upper().startswith("UPDATE SITE_AI_RECORD_VIEWS"):
            statements.append(statement)

    event.listen(db.get_bind(), "before_cursor_execute", capture_updates)
    try:
        assert clear_staging_records(db, package=package, max_rows=3) == 3
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", capture_updates)

    assert len(statements) == 1
    rows = db.query(SiteAiRecordView).order_by(SiteAiRecordView.id).all()
    assert all(row.is_deleted and row.deleted_at is not None for row in rows)


def test_clear_staging_records_rejects_over_limit_before_update(db) -> None:
    package = _package(db)
    store_record_views(
        db,
        package=package,
        contract=_listing_contract("listing"),
        records=[_record("a"), _record("b")],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
    )
    statements: list[str] = []

    def capture_updates(_conn, _cursor, statement, _parameters, _context, _many):
        if statement.lstrip().upper().startswith("UPDATE SITE_AI_RECORD_VIEWS"):
            statements.append(statement)

    event.listen(db.get_bind(), "before_cursor_execute", capture_updates)
    try:
        with pytest.raises(RecordViewBatchLimitError, match="lifecycle row limit"):
            clear_staging_records(db, package=package, max_rows=1)
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", capture_updates)

    assert statements == []
    assert db.query(SiteAiRecordView).filter(SiteAiRecordView.is_deleted.is_(False)).count() == 2


def test_promote_staging_records_uses_dependency_ordered_bulk_updates(db) -> None:
    package = _package(db)
    contract = _listing_contract("listing")
    store_record_views(
        db,
        package=package,
        contract=contract,
        records=[_record("old")],
        stage=PRODUCTION_STAGE,
        staging_run_id="",
    )
    store_record_views(
        db,
        package=package,
        contract=contract,
        records=[_record("a"), _record("b")],
        stage=STAGING_STAGE,
        staging_run_id="run-r2",
    )
    statements: list[str] = []

    def capture_updates(_conn, _cursor, statement, _parameters, _context, _many):
        if statement.lstrip().upper().startswith("UPDATE SITE_AI_RECORD_VIEWS"):
            statements.append(statement)

    event.listen(db.get_bind(), "before_cursor_execute", capture_updates)
    try:
        assert promote_staging_records(db, package=package, max_rows=3) == 2
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", capture_updates)

    assert len(statements) == 2
    active = db.query(SiteAiRecordView).filter(SiteAiRecordView.is_deleted.is_(False)).all()
    assert {row.record_key for row in active} == {
        _record_key(_record("a"), ["tag", "page"]),
        _record_key(_record("b"), ["tag", "page"]),
    }
    assert all(row.stage == PRODUCTION_STAGE and row.staging_run_id == "" for row in active)


def test_promote_staging_records_only_promotes_the_package_run(db) -> None:
    package = _package(db)
    contract = _listing_contract("listing")
    store_record_views(
        db,
        package=package,
        contract=contract,
        records=[_record("current")],
        stage=STAGING_STAGE,
        staging_run_id=package.staging_run_id,
    )
    store_record_views(
        db,
        package=package,
        contract=contract,
        records=[_record("stale")],
        stage=STAGING_STAGE,
        staging_run_id="run-stale",
    )

    assert promote_staging_records(db, package=package, max_rows=1) == 1

    current, stale = db.query(SiteAiRecordView).order_by(SiteAiRecordView.id).all()
    assert (current.stage, current.staging_run_id) == (PRODUCTION_STAGE, "")
    assert (stale.stage, stale.staging_run_id) == (STAGING_STAGE, "run-stale")
    assert stale.is_deleted is False


def test_promote_without_current_staging_does_not_retire_production(db) -> None:
    package = _package(db)
    contract = _listing_contract("listing")
    production = store_record_views(
        db,
        package=package,
        contract=contract,
        records=[_record("production")],
        stage=PRODUCTION_STAGE,
        staging_run_id="",
    )[0]
    store_record_views(
        db,
        package=package,
        contract=contract,
        records=[_record("stale")],
        stage=STAGING_STAGE,
        staging_run_id="run-stale",
    )

    assert promote_staging_records(db, package=package) == 0

    db.refresh(production)
    assert production.is_deleted is False


@pytest.mark.parametrize("short_update_call", [1, 2])
def test_promote_rowcount_mismatch_rolls_back_the_whole_primitive(
    db,
    monkeypatch,
    short_update_call: int,
) -> None:
    package = _package(db)
    contract = _listing_contract("listing")
    production = store_record_views(
        db,
        package=package,
        contract=contract,
        records=[_record("production")],
        stage=PRODUCTION_STAGE,
        staging_run_id="",
    )[0]
    staging = store_record_views(
        db,
        package=package,
        contract=contract,
        records=[_record("current")],
        stage=STAGING_STAGE,
        staging_run_id=package.staging_run_id or "",
    )[0]
    real_update = Query.update
    calls = 0

    def short_update(query, *args, **kwargs):
        nonlocal calls
        calls += 1
        updated = real_update(query, *args, **kwargs)
        return updated - 1 if calls == short_update_call else updated

    monkeypatch.setattr(Query, "update", short_update)

    with pytest.raises(RecordViewPersistenceError, match="preflight row set"):
        promote_staging_records(db, package=package)

    # A script may catch the primitive error and later commit unrelated work;
    # neither half of this relation transition may leak into that commit.
    db.commit()
    db.refresh(production)
    db.refresh(staging)
    assert (production.stage, production.is_deleted) == (PRODUCTION_STAGE, False)
    assert (staging.stage, staging.staging_run_id, staging.is_deleted) == (
        STAGING_STAGE,
        package.staging_run_id,
        False,
    )


def test_records_for_url_fails_closed_above_render_row_limit(db) -> None:
    package = _package(db)
    store_record_views(
        db,
        package=package,
        contract=_listing_contract("listing"),
        records=[
            _record("a", source_suffix="shared"),
            _record("b", source_suffix="shared"),
        ],
        stage=PRODUCTION_STAGE,
        staging_run_id="",
    )

    with pytest.raises(RecordViewBatchLimitError, match="URL render exceeds"):
        records_for_url(
            db,
            apex_domain_id=package.apex_domain_id,
            url="https://example.test/shared",
            max_rows=1,
        )


def test_store_record_views_rejects_unsupported_dialect_before_execution() -> None:
    db = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="mysql")),
    )
    package = SimpleNamespace(id=1, apex_domain_id=2, script_id=3)

    with pytest.raises(RuntimeError, match="unsupported for mysql"):
        store_record_views(
            db,
            package=package,
            contract=_listing_contract("listing"),
            records=[_record("a")],
            stage=STAGING_STAGE,
            staging_run_id="run-r2",
        )


@pytest.mark.parametrize(
    ("insert_factory", "dialect"),
    [
        (postgresql_insert, postgresql.dialect()),
        (sqlite_insert, sqlite.dialect()),
    ],
)
def test_record_view_upsert_sql_targets_full_active_identity_and_returns_rows(
    insert_factory,
    dialect,
) -> None:
    statement = _record_view_upsert_statement(
        insert_factory,
        [
            {
                "apex_domain_id": 1,
                "site_package_id": 2,
                "script_id": 3,
                "source_url": "https://example.test/a",
                "record_key": _record_key(_record("a"), ["tag", "page"]),
                "record_type": "listing",
                "stage": STAGING_STAGE,
                "staging_run_id": "run-r2",
                "record_json": {"tag": "a"},
                "artifact_refs_json": None,
                "is_deleted": False,
                "deleted_at": None,
            }
        ],
    )
    sql = " ".join(str(statement.compile(dialect=dialect)).split())

    assert (
        "ON CONFLICT (site_package_id, stage, staging_run_id, record_type, "
        "record_key) WHERE is_deleted IS"
    ) in sql
    assert "RETURNING" in sql
    assert "id" in sql.partition("RETURNING")[2]
