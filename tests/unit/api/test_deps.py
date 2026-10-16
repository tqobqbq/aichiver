from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from aichiver.api.deps import app_resources, db_session


def test_request_uses_and_closes_its_owners_session_without_a_global_gate() -> None:
    events: list[str] = []
    session = object()

    @contextmanager
    def sessions():
        events.append("open")
        try:
            yield session
        finally:
            events.append("close")

    resources = SimpleNamespace(session_factory=sessions)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(resources=resources)))
    assert app_resources(request) is resources
    dependency = db_session(request)
    assert next(dependency) is session
    events.append("endpoint")
    dependency.close()
    assert events == ["open", "endpoint", "close"]


def test_unstarted_application_has_no_database_or_runtime_side_effects() -> None:
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(resources=None)))
    with pytest.raises(HTTPException) as captured:
        next(db_session(request))
    assert captured.value.status_code == 503
