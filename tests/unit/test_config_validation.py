from __future__ import annotations

import json

import pytest

from webarchiver.application.config_validation import validate_config
from webarchiver.artifact_locator import ARTIFACT_OFFSET_LIMIT
from webarchiver.capture_identity import CAPTURE_TIMEOUT_MAX_SECONDS
from webarchiver.integer_limits import SIGNED_INT16_MAX
from webarchiver.settings import Settings


@pytest.mark.parametrize(
    "field_name",
    ("default_request_timeout_seconds", "default_playwright_timeout_seconds"),
)
def test_single_capture_timeouts_round_trip_at_compact_id_limit(
    field_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        _env_file=None,
        **{field_name: CAPTURE_TIMEOUT_MAX_SECONDS},
    )
    assert getattr(settings, field_name) == CAPTURE_TIMEOUT_MAX_SECONDS

    with pytest.raises(ValueError, match=field_name):
        Settings(
            _env_file=None,
            **{field_name: CAPTURE_TIMEOUT_MAX_SECONDS + 1},
        )

    monkeypatch.setenv(
        f"WEBARCHIVER_{field_name.upper()}",
        str(CAPTURE_TIMEOUT_MAX_SECONDS),
    )
    assert getattr(Settings(_env_file=None), field_name) == CAPTURE_TIMEOUT_MAX_SECONDS


@pytest.mark.parametrize(
    "field_name",
    (
        "database_url",
        "site_ai_data_database_url",
        "site_ai_backend_control_database_url",
    ),
)
def test_database_urls_reject_non_postgresql_backends_without_leaking_dsn(
    field_name: str,
) -> None:
    secret_user = "url-validation-secret-user"
    secret_password = "url-validation-secret-password"
    rejected_url = (
        f"mysql+pymysql://{secret_user}:{secret_password}@localhost/archive"
    )

    with pytest.raises(ValueError, match="must use the PostgreSQL backend") as raised:
        Settings(_env_file=None, **{field_name: rejected_url})

    rendered_error = str(raised.value)
    assert secret_user not in rendered_error
    assert secret_password not in rendered_error


@pytest.mark.parametrize(
    "field_name",
    (
        "database_url",
        "site_ai_data_database_url",
        "site_ai_backend_control_database_url",
    ),
)
def test_database_urls_reject_malformed_values_without_leaking_input(
    field_name: str,
) -> None:
    secret_marker = "malformed-url-secret-marker"

    with pytest.raises(ValueError, match="valid PostgreSQL SQLAlchemy URL") as raised:
        Settings(_env_file=None, **{field_name: secret_marker})

    assert secret_marker not in str(raised.value)


@pytest.mark.parametrize(
    "role",
    ("", "owner; RESET ROLE", "two roles", "9owner", "x" * 64),
)
def test_database_owner_role_is_one_safe_postgres_identifier(role: str) -> None:
    with pytest.raises(ValueError, match="database owner role"):
        Settings(_env_file=None, database_owner_role=role)


def test_persisted_integer_configuration_matches_database_widths() -> None:
    settings = Settings(
        _env_file=None,
        local_artifact_packfile_max_bytes=ARTIFACT_OFFSET_LIMIT - 1,
        plan_degraded_after=SIGNED_INT16_MAX,
    )

    assert settings.local_artifact_packfile_max_bytes == ARTIFACT_OFFSET_LIMIT - 1
    assert settings.plan_degraded_after == SIGNED_INT16_MAX
    with pytest.raises(ValueError, match="local_artifact_packfile_max_bytes"):
        Settings(
            _env_file=None,
            local_artifact_packfile_max_bytes=ARTIFACT_OFFSET_LIMIT,
        )
    with pytest.raises(ValueError, match="plan_degraded_after"):
        Settings(_env_file=None, plan_degraded_after=SIGNED_INT16_MAX + 1)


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
            }
        ],
        "approved_terms": ["example"],
    }


def _valid_policy_payload() -> dict[str, object]:
    return {
        "version": "url-filter-policy-v2",
        "allowed_schemes": ["http", "https"],
        "auth_path_tokens": ["/login"],
        "utility_path_tokens": ["/feed"],
        "trap_path_tokens": ["/calendar"],
        "tracking_query_keys": ["utm_source"],
        "session_query_keys": ["sid"],
        "max_url_length": 2048,
        "max_query_length": 200,
        "query_trap_total_value_threshold": 8,
        "query_trap_repeated_value_threshold": 4,
        "max_repeated_path_segment": 3,
        "admit_threshold": 60,
        "admit_floor": 20,
        "probabilistic_admit_per_page": 2,
        "page_admit_safety_limit": 300,
        "asset_cost_penalty": 10,
        "ml_priority_scale": 40.0,
        "fast_feedback_probabilities": {
            "existing_unfetched": 0.9,
            "new": 0.9,
            "existing_fetched": 0.9,
        },
        "max_pending_training_features": 1024,
        "pending_training_ttl_seconds": 300,
    }


def test_validate_config_rejects_inverted_admission_band(tmp_path) -> None:
    topic_path = tmp_path / "topic-profile.json"
    policy_path = tmp_path / "url-filter-policy.json"
    topic_path.write_text(json.dumps(_valid_topic_payload()), encoding="utf-8")
    policy_payload = _valid_policy_payload()
    policy_payload["admit_floor"] = 60
    policy_payload["fast_feedback_probabilities"]["new"] = 1.5
    policy_path.write_text(json.dumps(policy_payload), encoding="utf-8")

    result = validate_config(
        Settings(topic_profile_path=str(topic_path)),
        url_filter_policy_path=policy_path,
    )

    assert result["status"] == "invalid"
    fields = {error["field"] for error in result["errors"]}
    assert {"admit_floor", "fast_feedback_probabilities.new"} <= fields


def test_validate_config_rejects_removed_url_suffix_policy(tmp_path) -> None:
    topic_path = tmp_path / "topic-profile.json"
    policy_path = tmp_path / "url-filter-policy.json"
    topic_path.write_text(json.dumps(_valid_topic_payload()), encoding="utf-8")
    policy_payload = _valid_policy_payload()
    policy_payload["asset_suffixes"] = [".js"]
    policy_path.write_text(json.dumps(policy_payload), encoding="utf-8")

    result = validate_config(
        Settings(topic_profile_path=str(topic_path)),
        url_filter_policy_path=policy_path,
    )

    assert result["status"] == "invalid"
    assert any("unknown fields: asset_suffixes" in error["message"] for error in result["errors"])


def test_validate_config_rejects_removed_url_learning_policy_fields(tmp_path) -> None:
    topic_path = tmp_path / "topic-profile.json"
    policy_path = tmp_path / "url-filter-policy.json"
    topic_path.write_text(json.dumps(_valid_topic_payload()), encoding="utf-8")
    policy_payload = _valid_policy_payload()
    policy_payload["asset_suffixes"] = [".jpg"]
    policy_payload["search_query_keys"] = ["q"]
    policy_payload["pending_training_per_domain"] = 16
    policy_path.write_text(json.dumps(policy_payload), encoding="utf-8")

    result = validate_config(
        Settings(topic_profile_path=str(topic_path)),
        url_filter_policy_path=policy_path,
    )

    assert result["status"] == "invalid"
    assert {
        "scope": "url_filter_policy",
        "field": "$",
        "message": (
            "unknown fields: asset_suffixes, pending_training_per_domain, "
            "search_query_keys"
        ),
    } in result["errors"]
