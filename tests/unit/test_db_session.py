from pathlib import Path

from webarchiver.db.session import TrialAwareSession, build_session_factory


def test_build_session_factory_uses_explicit_database_url() -> None:
    engine, factory = build_session_factory("sqlite+pysqlite:///:memory:")
    db = factory()
    try:
        assert str(engine.url) == "sqlite+pysqlite:///:memory:"
        assert db.get_bind() is engine
        assert isinstance(db, TrialAwareSession)
        assert db.autoflush is False
        if hasattr(db, "expire_on_commit"):
            assert db.expire_on_commit is False
    finally:
        db.close()
        engine.dispose()


def test_build_session_factory_enables_sqlite_foreign_keys_on_every_connection(tmp_path: Path) -> None:
    engine, _factory = build_session_factory(f"sqlite+pysqlite:///{tmp_path / 'foreign-keys.sqlite'}")
    first = engine.connect()
    second = engine.connect()
    try:
        assert first.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert second.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
    finally:
        second.close()
        first.close()
        engine.dispose()
