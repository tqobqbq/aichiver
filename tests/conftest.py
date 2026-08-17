from __future__ import annotations

import os
import re
from time import sleep
from uuid import uuid4


os.environ.setdefault("DISABLE_SQLALCHEMY_CEXT_RUNTIME", "1")

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from webarchiver.db.models import Base
from webarchiver.db.schema_status import PROJECT_SECOND_FUNCTION_SQL


_DEFAULT_TEST_POSTGRES_URL = (
    "postgresql+psycopg://webarchiver:webarchiver@localhost:5432/webarchiver"
)
_TEST_DATABASE_RE = re.compile(r"wa_test_[0-9a-f]{32}\Z")


def _test_postgres_url() -> URL:
    raw_url = (
        os.environ.get("WEBARCHIVER_TEST_DATABASE_URL", "").strip()
        or os.environ.get("WEBARCHIVER_TEST_POSTGRES_URL", "").strip()
        or _DEFAULT_TEST_POSTGRES_URL
    )
    try:
        url = make_url(raw_url)
    except sa.exc.ArgumentError:
        pytest.fail(
            "PostgreSQL test database URL is invalid; set "
            "WEBARCHIVER_TEST_DATABASE_URL",
            pytrace=False,
        )
    if url.get_backend_name() != "postgresql":
        pytest.fail(
            "PostgreSQL tests require a PostgreSQL URL in "
            "WEBARCHIVER_TEST_DATABASE_URL",
            pytrace=False,
        )
    return url.set(drivername="postgresql+psycopg")


@pytest.fixture()
def postgres_database_name() -> str:
    """Create one disposable, narrowly named PostgreSQL database per test.

    A separate database is required because some production SQL intentionally
    qualifies relations with ``public``.  Tests therefore never redirect or
    rebuild the ``public`` schema of the configured administrative database.
    """

    database_name = f"wa_test_{uuid4().hex}"
    if _TEST_DATABASE_RE.fullmatch(database_name) is None:  # pragma: no cover
        raise AssertionError("generated PostgreSQL test database name is unsafe")

    url = _test_postgres_url()
    admin_engine = sa.create_engine(url, future=True, poolclass=NullPool)
    display_url = url.render_as_string(hide_password=True)
    created = False
    database_owner: str | None = None
    try:
        try:
            with admin_engine.connect().execution_options(
                isolation_level="AUTOCOMMIT"
            ) as connection:
                database_owner = connection.scalar(sa.text("SELECT current_user"))
                existing = connection.scalar(
                    sa.text(
                        "SELECT 1 FROM pg_catalog.pg_database "
                        "WHERE datname = :database_name"
                    ),
                    {"database_name": database_name},
                )
                if existing is not None:  # pragma: no cover - UUID collision
                    raise AssertionError(
                        "generated PostgreSQL test database already exists"
                    )
                quoted_name = connection.dialect.identifier_preparer.quote(
                    database_name
                )
                connection.execute(sa.text(f"CREATE DATABASE {quoted_name}"))
                created = True
                actual_owner = connection.scalar(
                    sa.text(
                        "SELECT pg_catalog.pg_get_userbyid(datdba) "
                        "FROM pg_catalog.pg_database "
                        "WHERE datname = :database_name"
                    ),
                    {"database_name": database_name},
                )
                if actual_owner != database_owner:
                    raise AssertionError(
                        "isolated PostgreSQL test database has an unexpected owner"
                    )
        except SQLAlchemyError as exc:
            pytest.skip(
                "isolated PostgreSQL test database is unavailable at "
                f"{display_url} ({type(exc).__name__})"
            )

        yield database_name
    finally:
        try:
            if created:
                with admin_engine.connect().execution_options(
                    isolation_level="AUTOCOMMIT"
                ) as connection:
                    for attempt in range(101):
                        row = connection.execute(
                            sa.text(
                                "SELECT pg_catalog.pg_get_userbyid(datdba) AS owner, "
                                "(SELECT count(*) FROM pg_catalog.pg_stat_activity "
                                "WHERE datname = :database_name) AS connections "
                                "FROM pg_catalog.pg_database "
                                "WHERE datname = :database_name"
                            ),
                            {"database_name": database_name},
                        ).mappings().one_or_none()
                        if row is None:
                            break
                        if _TEST_DATABASE_RE.fullmatch(database_name) is None:
                            raise AssertionError(
                                "refusing to drop an unsafe PostgreSQL test database"
                            )
                        if row["owner"] != database_owner:
                            raise AssertionError(
                                "refusing to drop a PostgreSQL database whose "
                                "owner changed"
                            )
                        if int(row["connections"]) == 0:
                            quoted_name = (
                                connection.dialect.identifier_preparer.quote(
                                    database_name
                                )
                            )
                            connection.execute(
                                sa.text(f"DROP DATABASE {quoted_name}")
                            )
                            break
                        if attempt == 100:
                            raise RuntimeError(
                                "refusing to force-drop an isolated PostgreSQL "
                                "test database with active connections"
                            )
                        sleep(0.05)
        finally:
            admin_engine.dispose()


