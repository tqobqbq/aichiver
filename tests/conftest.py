from __future__ import annotations

import os


os.environ.setdefault("DISABLE_SQLALCHEMY_CEXT_RUNTIME", "1")

import pytest


@pytest.fixture(autouse=True)
def _clear_codebook_caches():
    """Each test gets a fresh DB; process-wide codebook ids must not leak across."""
    from webarchiver.db.codebooks import clear_codebook_caches

    clear_codebook_caches()
    yield
    clear_codebook_caches()
