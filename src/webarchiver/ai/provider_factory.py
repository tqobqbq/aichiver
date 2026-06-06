"""Select the LLM provider transport.

``WEBARCHIVER_LLM_BACKEND=cli`` routes structured LLM calls through the on-machine
agent CLI (:class:`webarchiver.ai.cli_provider.CliProvider`); any other value uses
the HTTP Responses provider. Imports are deferred so selecting one backend never
pulls the other's dependencies.
"""

from __future__ import annotations

import os
from typing import Any

CLI_BACKEND = "cli"


def resolve_llm_provider(backend: str | None = None) -> Any:
    chosen = (backend if backend is not None else os.environ.get("WEBARCHIVER_LLM_BACKEND", "")).strip().lower()
    if chosen == CLI_BACKEND:
        from webarchiver.ai.cli_provider import CliProvider

        return CliProvider()
    from webarchiver.ai.providers.claude import ClaudeProvider

    return ClaudeProvider()
