from __future__ import annotations

from webarchiver.site_ai.base import AIProvider


def analyze_domain(provider: AIProvider, samples: list[dict]) -> dict:
    return provider.profile(samples=samples)
