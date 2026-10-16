from __future__ import annotations

from sqlalchemy.orm import Session

import aichiver.packages.context.controls as direct_controls
from aichiver.time import decode_project_second


def test_plan_clock_uses_the_postgresql_project_clock() -> None:
    class RecordingSession(Session):
        def __init__(self) -> None:
            super().__init__()
            self.statement = ""

        def scalar(self, statement, params=None, **kwargs):
            del params, kwargs
            self.statement = str(statement)
            return 123

    session = RecordingSession()

    assert direct_controls._now(session) == decode_project_second(123)
    assert "public.aichiver_project_second(clock_timestamp())" in session.statement
