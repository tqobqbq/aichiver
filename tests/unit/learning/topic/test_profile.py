from __future__ import annotations

import json

import pytest

from aichiver.config import Settings
from aichiver.learning.topic.profile import TopicProfile, TopicSeedUrl, load_topic_profile


def test_load_topic_profile_uses_injected_settings_path(tmp_path) -> None:
    profile_path = tmp_path / "topic-profile.json"
    profile_path.write_text(
        json.dumps(
            {
                "canonical_name": "  Example Topic  ",
                "description": "  Concise scope description.  ",
                "aliases": [" Example Alias ", "Second Alias"],
                "transliterations": [" Example Transliteration "],
                "negative_terms": [" Ignore Me "],
                "seed_urls": [
                    {
                        "url": " https://example.com/start ",
                        "source": "official-index",
                        "priority": 10,
                        "language": "en",
                    },
                    {"url": "https://example.com/about"},
                ],
                "approved_terms": [" Example Approved "],
            }
        ),
        encoding="utf-8",
    )

    profile = load_topic_profile(Settings(topic_profile_path=str(profile_path)))

    assert profile.canonical_name == "Example Topic"
    assert profile.description == "Concise scope description."
    assert profile.aliases == ("Example Alias", "Second Alias")
    assert profile.transliterations == ("Example Transliteration",)
    assert profile.negative_terms == ("Ignore Me",)
    assert profile.seed_urls == (
        TopicSeedUrl(
            url="https://example.com/start",
            source="official-index",
            priority=10,
            language="en",
        ),
        TopicSeedUrl(url="https://example.com/about"),
    )
    assert profile.approved_terms == ("Example Approved",)


@pytest.mark.parametrize("name", ["a" * 4096, "界" * 1365 + "a"])
def test_subject_accepts_exact_utf8_byte_limit(name) -> None:
    profile = TopicProfile(
        canonical_name=name, aliases=(), transliterations=(), negative_terms=(),
        seed_urls=(TopicSeedUrl(url="https://example.com"),), approved_terms=(),
    )
    assert profile.canonical_name == name


@pytest.mark.parametrize("name", ["a" * 4097, "界" * 1366])
def test_subject_rejects_utf8_overflow(name) -> None:
    with pytest.raises(ValueError, match="authoring subject term is too large"):
        TopicProfile(
            canonical_name=name, aliases=(), transliterations=(), negative_terms=(),
            seed_urls=(TopicSeedUrl(url="https://example.com"),), approved_terms=(),
        )


def test_load_topic_profile_rejects_empty_seed_urls(tmp_path) -> None:
    profile_path = tmp_path / "topic-profile.json"
    profile_path.write_text(
        json.dumps(
            {
                "canonical_name": "Example Topic",
                "aliases": ["Example Alias"],
                "transliterations": [],
                "negative_terms": [],
                "seed_urls": [],
                "approved_terms": [],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="seed_urls: Tuple should have at least 1 item"):
        load_topic_profile(Settings(topic_profile_path=str(profile_path)))


def test_load_topic_profile_rejects_whitespace_only_seed_url(tmp_path) -> None:
    profile_path = tmp_path / "topic-profile.json"
    profile_path.write_text(
        json.dumps(
            {
                "canonical_name": "Example Topic",
                "aliases": ["Example Alias"],
                "transliterations": [],
                "negative_terms": [],
                "seed_urls": [{"url": "   "}],
                "approved_terms": [],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=r"seed_urls\.0\.url: String should have at least 1 character"):
        load_topic_profile(Settings(topic_profile_path=str(profile_path)))


def test_load_topic_profile_rejects_string_seed_urls(tmp_path) -> None:
    profile_path = tmp_path / "topic-profile.json"
    profile_path.write_text(
        json.dumps(
            {
                "canonical_name": "Example Topic",
                "aliases": ["Example Alias"],
                "transliterations": [],
                "negative_terms": [],
                "seed_urls": ["https://example.com/legacy"],
                "approved_terms": [],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=r"seed_urls\.0: Input should be an object"):
        load_topic_profile(Settings(topic_profile_path=str(profile_path)))
