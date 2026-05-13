from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

from webarchiver.settings import Settings


@dataclass(frozen=True)
class TopicProfile:
    canonical_name: str
    aliases: tuple[str, ...]
    transliterations: tuple[str, ...]
    negative_terms: tuple[str, ...]
    seed_urls: tuple[str, ...]
    approved_terms: tuple[str, ...]


def _strip_strings(values: list[str]) -> tuple[str, ...]:
    return tuple(value.strip() for value in values)


def load_topic_profile(settings: Settings) -> TopicProfile:
    payload = json.loads(Path(settings.topic_profile_path).read_text(encoding="utf-8"))
    seed_urls = tuple(value for value in _strip_strings(payload["seed_urls"]) if value)
    if not seed_urls:
        raise ValueError("seed_urls must not be empty")

    return TopicProfile(
        canonical_name=payload["canonical_name"].strip(),
        aliases=_strip_strings(payload["aliases"]),
        transliterations=_strip_strings(payload["transliterations"]),
        negative_terms=_strip_strings(payload["negative_terms"]),
        seed_urls=seed_urls,
        approved_terms=_strip_strings(payload["approved_terms"]),
    )
