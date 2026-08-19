"""Active topic profile loading and value objects."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from aichiver.settings import Settings


@dataclass(frozen=True)
class TopicSeedUrl:
    url: str
    source: str | None = None
    priority: int | None = None
    language: str | None = None

    def metadata(self) -> dict[str, object]:
        return {key: value for key, value in self.__dict__.items() if value is not None}


@dataclass(frozen=True)
class TopicProfile:
    canonical_name: str
    aliases: tuple[str, ...]
    transliterations: tuple[str, ...]
    negative_terms: tuple[str, ...]
    seed_urls: tuple[TopicSeedUrl, ...]
    approved_terms: tuple[str, ...]


def with_approved_terms(profile: TopicProfile, terms: Iterable[str]) -> TopicProfile:
    """Compose a runtime profile with additional human-approved vocabulary."""
    approved = list(profile.approved_terms)
    seen = {value.casefold() for value in approved if value.strip()}
    for raw_term in terms:
        term = str(raw_term or "").strip()
        key = term.casefold()
        if term and key not in seen:
            approved.append(term)
            seen.add(key)
    if tuple(approved) == profile.approved_terms:
        return profile
    return TopicProfile(
        canonical_name=profile.canonical_name,
        aliases=profile.aliases,
        transliterations=profile.transliterations,
        negative_terms=profile.negative_terms,
        seed_urls=profile.seed_urls,
        approved_terms=tuple(approved),
    )


_SEED_URL_FIELDS = frozenset({"url", "source", "priority", "language"})


def _strip_strings(values: list[str]) -> tuple[str, ...]:
    return tuple(value.strip() for value in values)


def load_topic_profile(settings: Settings) -> TopicProfile:
    payload = json.loads(Path(settings.topic_profile_path).read_text(encoding="utf-8"))
    seed_urls = _parse_seed_urls(payload["seed_urls"])

    return TopicProfile(
        canonical_name=payload["canonical_name"].strip(),
        aliases=_strip_strings(payload["aliases"]),
        transliterations=_strip_strings(payload["transliterations"]),
        negative_terms=_strip_strings(payload["negative_terms"]),
        seed_urls=seed_urls,
        approved_terms=_strip_strings(payload["approved_terms"]),
    )


def _parse_seed_urls(values: Any) -> tuple[TopicSeedUrl, ...]:
    if not isinstance(values, list):
        raise ValueError("seed_urls must be a non-empty list of objects")
    seed_urls = tuple(_parse_seed_url(value, index) for index, value in enumerate(values))
    if not seed_urls:
        raise ValueError("seed_urls must not be empty")
    return seed_urls


def _parse_seed_url(value: Any, index: int) -> TopicSeedUrl:
    field = f"seed_urls[{index}]"
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be an object")
    unknown = sorted(set(value) - _SEED_URL_FIELDS)
    if unknown:
        raise ValueError(f"{field} has unknown fields: {', '.join(unknown)}")
    url = _required_http_url(value.get("url"), f"{field}.url")
    return TopicSeedUrl(
        url=url,
        source=_optional_string(value, "source", field),
        priority=_optional_priority(value, field),
        language=_optional_string(value, "language", field),
    )


def _required_http_url(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    url = value.strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"{field} must be an absolute http(s) URL")
    return url


def _optional_string(value: dict[str, Any], key: str, field: str) -> str | None:
    raw = value.get(key)
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{field}.{key} must be a non-empty string when present")
    return raw.strip()


def _optional_priority(value: dict[str, Any], field: str) -> int | None:
    raw = value.get("priority")
    if raw is None:
        return None
    if not isinstance(raw, int) or isinstance(raw, bool) or raw < 0:
        raise ValueError(f"{field}.priority must be a non-negative integer when present")
    return raw
