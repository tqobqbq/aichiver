"""Awaitable views of the same SDK functions and their host implementations.

Use ``from site_package_sdk.aio import http, db`` in coroutine entrypoints.
Each asyncio task gets its own host transaction context on its first SDK call.
"""

from contextlib import asynccontextmanager
from importlib import import_module
from types import SimpleNamespace

from .auth import _ensure_login_async
from .rpc import RemoteFunction, expose


def _module(name):
    module = import_module(f"site_package_sdk.{name}")
    return SimpleNamespace(**{
        key: value.aio for key, value in vars(module).items()
        if not key.startswith("_") and isinstance(value, RemoteFunction)
    })


db = _module("db")
http = _module("http")
browser = _module("browser")
archive = _module("archive")
auth = _module("auth")
auth.ensure_login = _ensure_login_async
urls = _module("urls")
learning = _module("learning")
periodic = _module("periodic")
packages = _module("packages")
url_blacklist = _module("url_blacklist")
learning.status_lineage = expose("learning.status_lineage").aio


@asynccontextmanager
async def _transaction():
    await expose("db.begin").aio()
    try:
        yield
    except BaseException:
        await expose("db.rollback").aio()
        raise
    else:
        await expose("db.commit").aio()


db.transaction = _transaction

__all__ = ["archive", "auth", "browser", "db", "http", "learning", "packages", "periodic", "url_blacklist", "urls"]
