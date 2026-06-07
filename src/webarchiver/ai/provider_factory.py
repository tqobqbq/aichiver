"""Select the LLM provider transport.

The on-machine agent CLI (:class:`webarchiver.ai.cli_provider.CliProvider`, codex or
Claude Code per ``WEBARCHIVER_LLM_CLI_PROVIDER``) is the **default**. Set
``WEBARCHIVER_LLM_BACKEND=http`` (or ``responses``) to opt into the HTTP Responses
provider instead. Imports are deferred so selecting one backend never pulls the
other's dependencies.
"""

from __future__ import annotations

import os
from typing import Any

CLI_BACKEND = "cli"
HTTP_BACKENDS = frozenset({"http", "responses", "claude_http"})


def resolve_llm_provider(backend: str | None = None) -> Any:
    chosen = (backend if backend is not None else os.environ.get("WEBARCHIVER_LLM_BACKEND", "")).strip().lower()
    if chosen in HTTP_BACKENDS:
        from webarchiver.ai.providers.claude import ClaudeProvider

        return ClaudeProvider()
    from webarchiver.ai.cli_provider import CliProvider

    return CliProvider()
