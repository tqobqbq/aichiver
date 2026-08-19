from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _successful_stdio_probe(monkeypatch) -> None:
    def probe(**kwargs):
        return {
            "profile": "aichiver-site-ai-mcp-stdio-probe-v1",
            "status": "ok",
            "uses_real_llm": False,
            "transport": "stdio",
            "runtime_source": {
                "pinned": kwargs.get("runtime_source_root") is not None,
                "sha256": kwargs.get("runtime_source_sha256"),
            },
            "surface": {
                "status": "ok",
                "initialized": True,
                "exact_surface": True,
            },
        }

    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.mcp.probe_mcp_stdio",
        probe,
    )
