"""AI site-crawler generation mainline.

This package keeps the per-site AI crawler lifecycle separate from the core
archive, frontier, and route-package runtime. Core services call into it only
through small orchestration hooks.
"""

from webarchiver.site_ai.policy import ApexGenerationSignal, GenerationTriggerPolicy
from webarchiver.site_ai.service import SiteAiCrawlerGenerationService

__all__ = [
    "ApexGenerationSignal",
    "GenerationTriggerPolicy",
    "SiteAiCrawlerGenerationService",
]
