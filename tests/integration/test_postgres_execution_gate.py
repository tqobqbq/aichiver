"""Real PostgreSQL proofs for the private durable execution control plane."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import os
import secrets
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from webarchiver.route_packages.gates import GLOBAL_EXECUTION_GATE, GateBackendError
from webarchiver.route_packages.postgres_gates import (
    ControlPlaneRolePolicy,
    PostgresAdvisoryGateBackend,
)


pytestmark = pytest.mark.integration


@dataclass(frozen=True, slots=True)
class _GateRoles:
    admin_url: str
    control_url: str
    app_url: str
    data_url: str
    control: str
    app: str
    data: str
    owner: str
    project_schema: str

    @property
    def policy(self) -> ControlPlaneRolePolicy:
        return ControlPlaneRolePolicy(
            owner_role=self.control,
            denied_roles=(self.app, self.data, self.owner),
        )

    def backend(self) -> PostgresAdvisoryGateBackend:
        return PostgresAdvisoryGateBackend(
            lambda: psycopg.connect(self.control_url),
            role_policy=self.policy,
        )


@pytest.fixture(scope="module")
def gate_roles() -> Iterator[_GateRoles]:
    admin_url = os.environ.get("WEBARCHIVER_TEST_POSTGRES_URL", "").strip()
    if not admin_url:
        pytest.skip("set WEBARCHIVER_TEST_POSTGRES_URL for PostgreSQL integration")
    suffix = uuid4().hex[:16]
    control = f"wa_gate_control_{suffix}"
    app = f"wa_gate_app_{suffix}"
    data = f"wa_gate_data_{suffix}"
    owner = f"wa_gate_owner_{suffix}"
    project_schema = f"wa_gate_project_{suffix}"
    passwords = {role: secrets.token_urlsafe(24) for role in (control, app, data)}
    admin = psycopg.connect(admin_url, autocommit=True)
    created_roles: list[str] = []
    private_schema_created = False
    project_schema_created = False
    try:
        with admin.cursor() as cursor:
            cursor.execute("SELECT to_regnamespace('webarchiver_control')")
            if cursor.fetchone() != (None,):
                pytest.skip(
                    "integration database already owns webarchiver_control"
                )
            cursor.execute(
                sql.SQL(
                    "CREATE ROLE {} NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB "
                    "NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                ).format(sql.Identifier(owner))
            )
            created_roles.append(owner)
            for role in (control, app, data):
                cursor.execute(
                    sql.SQL(
                        "CREATE ROLE {} LOGIN INHERIT PASSWORD {} NOSUPERUSER "
                        "NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                    ).format(sql.Identifier(role), sql.Literal(passwords[role]))
                )
                created_roles.append(role)
            cursor.execute(
                sql.SQL("GRANT {} TO {}, {}").format(
                    sql.Identifier(owner),
                    sql.Identifier(app),
                    sql.Identifier(data),
                )
            )
            cursor.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}, {}").format(
                    sql.Identifier(admin.info.dbname),
                    sql.Identifier(control),
                    sql.Identifier(app),
                    sql.Identifier(data),
                )
            )
            cursor.execute(
                sql.SQL(
                    "CREATE SCHEMA webarchiver_control AUTHORIZATION {}"
                ).format(sql.Identifier(control))
            )
            private_schema_created = True
            cursor.execute("REVOKE ALL ON SCHEMA webarchiver_control FROM PUBLIC")
            cursor.execute(
                sql.SQL("CREATE SCHEMA {} AUTHORIZATION {}").format(
                    sql.Identifier(project_schema),
                    sql.Identifier(owner),
                )
            )
            project_schema_created = True
            cursor.execute(
                sql.SQL("CREATE TABLE {}.project_rows (value integer NOT NULL)").format(
                    sql.Identifier(project_schema)
                )
            )
            cursor.execute(
                sql.SQL("ALTER TABLE {}.project_rows OWNER TO {}").format(
                    sql.Identifier(project_schema),
                    sql.Identifier(owner),
                )
            )

        urls = {
            role: make_conninfo(admin_url, user=role, password=passwords[role])
            for role in (control, app, data)
        }
        try:
            with psycopg.connect(urls[control]):
                pass
        except psycopg.Error:
            pytest.skip("test PostgreSQL authentication cannot use fresh login roles")
        yield _GateRoles(
            admin_url=admin_url,
            control_url=urls[control],
            app_url=urls[app],
            data_url=urls[data],
            control=control,
            app=app,
            data=data,
            owner=owner,
            project_schema=project_schema,
        )
    finally:
        try:
            with admin.cursor() as cursor:
                for role in reversed(created_roles):
                    cursor.execute(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE usename = %s AND pid <> pg_backend_pid()",
                        (role,),
                    )
                if private_schema_created:
                    cursor.execute("DROP SCHEMA webarchiver_control CASCADE")
                if project_schema_created:
                    cursor.execute(
                        sql.SQL("DROP SCHEMA {} CASCADE").format(
                            sql.Identifier(project_schema)
                        )
                    )
                if app in created_roles and data in created_roles and owner in created_roles:
                    cursor.execute(
                        sql.SQL("REVOKE {} FROM {}, {}").format(
                            sql.Identifier(owner),
                            sql.Identifier(app),
                            sql.Identifier(data),
                        )
                    )
                for role in reversed(created_roles):
                    cursor.execute(
                        sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role))
                    )
                    cursor.execute(
                        sql.SQL("DROP ROLE {}").format(sql.Identifier(role))
                    )
        finally:
            admin.close()


def test_private_latch_bootstrap_poison_and_cross_backend_recovery(
    gate_roles: _GateRoles,
) -> None:
    first = gate_roles.backend()
    bootstrap = first.acquire_bootstrap_exclusive(timeout=2)
    assert bootstrap is not None
    assert bootstrap.latch_epoch == 1
    assert first.latch_snapshot().poisoned is True
    assert bootstrap.recover_latch() == 2
    bootstrap.release()

    shared = gate_roles.backend().try_acquire_shared(GLOBAL_EXECUTION_GATE)
    assert shared is not None
    shared.assert_held()
    shared.release()

    first.poison(ConnectionError("boundary unknown"))
    second = gate_roles.backend()
    assert second.latch_snapshot().poisoned is True
    assert second.try_acquire_shared(GLOBAL_EXECUTION_GATE) is None

    recovery = second.acquire_bootstrap_exclusive(timeout=2)
    assert recovery is not None
    recovered_epoch = recovery.recover_latch()
    recovery.release()
    assert recovered_epoch > 2
    assert first.latch_snapshot().poisoned is False


def test_sqlalchemy_raw_connection_persists_latch_transitions(
    gate_roles: _GateRoles,
) -> None:
    engine = create_engine(
        "postgresql+psycopg://",
        creator=lambda: psycopg.connect(gate_roles.control_url),
        poolclass=NullPool,
    )
    backend = PostgresAdvisoryGateBackend.from_engine(
        engine,
        role_policy=gate_roles.policy,
    )
    observer = gate_roles.backend()
    lease = None
    try:
        lease = backend.acquire_bootstrap_exclusive(timeout=2)
        assert lease is not None
        poisoned = observer.latch_snapshot()
        assert poisoned.poisoned is True
        assert poisoned.epoch == lease.latch_epoch

        recovered_epoch = lease.recover_latch()
        lease.release()
        recovered = observer.latch_snapshot()
        assert recovered.poisoned is False
        assert recovered.epoch == recovered_epoch
        assert recovered.epoch > poisoned.epoch
    finally:
        if lease is not None and not lease.released:
            lease.release()
        engine.dispose()


def test_project_roles_cannot_reach_private_latch_but_keep_project_ddl(
    gate_roles: _GateRoles,
) -> None:
    with psycopg.connect(gate_roles.data_url, autocommit=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                sql.SQL("SET ROLE {}").format(sql.Identifier(gate_roles.owner))
            )
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cursor.execute(
                    "SELECT poisoned FROM webarchiver_control.execution_gate"
                )
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cursor.execute(
                    "UPDATE webarchiver_control.execution_gate "
                    "SET poisoned = false WHERE id = 1"
                )
            cursor.execute(
                sql.SQL("INSERT INTO {}.project_rows (value) VALUES (7)").format(
                    sql.Identifier(gate_roles.project_schema)
                )
            )
            cursor.execute(
                sql.SQL("SELECT value FROM {}.project_rows").format(
                    sql.Identifier(gate_roles.project_schema)
                )
            )
            assert cursor.fetchone() == (7,)

    wrong_backend = PostgresAdvisoryGateBackend(
        lambda: psycopg.connect(gate_roles.app_url),
        role_policy=gate_roles.policy,
    )
    with pytest.raises(GateBackendError):
        wrong_backend.latch_snapshot()
