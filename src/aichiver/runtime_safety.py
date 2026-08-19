"""Small, dependency-free guards for fragile optional native runtimes."""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping


SQLALCHEMY_CEXT_RUNTIME_ENV = "DISABLE_SQLALCHEMY_CEXT_RUNTIME"
SQLALCHEMY_CEXT_RUNTIME_DISABLED = "1"


def disable_sqlalchemy_cext_runtime(env: MutableMapping[str, str]) -> None:
    """Force SQLAlchemy to select its Python runtime before it is imported."""
    env[SQLALCHEMY_CEXT_RUNTIME_ENV] = SQLALCHEMY_CEXT_RUNTIME_DISABLED


def sqlalchemy_cext_disabled_env(
    env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return an environment copy that forces SQLAlchemy's Python runtime."""
    protected = dict(env or {})
    disable_sqlalchemy_cext_runtime(protected)
    return protected
