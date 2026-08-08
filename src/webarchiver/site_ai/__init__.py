"""Site-AI package authoring, review, publication, and execution."""

from __future__ import annotations

import os
from webarchiver.runtime_safety import disable_sqlalchemy_cext_runtime


# ``python -m webarchiver.site_ai.mcp_server`` executes this package first.
# Protect that import boundary before any MCP dependency reaches SQLAlchemy.
disable_sqlalchemy_cext_runtime(os.environ)

__all__: list[str] = []
