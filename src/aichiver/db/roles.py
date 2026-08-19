from __future__ import annotations

import re
from typing import Any


_ROLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_$]{0,62}\Z")


def validate_database_role_name(value: object) -> str:
    """Return one unambiguous PostgreSQL role identifier."""

    if not isinstance(value, str) or not _ROLE_NAME.fullmatch(value):
        raise ValueError("database owner role must be a simple PostgreSQL identifier")
    return value


def quoted_database_role(value: object) -> str:
    role = validate_database_role_name(value)
    return f'"{role}"'


def set_sqlalchemy_owner_role(connection: Any, owner_role: str) -> None:
    """Make objects created through an application connection share one owner."""

    if connection.dialect.name != "postgresql":
        raise RuntimeError("database owner role setup requires PostgreSQL")
    connection.exec_driver_sql(f"SET ROLE {quoted_database_role(owner_role)}")


def set_dbapi_owner_role(
    dbapi_connection: Any,
    _connection_record: Any,
    *,
    owner_role: str,
) -> None:
    previous_autocommit = getattr(dbapi_connection, "autocommit", None)
    if previous_autocommit is not False:
        raise RuntimeError(
            "PostgreSQL application connections must start with autocommit disabled"
        )
    dbapi_connection.autocommit = True
    try:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute(f"SET ROLE {quoted_database_role(owner_role)}")
        finally:
            cursor.close()
    finally:
        dbapi_connection.autocommit = previous_autocommit


__all__ = [
    "quoted_database_role",
    "set_dbapi_owner_role",
    "set_sqlalchemy_owner_role",
    "validate_database_role_name",
]
