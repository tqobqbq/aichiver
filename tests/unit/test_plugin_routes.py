from __future__ import annotations

from webarchiver.api.routes_plugin import plugin_status


def test_plugin_status_does_not_claim_unimplemented_ingest_queue() -> None:
    status = plugin_status()

    assert status["plugin"] == "ready"
    assert status["stable_capabilities"] == ["human_handoff"]
    assert status["offline_queue_supported"] is False
    assert status["browser_ingest_supported"] is False
