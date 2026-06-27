from __future__ import annotations

import json

import pytest

from webarchiver.settings import Settings
from webarchiver.scoring.topic_profile import TopicSeedUrl, load_topic_profile


def test_load_topic_profile_uses_injected_settings_path(tmp_path) -> None:
    profile_path = tmp_path / "topic-profile.json"
    profile_path.write_text(
        json.dumps(
            {
                "canonical_name": "  Example Topic  ",
                "aliases": [" Example Alias ", "Second Alias"],
                "transliterations": [" Example Transliteration "],
                "negative_terms": [" Ignore Me "],
                "seed_urls": [
                    {
                        "url": " https://example.com/start ",
                        "source": "official-index",
                        "priority": 10,
                        "language": "en",
                        "site_type": "index",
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
    assert profile.aliases == ("Example Alias", "Second Alias")
    assert profile.transliterations == ("Example Transliteration",)
    assert profile.negative_terms == ("Ignore Me",)
    assert profile.seed_urls == (
        TopicSeedUrl(
            url="https://example.com/start",
            source="official-index",
            priority=10,
            language="en",
            site_type="index",
        ),
        TopicSeedUrl(url="https://example.com/about"),
    )
    assert profile.approved_terms == ("Example Approved",)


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

    with pytest.raises(ValueError, match="seed_urls must not be empty"):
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

    with pytest.raises(ValueError, match=r"seed_urls\[0\]\.url must be a non-empty string"):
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

    with pytest.raises(ValueError, match=r"seed_urls\[0\] must be an object"):
        load_topic_profile(Settings(topic_profile_path=str(profile_path)))
