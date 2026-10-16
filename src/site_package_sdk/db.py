"""Execute SQL in the current call's host-owned root transaction.

Query results are materialized before crossing the Pipe; no live cursor or
database connection is transferred to a package process.

``execute(statement, parameters=None)`` returns an ordinary dictionary:
``{"rows": list[dict], "rowcount": int}``. Each row maps column names to values;
statements without returned rows produce an empty list. ``scalar`` returns the
first column of the first row (or ``None``); ``scalars`` returns a list of first
column values. SQL strings and serializable SQLAlchemy statements are accepted.
"""

from .rpc import expose

execute = expose("db.execute")
scalar = expose("db.scalar")
scalars = expose("db.scalars")

__all__ = ["execute", "scalar", "scalars"]
