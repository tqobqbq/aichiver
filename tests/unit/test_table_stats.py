from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from webarchiver.api.app import create_app
from webarchiver.db.enums import LlmJobKind, LlmJobStatus
from webarchiver.db.models import Base, LlmJob, RuntimeSetting


@pytest.fixture()
def db() -> Session:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine, expire_on_commit=False)
    session = maker()
    yield session
    session.close()


def _client_with_db(db: Session) -> TestClient:
    from webarchiver.api.deps import db_session

    app = create_app()
    app.dependency_overrides[db_session] = lambda: db
    return TestClient(app)


def test_table_stats_reports_every_orm_table_with_exact_sqlite_counts(db: Session) -> None:
    db.add(RuntimeSetting(key="crawl_workers", value_json={"value": 8}))
    db.add(RuntimeSetting(key="plan_workers", value_json={"value": 2}))
    db.commit()

    response = _client_with_db(db).get("/api/tables/stats")
    assert response.status_code == 200
    payload = response.json()

    items = {item["name"]: item for item in payload["items"]}
    assert set(items) == set(Base.metadata.tables)
    assert items["runtime_settings"]["row_count"] == 2
    assert items["runtime_settings"]["estimated"] is False
    assert items["runtime_settings"]["exists"] is True
    assert items["runtime_settings"]["column_count"] > 0
    assert items["get_captures"]["row_count"] == 0
    # Sorted output keeps the console rendering stable.
    assert [item["name"] for item in payload["items"]] == sorted(items)


def test_table_stats_lists_extra_runtime_tables_and_hides_alembic_version(db: Session) -> None:
    bind = db.get_bind()
    with bind.connect() as conn:
        conn.execute(text("CREATE TABLE wa_custom_demo (id INTEGER PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32))"))
        conn.commit()

    payload = _client_with_db(db).get("/api/tables/stats").json()

    assert payload["extra_tables"] == ["wa_custom_demo"]
    assert "alembic_version" not in {item["name"] for item in payload["items"]}


def test_table_stats_marks_missing_tables(db: Session) -> None:
    bind = db.get_bind()
    with bind.connect() as conn:
        conn.execute(text("DROP TABLE human_labels"))
        conn.commit()

    payload = _client_with_db(db).get("/api/tables/stats").json()

    items = {item["name"]: item for item in payload["items"]}
    assert items["human_labels"]["exists"] is False
    assert items["human_labels"]["row_count"] is None


def test_table_browser_uses_stable_server_side_sort_filter_and_cursor(db: Session) -> None:
    for key in ("zeta", "crawl_workers", "alpha", "plan_workers", "middle"):
        db.add(RuntimeSetting(key=key, value_json={"value": key}))
    db.commit()
    client = _client_with_db(db)

    first = client.get(
        "/api/tables/runtime_settings",
        params={"sort_by": "key", "sort_dir": "asc", "limit": 2},
    ).json()
    second = client.get(
        "/api/tables/runtime_settings",
        params={
            "sort_by": "key",
            "sort_dir": "asc",
            "limit": 2,
            "cursor": first["next_cursor"],
        },
    ).json()

    assert [row["key"] for row in first["items"]] == ["alpha", "crawl_workers"]
    assert [row["key"] for row in second["items"]] == ["middle", "plan_workers"]
    assert {row["id"] for row in first["items"]}.isdisjoint(row["id"] for row in second["items"])
    assert first["has_more"] is True

    filtered = client.get(
        "/api/tables/runtime_settings",
        params={"filter_column": "key", "filter_op": "contains", "filter_value": "worker"},
    ).json()
    assert {row["key"] for row in filtered["items"]} == {"crawl_workers", "plan_workers"}

    mismatch = client.get(
        "/api/tables/runtime_settings",
        params={"sort_by": "id", "cursor": first["next_cursor"]},
    )
    assert mismatch.status_code == 400
    assert mismatch.json()["detail"] == "cursor does not match the requested ordering"


def test_table_browser_masks_sensitive_columns_in_schema_and_rows(db: Session) -> None:
    db.add(
        LlmJob(
            kind=LlmJobKind.REWRITE,
            status=LlmJobStatus.RUNNING,
            instruction="safe to display",
            worker_token="private-token",
        )
    )
    db.commit()
    client = _client_with_db(db)

    schema = client.get("/api/tables/llm_jobs/schema").json()
    worker_token = next(column for column in schema["columns"] if column["name"] == "worker_token")
    assert worker_token["masked"] is True
    assert worker_token["filterable"] is False

    row = client.get("/api/tables/llm_jobs").json()["items"][0]
    assert row["worker_token"] == "[REDACTED]"
    assert row["instruction"] == "safe to display"

    rejected = client.get(
        "/api/tables/llm_jobs",
        params={"filter_column": "worker_token", "filter_value": "private"},
    )
    assert rejected.status_code == 400
