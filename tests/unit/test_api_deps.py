import webarchiver.api.deps as deps


def test_db_session_dependency_exists() -> None:
    assert callable(deps.db_session)
