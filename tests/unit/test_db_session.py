from webarchiver.db.session import build_session_factory


def test_build_session_factory_uses_explicit_database_url() -> None:
    engine, factory = build_session_factory("sqlite+pysqlite:///:memory:")
    db = factory()
    try:
        assert str(engine.url) == "sqlite+pysqlite:///:memory:"
        assert db.get_bind() is engine
    finally:
        db.close()
        engine.dispose()
