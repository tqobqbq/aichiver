from webarchiver.api.routes_executions import execution_trace


def test_execution_trace_route_exists() -> None:
    assert callable(execution_trace)
