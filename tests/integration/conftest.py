from __future__ import annotations

import os
import re
from pathlib import Path
from time import sleep
from uuid import uuid4

os.environ.setdefault("DISABLE_SQLALCHEMY_CEXT_RUNTIME", "1")
os.environ.setdefault(
    "AICHIVER_APPLICATION_DEPLOYMENT_REVISION",
    "aichiver-test-deployment",
)

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from aichiver.db.models import Base
from aichiver.db.schema_status import PROJECT_SECOND_FUNCTION_SQL

_INTEGRATION_ROOT = Path(__file__).resolve().parent
_TEST_DATABASE_RE = re.compile(r"wa_test_[0-9a-f]{32}\Z")


@pytest.fixture()
def clear_codebook_caches() -> None:
    """Isolate process-local codebook state for explicit DB consumers."""
    from aichiver.db import codebooks

    def clear() -> None:
        with codebooks._LOCK:
            for codebook in codebooks._REGISTRY:
                codebook._clear()

    clear()
    try:
        yield
    finally:
        clear()


def _test_postgres_url() -> URL:
    raw_url = os.environ.get("AICHIVER_TEST_POSTGRES_URL", "").strip()
    if not raw_url:
        pytest.fail(
            "set AICHIVER_TEST_POSTGRES_URL for PostgreSQL integration",
            pytrace=False,
        )
    try:
        url = make_url(raw_url)
    except sa.exc.ArgumentError:
        pytest.fail(
            "AICHIVER_TEST_POSTGRES_URL is not a valid database URL",
            pytrace=False,
        )
    return url.set(drivername="postgresql+psycopg")


@pytest.fixture(scope="session")
def postgres_admin_conninfo() -> str:
    """Return the explicit role-test URL in psycopg/libpq form."""

    return _test_postgres_url().set(drivername="postgresql").render_as_string(
        hide_password=False
    )


@pytest.fixture()
def postgres_database_name() -> str:
    """Create one disposable, narrowly named PostgreSQL database per test."""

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
            pytest.fail(
                "isolated PostgreSQL test database is unavailable at "
                f"{display_url} ({type(exc).__name__})",
                pytrace=False,
            )

        yield database_name
    finally:
        try:
            if created:
                with admin_engine.connect().execution_options(
                    isolation_level="AUTOCOMMIT"
                ) as connection:
                    for attempt in range(101):
                        row = (
                            connection.execute(
                                sa.text(
                                    "SELECT pg_catalog.pg_get_userbyid(datdba) AS owner, "
                                    "(SELECT count(*) FROM pg_catalog.pg_stat_activity "
                                    "WHERE datname = :database_name) AS connections "
                                    "FROM pg_catalog.pg_database "
                                    "WHERE datname = :database_name"
                                ),
                                {"database_name": database_name},
                            )
                            .mappings()
                            .one_or_none()
                        )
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
                            connection.execute(sa.text(f"DROP DATABASE {quoted_name}"))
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
            pytest.fail(
                "could not connect to the isolated PostgreSQL test database "
                f"({type(exc).__name__})",
                pytrace=False,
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


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Classify every test physically owned by the integration tree."""

    marker = pytest.mark.integration
    for item in items:
        if Path(str(item.path)).resolve().is_relative_to(_INTEGRATION_ROOT):
            item.add_marker(marker)
