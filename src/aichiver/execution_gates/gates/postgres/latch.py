"""Durable fail-closed PostgreSQL execution latch."""

from __future__ import annotations

from aichiver.execution_gates.gates.contracts import GateBackendError
from aichiver.execution_gates.gates.postgres.connection import execute, one
from aichiver.execution_gates.gates.postgres.models import (
    ControlPlaneRolePolicy,
    ExecutionLatchSnapshot,
)


CONTROL_SCHEMA = "aichiver_control"
LATCH_RELATION = f"{CONTROL_SCHEMA}.execution_gate"


def positive_epoch(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise GateBackendError("durable execution latch epoch is invalid")
    return value


def assert_control_plane(
    connection: object,
    *,
    role_policy: ControlPlaneRolePolicy | None,
    require_table: bool,
) -> None:
    try:
        owner = one(
            connection,
            "SELECT session_user, current_user, "
            "NOT r.rolsuper AND NOT r.rolcreatedb AND NOT r.rolcreaterole "
            "AND NOT r.rolreplication AND NOT r.rolbypassrls, "
            "n.nspowner = r.oid, "
            "NOT EXISTS ("
            "SELECT 1 FROM aclexplode(COALESCE("
            "n.nspacl, acldefault('n', n.nspowner))) acl "
            "WHERE acl.grantee <> n.nspowner), "
            "NOT EXISTS ("
            "SELECT 1 FROM pg_roles inherited "
            "WHERE inherited.oid <> r.oid "
            "AND pg_has_role(r.oid, inherited.oid, 'MEMBER') "
            "AND NOT ("
            "pg_has_role('pg_monitor', inherited.oid, 'MEMBER') "
            "OR pg_has_role('pg_signal_backend', inherited.oid, 'MEMBER') "
            "OR (%s AND inherited.rolname = 'pg_database_owner'))) "
            "FROM pg_namespace n JOIN pg_roles r ON r.rolname = current_user "
            "WHERE n.nspname = %s",
            (
                role_policy is not None and not role_policy.denied_roles,
                CONTROL_SCHEMA,
            ),
        )
    except GateBackendError:
        raise
    except BaseException as exc:
        raise GateBackendError("private control schema proof is unavailable") from exc
    if (
        owner is None
        or len(owner) != 6
        or not isinstance(owner[0], str)
        or (owner[0] != owner[1] and (role_policy is None or role_policy.denied_roles))
        or owner[2:] != (True, True, True, True)
    ):
        raise GateBackendError("private control schema ownership is invalid")
    if role_policy is not None:
        if owner[0] != role_policy.owner_role and owner[1] != role_policy.owner_role:
            raise GateBackendError("private control schema owner role is unexpected")
        if role_policy.denied_roles:
            denied = one(
                connection,
                "SELECT count(*) = %s, COALESCE(bool_and("
                "NOT denied.rolsuper "
                "AND NOT pg_has_role(denied.oid, owner.oid, 'MEMBER') "
                "AND NOT pg_has_role(owner.oid, denied.oid, 'MEMBER')), false) "
                "FROM pg_roles owner CROSS JOIN pg_roles denied "
                "WHERE owner.rolname = current_user "
                "AND denied.rolname = ANY(%s)",
                (len(role_policy.denied_roles), list(role_policy.denied_roles)),
            )
            if denied != (True, True):
                raise GateBackendError(
                    "a project execution role can bypass the private control plane"
                )
    if not require_table:
        return
    table = one(
        connection,
        "SELECT c.relkind = 'r', c.relowner = r.oid, "
        "NOT EXISTS ("
        "SELECT 1 FROM aclexplode(COALESCE("
        "c.relacl, acldefault('r', c.relowner))) acl "
        "WHERE acl.grantee <> c.relowner) "
        "FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_roles r ON r.rolname = current_user "
        "WHERE n.nspname = %s AND c.relname = 'execution_gate'",
        (CONTROL_SCHEMA,),
    )
    if table != (True, True, True):
        raise GateBackendError("private execution latch ownership is invalid")


def read_latch(
    connection: object,
    *,
    role_policy: ControlPlaneRolePolicy | None = None,
) -> ExecutionLatchSnapshot:
    try:
        row = one(
            connection,
            f"SELECT id, poisoned, epoch, session_user, current_user "
            f"FROM {LATCH_RELATION} ORDER BY id",
            (),
        )
    except GateBackendError:
        raise
    except BaseException as exc:
        raise GateBackendError("durable execution latch is unreadable") from exc
    if row is None:
        raise GateBackendError("durable execution latch row is missing")
    if len(row) != 5 or row[0] != 1 or isinstance(row[0], bool):
        raise GateBackendError("durable execution latch row is malformed")
    if (
        not isinstance(row[3], str)
        or (row[3] != row[4] and (role_policy is None or role_policy.denied_roles))
        or (
            role_policy is not None
            and (row[4] if not role_policy.denied_roles else row[3])
            != role_policy.owner_role
        )
    ):
        raise GateBackendError("execution latch control identity is invalid")
    poisoned = row[1]
    if not isinstance(poisoned, bool):
        raise GateBackendError("durable execution latch poison state is invalid")
    return ExecutionLatchSnapshot(poisoned, positive_epoch(row[2]))


def initialize_latch(
    connection: object,
    *,
    role_policy: ControlPlaneRolePolicy | None = None,
) -> ExecutionLatchSnapshot:
    """Create the private singleton and close it for explicit maintenance."""

    try:
        assert_control_plane(
            connection,
            role_policy=role_policy,
            require_table=False,
        )
        execute(
            connection,
            f"CREATE TABLE IF NOT EXISTS {LATCH_RELATION} ("
            "id smallint PRIMARY KEY CHECK (id = 1), "
            "poisoned boolean NOT NULL, "
            "epoch bigint NOT NULL CHECK (epoch > 0))",
            (),
        )
        execute(
            connection,
            f"REVOKE ALL ON TABLE {LATCH_RELATION} FROM PUBLIC",
            (),
        )
        assert_control_plane(
            connection,
            role_policy=role_policy,
            require_table=True,
        )
        row = one(
            connection,
            f"INSERT INTO {LATCH_RELATION} AS latch (id, poisoned, epoch) "
            "VALUES (1, true, 1) "
            "ON CONFLICT (id) DO UPDATE SET "
            "epoch = CASE WHEN latch.poisoned THEN latch.epoch "
            "ELSE latch.epoch + 1 END, poisoned = true "
            "RETURNING id, poisoned, epoch",
            (),
        )
    except GateBackendError:
        raise
    except BaseException as exc:
        raise GateBackendError(
            "private execution latch could not be initialized"
        ) from exc
    if row is None or len(row) != 3:
        raise GateBackendError("private execution latch initialization was not applied")
    snapshot = read_latch(connection, role_policy=role_policy)
    if not snapshot.poisoned or snapshot.epoch != positive_epoch(row[2]):
        raise GateBackendError("private execution latch initialization was not proved")
    return snapshot


def recover_latch(
    connection: object,
    *,
    expected_epoch: int,
    role_policy: ControlPlaneRolePolicy | None,
) -> int:
    """CAS the bootstrap latch open after external effects were proved gone."""

    epoch = positive_epoch(expected_epoch)
    assert_control_plane(
        connection,
        role_policy=role_policy,
        require_table=True,
    )
    try:
        row = one(
            connection,
            f"UPDATE {LATCH_RELATION} "
            "SET poisoned = false, epoch = epoch + 1 "
            "WHERE id = 1 AND poisoned AND epoch = %s "
            "RETURNING id, poisoned, epoch",
            (epoch,),
        )
    except GateBackendError:
        raise
    except BaseException as exc:
        raise GateBackendError("durable execution latch recovery is uncertain") from exc
    if (
        row is None
        or len(row) != 3
        or row[0] != 1
        or isinstance(row[0], bool)
        or row[1] is not False
    ):
        raise GateBackendError("durable execution latch recovery CAS was rejected")
    recovered_epoch = positive_epoch(row[2])
    snapshot = read_latch(connection, role_policy=role_policy)
    if snapshot.poisoned or snapshot.epoch != recovered_epoch:
        raise GateBackendError("durable execution latch recovery was not proved")
    assert_control_plane(
        connection,
        role_policy=role_policy,
        require_table=True,
    )
    return recovered_epoch


__all__ = [
    "LATCH_RELATION",
    "initialize_latch",
    "positive_epoch",
    "read_latch",
    "recover_latch",
]
