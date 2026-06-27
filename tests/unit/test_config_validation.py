from __future__ import annotations

import json

from webarchiver.application.config_validation import validate_config
from webarchiver.settings import Settings


def test_validate_config_accepts_single_active_topic_profile(tmp_path) -> None:
    topic_path = tmp_path / "topic-profile.json"
    policy_path = tmp_path / "url-filter-policy.json"
    topic_path.write_text(json.dumps(_valid_topic_payload()), encoding="utf-8")
    policy_path.write_text(json.dumps(_valid_policy_payload()), encoding="utf-8")

    result = validate_config(
        Settings(topic_profile_path=str(topic_path)),
        url_filter_policy_path=policy_path,
    )

    assert result["status"] == "valid"
    assert result["single_active_topic_profile"] is True
    assert result["errors"] == []


def test_validate_config_rejects_profile_registry_and_bad_seed_url(tmp_path) -> None:
    topic_path = tmp_path / "topic-profile.json"
    policy_path = tmp_path / "url-filter-policy.json"
    topic_payload = _valid_topic_payload()
    topic_payload["profiles"] = [{"canonical_name": "second"}]
    topic_payload["seed_urls"] = [{"url": "ftp://example.com/file"}]
    topic_path.write_text(json.dumps(topic_payload), encoding="utf-8")
    policy_path.write_text(json.dumps(_valid_policy_payload()), encoding="utf-8")

    result = validate_config(
        Settings(topic_profile_path=str(topic_path)),
        url_filter_policy_path=policy_path,
    )

    assert result["status"] == "invalid"
    messages = {error["message"] for error in result["errors"]}
    assert any("only one active topic profile" in message for message in messages)
    assert "must be an absolute http(s) URL" in messages


def test_validate_config_rejects_legacy_string_seed_urls(tmp_path) -> None:
    topic_path = tmp_path / "topic-profile.json"
    policy_path = tmp_path / "url-filter-policy.json"
    topic_payload = _valid_topic_payload()
    topic_payload["seed_urls"] = ["https://example.com/legacy"]
    topic_path.write_text(json.dumps(topic_payload), encoding="utf-8")
    policy_path.write_text(json.dumps(_valid_policy_payload()), encoding="utf-8")

    result = validate_config(
        Settings(topic_profile_path=str(topic_path)),
        url_filter_policy_path=policy_path,
    )

    assert result["status"] == "invalid"
    assert {
        "scope": "topic_profile",
        "field": "seed_urls[0]",
        "message": "must be an object with url",
    } in result["errors"]


def _valid_topic_payload() -> dict[str, object]:
    return {
        "canonical_name": "example",
        "aliases": ["Example"],
        "transliterations": ["Example"],
        "negative_terms": ["shop"],
        "seed_urls": [
            {
                "url": "https://example.com/",
                "source": "official-index",
                "priority": 10,
                "language": "en",
                "site_type": "index",
            }
        ],
        "approved_terms": ["example"],
    }


def _valid_policy_payload() -> dict[str, object]:
    return {
        "version": "url-hard-filter-policy-v1",
        "allowed_schemes": ["http", "https"],
        "asset_suffixes": [".jpg"],
        "auth_path_tokens": ["/login"],
        "utility_path_tokens": ["/feed"],
        "trap_path_tokens": ["/calendar"],
        "search_query_keys": ["q"],
        "tracking_query_keys": ["utm_source"],
        "session_query_keys": ["sid"],
        "max_url_length": 2048,
        "max_query_length": 200,
        "query_trap_total_value_threshold": 8,
        "query_trap_repeated_value_threshold": 4,
        "max_repeated_path_segment": 3,
        "accepted_per_page_limit": 100,
        "probe_probability": 0.9,
        "probe_candidate_pool_limit": 500,
        "probe_rejected_pool_limit": 100,
        "probe_hard_rejected_pool_limit": 25,
        "hard_rejected_weight_multiplier": 0.01,
        "soft_rejected_weight_multiplier": 0.1,
        "max_pending_probe_features": 10000,
        "max_pending_per_domain": 100,
        "pending_ttl_seconds": 3600,
    }
