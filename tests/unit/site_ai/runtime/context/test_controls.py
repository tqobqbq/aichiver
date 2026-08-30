from __future__ import annotations

from sqlalchemy.orm import Session

import aichiver.site_ai.runtime.context.controls as direct_controls


def test_database_clock_uses_the_postgresql_project_clock() -> None:
    class RecordingSession(Session):
        def __init__(self) -> None:
            super().__init__()
            self.statement = ""

        def scalar(self, statement, params=None, **kwargs):
            del params, kwargs
            self.statement = str(statement)
            return 123

    session = RecordingSession()
    assert direct_controls._database_now(session) == 123
    assert session.statement == (
        "SELECT public.aichiver_project_second(CURRENT_TIMESTAMP)"
    )
