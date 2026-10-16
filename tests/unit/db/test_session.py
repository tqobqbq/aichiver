import subprocess
import sys

import pytest
from sqlalchemy.orm import Session

from aichiver.db.session import SessionLocal, build_session_factory
from aichiver.db.roles import set_dbapi_owner_role


_POSTGRESQL_URL = (
    "postgresql+psycopg://session-test-user:session-test-password@db.invalid/archive"
)


def test_build_session_factory_uses_explicit_database_url() -> None:
    engine, factory = build_session_factory(_POSTGRESQL_URL)
    db = factory()
    try:
        assert engine.url.render_as_string(hide_password=False) == _POSTGRESQL_URL
        assert engine.dialect.name == "postgresql"
        assert db.get_bind() is engine
        assert isinstance(db, Session)
        assert db.autoflush is False
        assert db.expire_on_commit is False
    finally:
        db.close()
        engine.dispose()


def test_build_session_factory_rejects_malformed_url_without_leaking_input() -> None:
    secret_marker = "malformed-session-url-secret"

    with pytest.raises(ValueError, match="valid SQLAlchemy URL") as raised:
        build_session_factory(f"not a database URL {secret_marker}")

    assert secret_marker not in str(raised.value)


def test_postgres_connections_set_the_configured_common_owner_role() -> None:
    statements: list[str] = []

    class Cursor:
        def execute(self, statement: str) -> None:
            statements.append(statement)

        def close(self) -> None:
            statements.append("closed")

    class Connection:
        autocommit = False

        def cursor(self) -> Cursor:
            assert self.autocommit is True
            return Cursor()

    connection = Connection()
    set_dbapi_owner_role(
        connection,
        None,
        owner_role="aichiver_owner",
    )

    assert statements == ['SET ROLE "aichiver_owner"', "closed"]
    assert connection.autocommit is False


def test_owner_role_connect_hook_restores_autocommit_when_set_role_fails() -> None:
    class Cursor:
        def execute(self, _statement: str) -> None:
            raise RuntimeError("SET ROLE rejected")

        def close(self) -> None:
            pass

    class Connection:
        autocommit = False

        def cursor(self) -> Cursor:
            assert self.autocommit is True
            return Cursor()

    connection = Connection()
    with pytest.raises(RuntimeError, match="SET ROLE rejected"):
        set_dbapi_owner_role(
            connection,
            None,
            owner_role="aichiver_owner",
        )

    assert connection.autocommit is False


def test_default_session_supports_ordinary_transaction_lifecycle() -> None:
    with SessionLocal() as db:
        assert isinstance(db, Session)
        db.commit()
        db.rollback()


def test_importing_database_session_does_not_load_settings_or_create_a_pool() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sqlalchemy; import aichiver.config; "
            "fail = lambda *a, **kw: (_ for _ in ()).throw(AssertionError('eager database setup')); "
            "sqlalchemy.create_engine = fail; "
            "aichiver.config.get_settings = fail; "
            "import aichiver.db.session",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
