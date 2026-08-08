from __future__ import annotations

from collections.abc import Iterator
import os
import secrets
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.pq import TransactionStatus
import pytest
from sqlalchemy import URL, event

from webarchiver.db.session import build_session_factory


pytestmark = pytest.mark.integration


@pytest.fixture()
def owner_roles() -> Iterator[tuple[str, str, str]]:
    admin_url = os.environ.get("WEBARCHIVER_TEST_POSTGRES_URL", "").strip()
    if not admin_url:
        pytest.skip("set WEBARCHIVER_TEST_POSTGRES_URL for PostgreSQL integration")
    suffix = uuid4().hex[:20]
    owner = f"wa_owner_{suffix}"
    application = f"wa_app_{suffix}"
    password = secrets.token_urlsafe(32)
    admin = psycopg.connect(admin_url, autocommit=True)
    try:
        with admin.cursor() as cursor:
            cursor.execute(
                sql.SQL(
                    "CREATE ROLE {} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    "NOREPLICATION NOBYPASSRLS"
                ).format(sql.Identifier(owner))
            )
            cursor.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN INHERIT PASSWORD {} NOSUPERUSER "
                    "NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                ).format(sql.Identifier(application), sql.Literal(password))
            )
            cursor.execute(
                sql.SQL("GRANT {} TO {}").format(
                    sql.Identifier(owner),
                    sql.Identifier(application),
                )
            )
        values = conninfo_to_dict(admin_url)
        application_url = URL.create(
            "postgresql+psycopg",
            username=application,
            password=password,
            host=values.get("host"),
            port=int(values["port"]) if values.get("port") else None,
            database=values.get("dbname") or values.get("user"),
        ).render_as_string(hide_password=False)
        yield application_url, application, owner
    finally:
        try:
            with admin.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE usename = %s AND pid <> pg_backend_pid()",
                    (application,),
                )
                cursor.execute(
                    sql.SQL("DROP OWNED BY {} CASCADE").format(
                        sql.Identifier(application)
                    )
                )
                cursor.execute(
                    sql.SQL("DROP ROLE IF EXISTS {}").format(
                        sql.Identifier(application)
                    )
                )
                cursor.execute(
                    sql.SQL("DROP OWNED BY {} CASCADE").format(
                        sql.Identifier(owner)
                    )
                )
                cursor.execute(
                    sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(owner))
                )
        finally:
            admin.close()


def test_each_application_checkout_is_idle_and_uses_the_common_owner(
    owner_roles: tuple[str, str, str],
) -> None:
    application_url, application, owner = owner_roles
    engine, _factory = build_session_factory(
        application_url,
        owner_role=owner,
    )
    checkout_states: list[TransactionStatus] = []

    @event.listens_for(engine, "checkout")
    def observe_checkout(dbapi_connection, _record, _proxy) -> None:
        checkout_states.append(dbapi_connection.info.transaction_status)

    try:
        for _attempt in range(2):
            with engine.connect() as connection:
                row = connection.exec_driver_sql(
                    "SELECT session_user, current_user"
                ).one()
                assert tuple(row) == (application, owner)
    finally:
        engine.dispose()

    assert checkout_states == [TransactionStatus.IDLE, TransactionStatus.IDLE]
