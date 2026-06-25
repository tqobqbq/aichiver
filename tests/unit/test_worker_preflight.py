from __future__ import annotations

from webarchiver.application.worker_preflight import build_worker_preflight
from webarchiver.settings import Settings


def test_worker_preflight_reports_disabled_isolation_without_db_probe() -> None:
    result = build_worker_preflight(settings=Settings(enable_trial_db_role_isolation=False))

    assert result["status"] == "disabled"
    assert result["checks"]["trial_db_role_isolation_enabled"] is False
    assert result["reasons"] == ["trial DB role isolation is disabled"]


def test_worker_preflight_redacts_trial_database_url() -> None:
    settings = Settings(
        enable_trial_db_role_isolation=True,
        trial_database_url="postgresql+psycopg://trial:secret@localhost/webarchiver",
        trial_db_role_name="site_ai_trial",
    )

    result = build_worker_preflight(settings=settings, check_db=False)

    assert result["status"] == "ready"
    assert result["trial_database_url"] == "postgresql+psycopg://trial:***@localhost/webarchiver"
    assert "secret" not in str(result)


def test_worker_preflight_probes_postgres_schema_create_drop_permissions() -> None:
    fake_engine = _FakeEngine()
    settings = Settings(
        enable_trial_db_role_isolation=True,
        trial_database_url="postgresql+psycopg://trial:secret@localhost/webarchiver",
    )

    result = build_worker_preflight(
        settings=settings,
        check_db=True,
        engine_factory=lambda *_args, **_kwargs: fake_engine,
    )

    assert result["status"] == "ready"
    assert result["database"]["current_user"] == "trial_user"
    assert any(statement.startswith("CREATE SCHEMA webarchiver_preflight_") for statement in fake_engine.statements)
    assert any(statement.startswith("DROP SCHEMA webarchiver_preflight_") for statement in fake_engine.statements)
    assert fake_engine.disposed is True


class _FakeDialect:
    name = "postgresql"


class _FakeScalar:
    def scalar(self):
        return "trial_user"


class _FakeConnection:
    def __init__(self, statements: list[str]) -> None:
        self.statements = statements

    def execute(self, statement):
        text = str(statement)
        self.statements.append(text)
        return _FakeScalar()


class _FakeBegin:
    def __init__(self, connection: _FakeConnection) -> None:
        self.connection = connection

    def __enter__(self):
        return self.connection

    def __exit__(self, exc_type, exc, tb):
        return None


class _FakeEngine:
    dialect = _FakeDialect()

    def __init__(self) -> None:
        self.statements: list[str] = []
        self.disposed = False

    def begin(self):
        return _FakeBegin(_FakeConnection(self.statements))

    def dispose(self) -> None:
        self.disposed = True
