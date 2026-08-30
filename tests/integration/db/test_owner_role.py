from __future__ import annotations

from collections.abc import Iterator
import secrets
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus
import pytest
from sqlalchemy import event
from sqlalchemy.engine import make_url

from aichiver.db.session import build_session_factory


pytestmark = pytest.mark.integration


@pytest.fixture()
def owner_roles(
    postgres_admin_conninfo: str,
) -> Iterator[tuple[str, str, str]]:
    suffix = uuid4().hex[:20]
    owner = f"wa_owner_{suffix}"
    application = f"wa_app_{suffix}"
    password = secrets.token_urlsafe(32)
    admin_target = make_url(postgres_admin_conninfo)
    admin = psycopg.connect(postgres_admin_conninfo, autocommit=True)
    created_roles: list[str] = []
    database_granted = False
    try:
        with admin.cursor() as cursor:
            cursor.execute(
                sql.SQL(
                    "CREATE ROLE {} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    "NOREPLICATION NOBYPASSRLS"
                ).format(sql.Identifier(owner))
            )
            created_roles.append(owner)
            cursor.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN INHERIT PASSWORD {} NOSUPERUSER "
                    "NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                ).format(sql.Identifier(application), sql.Literal(password))
            )
            created_roles.append(application)
            cursor.execute(
                sql.SQL("GRANT {} TO {}").format(
                    sql.Identifier(owner),
                    sql.Identifier(application),
                )
            )
            cursor.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(admin.info.dbname),
                    sql.Identifier(application),
                )
            )
            database_granted = True
        application_url = admin_target.set(
            drivername="postgresql+psycopg",
            username=application,
            password=password,
        ).render_as_string(hide_password=False)
        yield application_url, application, owner
    finally:
        try:
            with admin.cursor() as cursor:
                if application in created_roles:
                    cursor.execute(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE usename = %s AND pid <> pg_backend_pid()",
                        (application,),
                    )
                if database_granted:
                    cursor.execute(
                        sql.SQL("REVOKE CONNECT ON DATABASE {} FROM {}").format(
                            sql.Identifier(admin.info.dbname),
                            sql.Identifier(application),
                        )
                    )
                for role in reversed(created_roles):
                    cursor.execute(
                        sql.SQL("DROP ROLE {}").format(sql.Identifier(role))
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
