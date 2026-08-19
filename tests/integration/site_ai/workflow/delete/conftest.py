from __future__ import annotations

import pytest

from aichiver.db.models import SiteAiPackage


def _seed_default_package(maker) -> None:
    with maker.begin() as db:
        db.add(SiteAiPackage(id=0, is_active=True))


@pytest.fixture
def database(postgres_session_factory):
    _seed_default_package(postgres_session_factory)
    yield postgres_session_factory


@pytest.fixture
def concurrent_database(postgres_session_factory):
    _seed_default_package(postgres_session_factory)
    yield postgres_session_factory
