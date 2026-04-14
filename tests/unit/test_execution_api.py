from webarchiver.api.routes_executions import recent_executions


def test_recent_executions_route_exists() -> None:
    assert callable(recent_executions)
