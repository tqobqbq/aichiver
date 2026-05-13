from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

from webarchiver.paths import project_root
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
    return tuple(value.strip() for value in values if value.strip())


def _resolve_topic_profile_path(settings: Settings) -> Path:
    topic_profile_path = Path(settings.topic_profile_path)
    if topic_profile_path.is_absolute():
        return topic_profile_path
    return project_root() / topic_profile_path


def load_topic_profile(settings: Settings) -> TopicProfile:
    payload = json.loads(_resolve_topic_profile_path(settings).read_text(encoding="utf-8"))
    seed_urls = _strip_strings(payload["seed_urls"])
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
