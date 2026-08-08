"""Canonical, single-primary PostgreSQL target validation."""

from __future__ import annotations

from sqlalchemy.engine import make_url


def canonical_postgres_target(value: str) -> tuple[str, ...]:
    """Return one unambiguous server/database target without credentials."""

    try:
        from psycopg.conninfo import conninfo_to_dict

        url = make_url(value)
        if url.get_backend_name() != "postgresql":
            raise ValueError
        conninfo = url.set(drivername="postgresql").render_as_string(
            hide_password=False
        )
        parsed = conninfo_to_dict(conninfo)
        host = parsed.get("host") or ""
        hostaddr = parsed.get("hostaddr") or ""
        port = parsed.get("port") or "5432"
        database = parsed.get("dbname") or parsed.get("user") or ""
        target = parsed.get("target_session_attrs")
        if (
            not database
            or any("," in item for item in (host, hostaddr, port))
            or parsed.get("service")
            or parsed.get("servicefile")
            or (parsed.get("load_balance_hosts") or "disable") != "disable"
            or target not in {None, "read-write", "primary"}
        ):
            raise ValueError
        return host, hostaddr, port, database, "read-write"
    except BaseException:
        raise ValueError(
            "PostgreSQL target must name one writable server and database"
        ) from None


def require_same_postgres_target(*values: str) -> tuple[str, ...]:
    if not values:
        raise ValueError("at least one PostgreSQL target is required")
    targets = tuple(canonical_postgres_target(value) for value in values)
    if len(set(targets)) != 1:
        raise ValueError("PostgreSQL roles target different databases")
    return targets[0]


__all__ = ["canonical_postgres_target", "require_same_postgres_target"]
