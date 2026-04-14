import webarchiver.api.deps as deps


def test_db_session_dependency_exists() -> None:
    assert callable(deps.db_session)


def test_workspace_and_bearer_helpers_are_removed() -> None:
    assert not hasattr(deps, "require_workspace_id")
    assert not hasattr(deps, "optional_bearer_token")
