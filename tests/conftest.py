from __future__ import annotations

import os


os.environ.setdefault("DISABLE_SQLALCHEMY_CEXT_RUNTIME", "1")

import pytest


@pytest.fixture(autouse=True)
def _clear_process_caches():
    """Each test gets a fresh DB; process-wide cached ids must not leak across."""
    from webarchiver.candidate_discovery.frontier_gate import clear_apex_resolution_cache
    from webarchiver.capture.escalation.proxy_pool import clear_proxy_endpoint_cache
    from webarchiver.capture.politeness import configure_apex_throttle, reset_apex_throttle
    from webarchiver.db.codebooks import clear_codebook_caches

    def clear_all():
        from webarchiver.application.frontier_feedback import CONTENT_SIGNATURE_WINDOW

        clear_codebook_caches()
        clear_apex_resolution_cache()
        clear_proxy_endpoint_cache()
        CONTENT_SIGNATURE_WINDOW.clear()

    clear_all()
    # No politeness pauses inside unit tests; politeness behavior itself is
    # tested with explicit ApexThrottle instances and fake clocks.
    configure_apex_throttle(min_interval_seconds=0.0)
    yield
    clear_all()
    reset_apex_throttle()
