"""The single active topic profile."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Annotated
from urllib.parse import urlparse

from pydantic import AfterValidator, ConfigDict, Field, StrictInt, StrictStr, TypeAdapter, ValidationError
from pydantic.dataclasses import dataclass

from aichiver.config import Settings, validation_summary

_PROFILE = ConfigDict(extra="forbid", str_strip_whitespace=True)


def _http_url(value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("must be an absolute http(s) URL")
    return value


def _subject_term(value: str) -> str:
    if len(value.encode("utf-8")) > 4096:
        raise ValueError("authoring subject term is too large")
    return value


Text = Annotated[StrictStr, Field(min_length=1)]


@dataclass(frozen=True, config=_PROFILE)
class TopicSeedUrl:
    url: Annotated[Text, AfterValidator(_http_url)]
    source: Text | None = None
    priority: Annotated[StrictInt, Field(ge=0)] | None = None
    language: Text | None = None

    def metadata(self) -> dict[str, object]:
        return {key: value for key, value in asdict(self).items() if value is not None}


@dataclass(frozen=True, config=_PROFILE)
class TopicProfile:
    canonical_name: Annotated[Text, AfterValidator(_subject_term)]
    aliases: tuple[Text, ...]
    transliterations: tuple[Text, ...]
    negative_terms: tuple[Text, ...]
    seed_urls: Annotated[tuple[TopicSeedUrl, ...], Field(min_length=1)]
    approved_terms: tuple[Text, ...]
    description: Annotated[Text, AfterValidator(_subject_term)] | None = None


_PROFILE_ADAPTER = TypeAdapter(TopicProfile)


def load_topic_profile(settings: Settings) -> TopicProfile:
    try:
        return _PROFILE_ADAPTER.validate_json(Path(settings.topic_profile_path).read_bytes())
    except ValidationError as exc:
        raise ValueError(f"topic profile is invalid: {validation_summary(exc)}") from None