@pytest.fixture()
def postgres_engine(postgres_database_name: str) -> sa.Engine:
    """Return an engine connected only to one isolated test database."""

    engine = sa.create_engine(
        _test_postgres_url().set(database=postgres_database_name),
        future=True,
        poolclass=NullPool,
    )
    try:
        try:
            with engine.connect() as connection:
                current_database = connection.scalar(
                    sa.text("SELECT current_database()")
                )
        except SQLAlchemyError as exc:
            pytest.skip(
                "could not connect to the isolated PostgreSQL test database "
                f"({type(exc).__name__})"
            )
        if current_database != postgres_database_name:
            raise AssertionError(
                "PostgreSQL test connection escaped its isolated database"
            )
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def postgres_database_engine(postgres_engine: sa.Engine) -> sa.Engine:
    with postgres_engine.begin() as connection:
        connection.execute(sa.text(PROJECT_SECOND_FUNCTION_SQL))
    Base.metadata.create_all(postgres_engine)
    return postgres_engine


@pytest.fixture()
def postgres_session_factory(
    postgres_database_engine: sa.Engine,
) -> sessionmaker[Session]:
    return sessionmaker(
        bind=postgres_database_engine,
        autoflush=False,
        expire_on_commit=False,
        future=True,
    )


@pytest.fixture()
def postgres_session(postgres_session_factory: sessionmaker[Session]):
    with postgres_session_factory() as db:
        yield db


@pytest.fixture(autouse=True)
def _clear_process_caches():
    """Each test gets a fresh DB; process-wide cached ids must not leak across."""
    from webarchiver.capture.escalation import proxy_pool
    from webarchiver.capture.contracts import RateLimitDecision
    from webarchiver.capture import politeness
    from webarchiver.db import codebooks

    class _AllowAllThrottle:
        def reserve(self, apex_id, windows=None, *, cost=1, **_kwargs):
            return RateLimitDecision(
                apex_id=apex_id,
                allowed=True,
                reserved=True,
                retry_after_seconds=0.0,
                cost=cost,
            )

        def status(self):
            return {"source": "test_allow_all"}

    def clear_all():
        with codebooks._LOCK:
            for codebook in codebooks._REGISTRY:
                codebook._clear()
        with proxy_pool._LOCK:
            proxy_pool._CACHE.clear()
            proxy_pool._CACHE_EXPIRES_AT = 0.0

    clear_all()
    # No rate-limit denials inside unrelated unit tests; limiter behavior itself
    # is tested with explicit fixed windows and fake clocks.
    with politeness._THROTTLE_LOCK:
        politeness._THROTTLE = _AllowAllThrottle()
    yield
    clear_all()
    with politeness._THROTTLE_LOCK:
        politeness._THROTTLE = None
