from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from webarchiver.api.app import create_app
from webarchiver.api.routes_tables import list_table_rows, list_tables
from webarchiver.db.models import Base, RuntimeSetting


def test_table_routes_exist() -> None:
    assert callable(list_tables)
    assert callable(list_table_rows)


def test_list_tables_exposes_allowlisted_operational_tables() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        result = list_tables(db)
    engine.dispose()

    table_names = {row["name"] for row in result["items"]}
    assert {"get_urls", "get_captures", "post_captures"}.issubset(table_names)
    assert "proxies" not in table_names
    assert "search_documents" not in table_names


@pytest.mark.parametrize(
    ("sort_dir", "expected_keys"),
    [("asc", ["earlier", "later"]), ("desc", ["later", "earlier"])],
)
def test_datetime_cursor_preserves_subsecond_order(sort_dir: str, expected_keys: list[str]) -> None:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine, expire_on_commit=False)
    with maker() as db:
        second = datetime(2026, 7, 30, 12, 0, 0, tzinfo=UTC)
        db.add_all(
            [
                RuntimeSetting(
                    key="earlier",
                    value_json={"value": 1},
                    created_at=second.replace(microsecond=100_000),
                ),
                RuntimeSetting(
                    key="later",
                    value_json={"value": 2},
                    created_at=second.replace(microsecond=900_000),
                ),
            ]
        )
        db.commit()

        from webarchiver.api.deps import db_session

        app = create_app()
        app.dependency_overrides[db_session] = lambda: db
        client = TestClient(app)
        first = client.get(
            "/api/tables/runtime_settings",
            params={"sort_by": "created_at", "sort_dir": sort_dir, "limit": 1},
        )
        second_page = client.get(
            "/api/tables/runtime_settings",
            params={
                "sort_by": "created_at",
                "sort_dir": sort_dir,
                "limit": 1,
                "cursor": first.json()["next_cursor"],
            },
        )

        assert first.status_code == second_page.status_code == 200
        pages = [first.json(), second_page.json()]
        assert [page["items"][0]["key"] for page in pages] == expected_keys
        assert [page["items"][0]["created_at"] for page in pages] == [int(second.timestamp())] * 2
        assert pages[0]["has_more"] is True
        assert pages[1]["has_more"] is False
        assert pages[1]["next_cursor"] is None
    engine.dispose()
