from datetime import UTC, datetime, timedelta

import pytest

from fastapi.testclient import TestClient

from sqlalchemy import Engine

from sqlalchemy.orm import Session, sessionmaker

from aichiver.composition.api_application import build_api_application

from aichiver.api.pagination import datetime_cursor_value, encode_cursor

from aichiver.api.routes.tables.routes import list_tables

from aichiver.db.models import ApexRateLimitWindow, RuntimeSetting


def test_list_tables_exposes_allowlisted_operational_tables(
    postgres_database_engine: Engine,
) -> None:
    with Session(postgres_database_engine) as db:
        result = list_tables(db)

    table_names = {row["name"] for row in result["items"]}
    assert {"get_urls", "get_captures", "post_captures"}.issubset(table_names)
    assert "proxies" not in table_names
    assert "search_documents" not in table_names


@pytest.mark.parametrize(
    ("sort_dir", "expected_keys"),
    [("asc", ["earlier", "later"]), ("desc", ["later", "earlier"])],
)
def test_project_second_cursor_uses_string_primary_key_without_losing_ties(
    sort_dir: str,
    expected_keys: list[str],
    postgres_database_engine: Engine,
) -> None:
    maker = sessionmaker(bind=postgres_database_engine, expire_on_commit=False)
    with maker() as db:
        second = datetime(2026, 8, 10, 12, 0, 0, tzinfo=UTC)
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

        from aichiver.api.deps import db_session

        app = build_api_application()
        app.dependency_overrides[db_session] = lambda: db
        client = TestClient(app)
        pages = _all_pages(
            client,
            "runtime_settings",
            sort_by="created_at",
            sort_dir=sort_dir,
        )

        assert [page["items"][0]["key"] for page in pages] == expected_keys
        assert [page["items"][0]["created_at"] for page in pages] == [
            int(second.timestamp())
        ] * 2
        assert pages[0]["has_more"] is True
        assert pages[1]["has_more"] is False
        assert pages[1]["next_cursor"] is None


@pytest.mark.parametrize("sort_dir", ["asc", "desc"])
def test_project_second_cursor_uses_the_complete_composite_primary_key(
    sort_dir: str,
    postgres_database_engine: Engine,
) -> None:
    maker = sessionmaker(bind=postgres_database_engine, expire_on_commit=False)
    with maker() as db:
        second = datetime(2026, 8, 10, 12, 0, 0, tzinfo=UTC)
        identities = [("a.example", 1), ("a.example", 2), ("b.example", 1)]
        db.add_all(
            ApexRateLimitWindow(
                apex_hostname=hostname,
                duration_ns=duration,
                window_started_at=second,
                window_ends_at=second + timedelta(seconds=2),
                used_cost=0,
            )
            for hostname, duration in reversed(identities)
        )
        db.commit()

        from aichiver.api.deps import db_session

        app = build_api_application()
        app.dependency_overrides[db_session] = lambda: db
        pages = _all_pages(
            TestClient(app),
            "apex_rate_limit_windows",
            sort_by="window_started_at",
            sort_dir=sort_dir,
        )

        observed = [
            (page["items"][0]["apex_hostname"], page["items"][0]["duration_ns"])
            for page in pages
        ]
        assert observed == (identities if sort_dir == "asc" else identities[::-1])
        assert len(set(observed)) == len(identities)


def test_table_cursor_rejects_a_malformed_primary_key_shape(
    postgres_database_engine: Engine,
) -> None:
    with Session(postgres_database_engine) as db:
        second = datetime(2026, 8, 10, 12, 0, 0, tzinfo=UTC)
        db.add(
            RuntimeSetting(
                key="stable-key",
                value_json={},
                created_at=second,
            )
        )
        db.commit()

        from aichiver.api.deps import db_session

        app = build_api_application()
        app.dependency_overrides[db_session] = lambda: db
        malformed = encode_cursor(
            "table:runtime_settings",
            {
                "value": datetime_cursor_value(second),
                "primary_key": [{"name": "id", "value": 1}],
            },
            filters={
                "sort_by": "created_at",
                "sort_dir": "asc",
                "filter_column": None,
                "filter_op": "contains",
                "filter_value": None,
            },
        )
        response = TestClient(app).get(
            "/api/tables/runtime_settings",
            params={
                "sort_by": "created_at",
                "sort_dir": "asc",
                "cursor": malformed,
            },
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "invalid cursor"


def test_table_cursor_rejects_a_sort_value_that_disagrees_with_its_primary_key(
    postgres_database_engine: Engine,
) -> None:
    with Session(postgres_database_engine) as db:
        db.add(RuntimeSetting(key="actual-key", value_json={}))
        db.commit()

        from aichiver.api.deps import db_session

        app = build_api_application()
        app.dependency_overrides[db_session] = lambda: db
        malformed = encode_cursor(
            "table:runtime_settings",
            {
                "value": "different-key",
                "primary_key": [{"name": "key", "value": "actual-key"}],
            },
            filters={
                "sort_by": "key",
                "sort_dir": "asc",
                "filter_column": None,
                "filter_op": "contains",
                "filter_value": None,
            },
        )
        response = TestClient(app).get(
            "/api/tables/runtime_settings",
            params={"sort_by": "key", "sort_dir": "asc", "cursor": malformed},
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "invalid cursor"


def test_table_without_id_defaults_to_its_first_primary_key(
    postgres_database_engine: Engine,
) -> None:
    with Session(postgres_database_engine) as db:
        db.add(RuntimeSetting(key="setting-key", value_json={}))
        db.commit()

        from aichiver.api.deps import db_session

        app = build_api_application()
        app.dependency_overrides[db_session] = lambda: db
        response = TestClient(app).get("/api/tables/runtime_settings")

        assert response.status_code == 200
        assert response.json()["ordering"] == {"sort_by": "key", "sort_dir": "desc"}


def _all_pages(
    client: TestClient,
    table_name: str,
    *,
    sort_by: str,
    sort_dir: str,
) -> list[dict[str, object]]:
    pages: list[dict[str, object]] = []
    cursor: str | None = None
    seen_cursors: set[str] = set()
    while True:
        params = {"sort_by": sort_by, "sort_dir": sort_dir, "limit": 1}
        if cursor is not None:
            params["cursor"] = cursor
        response = client.get(f"/api/tables/{table_name}", params=params)
        assert response.status_code == 200, response.text
        page = response.json()
        pages.append(page)
        cursor = page["next_cursor"]
        if cursor is None:
            return pages
        assert cursor not in seen_cursors
        seen_cursors.add(cursor)
