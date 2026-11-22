from __future__ import annotations

import pytest

from sqlalchemy.orm import Session


@pytest.fixture()
def direct_adapter_session(postgres_session: Session) -> Session:
    return postgres_session
