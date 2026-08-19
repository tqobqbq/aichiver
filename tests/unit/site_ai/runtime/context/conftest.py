from __future__ import annotations

import pytest

import sqlalchemy as sa

from sqlalchemy.orm import Session, sessionmaker


@pytest.fixture()
def direct_adapter_session() -> Session:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:", future=True)

    @sa.event.listens_for(engine, "connect")
    def _install_notify(connection, _record) -> None:
        connection.create_function("pg_notify", 2, lambda _channel, _payload: "")

    ddl = (
        """
        CREATE TABLE site_ai_packages (
            created_at INTEGER DEFAULT 0 NOT NULL,
            updated_at INTEGER DEFAULT 0 NOT NULL,
            id INTEGER PRIMARY KEY,
            is_active BOOLEAN DEFAULT 0 NOT NULL
        )
        """,
        """
        CREATE TABLE apex_domains (
            created_at INTEGER DEFAULT 0 NOT NULL,
            updated_at INTEGER DEFAULT 0 NOT NULL,
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            crawl_count INTEGER DEFAULT 0 NOT NULL,
            success_count INTEGER DEFAULT 0 NOT NULL,
            failure_count INTEGER DEFAULT 0 NOT NULL,
            site_ai_package_id INTEGER DEFAULT 0 NOT NULL,
            pending_site_ai_package_id INTEGER,
            status INTEGER DEFAULT 0 NOT NULL,
            seen_http BOOLEAN DEFAULT 0 NOT NULL,
            seen_https BOOLEAN DEFAULT 1 NOT NULL,
            site_ai_package_waiting BOOLEAN DEFAULT 0 NOT NULL,
            apex_hostname TEXT NOT NULL UNIQUE,
            notes_json JSON
        )
        """,
        """
        CREATE TABLE full_domains (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            apex_domain_id INTEGER NOT NULL,
            subdomain TEXT,
            UNIQUE (apex_domain_id, subdomain)
        )
        """,
        """
        CREATE TABLE get_urls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            full_domain_id INTEGER NOT NULL,
            is_https BOOLEAN NOT NULL,
            path_digest TEXT NOT NULL,
            path TEXT NOT NULL,
            UNIQUE (full_domain_id, is_https, path_digest)
        )
        """,
        """
        CREATE TABLE get_url_states (
            last_complete_get_capture_id INTEGER,
            last_processing_attempted_at INTEGER,
            last_processing_success_at INTEGER,
            last_fetch_attempted_at INTEGER,
            last_fetch_success_at INTEGER,
            url_id INTEGER PRIMARY KEY,
            score_version INTEGER DEFAULT 0 NOT NULL,
            score INTEGER DEFAULT 0 NOT NULL,
            topic_score INTEGER DEFAULT 0 NOT NULL,
            uncertainty INTEGER DEFAULT 100 NOT NULL,
            processing_consecutive_failures INTEGER DEFAULT 0 NOT NULL,
            last_http_status INTEGER,
            last_processing_error_kind INTEGER,
            last_fetch_error_kind INTEGER,
            suppression_reason TEXT
        )
        """,
        """
        CREATE TABLE url_blacklist_rules (
            created_at INTEGER DEFAULT 0 NOT NULL,
            updated_at INTEGER DEFAULT 0 NOT NULL,
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            enabled BOOLEAN DEFAULT 1 NOT NULL,
            kind TEXT NOT NULL,
            pattern TEXT NOT NULL
        )
        """,
    )
    with engine.begin() as connection:
        for statement in ddl:
            connection.exec_driver_sql(statement)
    sessions = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
        future=True,
    )
    with sessions() as db:
        yield db
    engine.dispose()
