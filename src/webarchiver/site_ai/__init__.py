"""AI site-crawler generation mainline.

This package keeps the per-site AI crawler lifecycle separate from the core
archive, frontier, and route-package runtime. Core services call into it only
through small orchestration hooks.
"""

from __future__ import annotations

import os

from webarchiver.runtime_safety import disable_sqlalchemy_cext_runtime


# ``python -m webarchiver.site_ai.mcp_server`` executes this package before the
# MCP module.  Protect that import boundary before ``service`` reaches SQLAlchemy.
disable_sqlalchemy_cext_runtime(os.environ)

from webarchiver.site_ai.policy import ApexGenerationSignal, GenerationTriggerPolicy
from webarchiver.site_ai.service import SiteAiCrawlerGenerationService

__all__ = [
    "ApexGenerationSignal",
    "GenerationTriggerPolicy",
    "SiteAiCrawlerGenerationService",
]
