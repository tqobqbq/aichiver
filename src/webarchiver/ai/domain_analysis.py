from __future__ import annotations

from webarchiver.ai.base import AIProvider


def analyze_domain(provider: AIProvider, samples: list[dict]) -> dict:
    return provider.profile(samples=samples)
