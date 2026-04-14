from __future__ import annotations

from webarchiver.ai.base import AIProvider


def generate_extractor(provider: AIProvider, analysis: dict, samples: list[dict]) -> dict:
    return provider.generate(profile=analysis, samples=samples)
