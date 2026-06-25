from datetime import UTC, datetime

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from webarchiver.db.models import GetCapture, PostCapture
from webarchiver.replay.capture_lookup import fallback_timemap_records_for_url, response_capture_for_url


def _create_capture_tables(connection: object) -> None:
    connection.execute(
        text(
            """
            CREATE TABLE get_captures (
                id INTEGER PRIMARY KEY,
                url_id INTEGER NOT NULL,
                script_id INTEGER NOT NULL,
                artifact_id INTEGER,
                artifact_processor_script_id INTEGER NOT NULL DEFAULT 0,
                trigger_type VARCHAR(32),
                status VARCHAR(32),
                http_status INTEGER,
                content_type_code INTEGER,
                final_url TEXT,
                started_at DATETIME,
                finished_at DATETIME,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                deleted_at DATETIME,
                is_deleted BOOLEAN NOT NULL DEFAULT 0
            )
            """
        )
    )
    connection.execute(
        text(
            """
            CREATE TABLE post_captures (
                id INTEGER PRIMARY KEY,
                url_id INTEGER NOT NULL,
                script_id INTEGER NOT NULL,
                request_artifact_id INTEGER,
                response_artifact_id INTEGER,
                artifact_processor_script_id INTEGER NOT NULL DEFAULT 0,
                trigger_type VARCHAR(32),
                status VARCHAR(32),
                http_status INTEGER,
                request_content_type_code INTEGER,
                content_type_code INTEGER,
                final_url TEXT,
                started_at DATETIME,
                finished_at DATETIME,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                deleted_at DATETIME,
                is_deleted BOOLEAN NOT NULL DEFAULT 0
            )
            """
        )
    )


def _session_factory() -> sessionmaker:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    with engine.begin() as connection:
        _create_capture_tables(connection)
    return sessionmaker(bind=engine, future=True)


def test_fallback_timemap_records_apply_cursor_before_limit_across_capture_tables() -> None:
    factory = _session_factory()
    with factory() as db:
        db.add_all(
            [
                GetCapture(
                    id=1,
                    url_id=1,
                    script_id=1,
                    final_url="https://example.com/page",
                    finished_at=datetime(2026, 5, 11, 8, 0, tzinfo=UTC),
                    is_deleted=False,
                ),
                GetCapture(
                    id=7,
                    url_id=1,
                    script_id=1,
                    final_url="https://example.com/page",
                    finished_at=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                    is_deleted=False,
                ),
                GetCapture(
                    id=9,
                    url_id=1,
                    script_id=1,
                    final_url="https://example.com/page",
                    finished_at=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                    is_deleted=False,
                ),
                PostCapture(
                    id=8,
                    url_id=1,
                    script_id=1,
                    final_url="https://example.com/page",
                    finished_at=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                    is_deleted=False,
                ),
            ]
        )
        db.commit()

        records = fallback_timemap_records_for_url(
            db,
            "https://example.com/page",
            limit=2,
            after=("20260511090000", "get", 7),
        )

    assert [(entry["capture_kind"], entry["capture_id"]) for entry, _capture in records] == [
        ("get", 9),
        ("post", 8),
    ]


def test_response_capture_for_url_selects_latest_capture_across_get_and_post() -> None:
    factory = _session_factory()
    with factory() as db:
        db.add_all(
            [
                GetCapture(
                    id=10,
                    url_id=1,
                    script_id=1,
                    final_url="https://example.com/api/data.json",
                    finished_at=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                    is_deleted=False,
                ),
                PostCapture(
                    id=4,
                    url_id=1,
                    script_id=1,
                    final_url="https://example.com/api/data.json",
                    finished_at=datetime(2026, 5, 11, 9, 20, tzinfo=UTC),
                    is_deleted=False,
                ),
            ]
        )
        db.commit()

        result = response_capture_for_url(
            db,
            "https://example.com/api/data.json",
            not_after=datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
        )

    assert result is not None
    assert getattr(result, "kind") == "post"
    assert result.id == 4
