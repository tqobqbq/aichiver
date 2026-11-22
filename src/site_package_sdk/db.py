"""Execute SQL in short host-owned transactions.

Statements are SQL text with ``:name`` parameters or serializable SQLAlchemy
statements. Results are materialized before crossing the Pipe: ``execute`` returns
``{"rows": list[dict], "rowcount": int}`` (``rows`` is empty without returned rows),
``scalar`` the first column of the first row or None, ``scalars`` a list of first
column values. No cursor, connection or Session reaches the package; page large
queries in SQL, and pass a list of parameter dicts to ``execute`` for uniform writes.

In normal runtime each SQL call commits before returning. ``transaction()`` (``async
with`` under ``site_package_sdk.aio``) groups related SQL and its progress into one
stage: SQL only, no nesting, HTTP and archive outside. An error rolls back only that
stage; leave the block before continuing. Earlier stages, files and network effects
remain. Never send BEGIN/COMMIT/ROLLBACK or close the host session. Each concurrent
task has its own Session.
Validation rolls back its business transaction; lifecycle prepare commits atomically
with activation, transaction() blocks included. Domain identity registration and HTTP
quota reservations commit independently, like network and file effects, and survive
validation rollback. Register a domain through urls.resolve_apex or the normal URL/HTTP
helpers, never by inserting apex rows in a business transaction. Lifecycle and admission
SDK work stays sequential in the entry task.
"""

from .rpc import expose
from contextlib import contextmanager

execute = expose("db.execute")
scalar = expose("db.scalar")
scalars = expose("db.scalars")


@contextmanager
def transaction():
    """Group SQL using the transaction semantics documented by this module."""
    expose("db.begin")()
    try:
        yield
    except BaseException:
        expose("db.rollback")()
        raise
    else:
        expose("db.commit")()

__all__ = ["execute", "scalar", "scalars", "transaction"]
