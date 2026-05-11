from __future__ import annotations

from webarchiver.ai.base import AIProvider


def generate_script(provider: AIProvider, analysis: dict, samples: list[dict]) -> dict:
    return provider.generate(profile=analysis, samples=samples)


generate_extractor = generate_script
