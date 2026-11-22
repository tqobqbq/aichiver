from __future__ import annotations

import pytest
from sqlalchemy.orm import Session

from aichiver.db.models import SiteAiPackage


@pytest.fixture
def db(postgres_session: Session):
    postgres_session.add(SiteAiPackage(id=0))
    postgres_session.flush()
    postgres_session.commit()
    yield postgres_session
