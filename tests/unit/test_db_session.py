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
