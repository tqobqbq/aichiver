"""Default Site-AI package.

Package ``0`` deliberately has no site-specific behaviour.  It is maintained
with the application source and is never published through the Site-AI
workflow.
"""

from __future__ import annotations

from typing import Any


def run(ctx: Any, request: Any) -> None:
    del ctx, request
    return None
