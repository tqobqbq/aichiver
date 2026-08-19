from __future__ import annotations

import json
from pathlib import Path

import pytest

from aichiver.application.platform.config_validation import validate_config
from aichiver.artifact_locator import ARTIFACT_OFFSET_LIMIT
from aichiver.capture_identity import CAPTURE_TIMEOUT_MAX_SECONDS
from aichiver.execution_gates.url_policy import load_url_safety_policy
from aichiver.integer_limits import SIGNED_INT16_MAX
from aichiver.learning.discovery.policy import load_topic_learning_policy
from aichiver.settings import Settings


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
        f"AICHIVER_{field_name.upper()}",
        str(CAPTURE_TIMEOUT_MAX_SECONDS),
    )
    assert getattr(Settings(_env_file=None), field_name) == CAPTURE_TIMEOUT_MAX_SECONDS


@pytest.mark.parametrize(
    "field_name",
    ("database_url",),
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
    ("database_url",),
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
    topic_path, url_safety_path, topic_learning_path = _write_valid_config(tmp_path)

    result = validate_config(
        Settings(_env_file=None, topic_profile_path=str(topic_path)),
        url_safety_policy_path=url_safety_path,
        topic_learning_policy_path=topic_learning_path,
    )

    assert result["status"] == "valid"
    assert result["single_active_topic_profile"] is True
    assert result["url_safety_policy_path"] == str(url_safety_path)
    assert result["topic_learning_policy_path"] == str(topic_learning_path)
    assert result["errors"] == []


def test_validate_config_rejects_profile_registry_and_bad_seed_url(tmp_path) -> None:
    topic_path, url_safety_path, topic_learning_path = _write_valid_config(tmp_path)
    topic_payload = _valid_topic_payload()
    topic_payload["profiles"] = [{"canonical_name": "second"}]
    topic_payload["seed_urls"] = [{"url": "ftp://example.com/file"}]
    topic_path.write_text(json.dumps(topic_payload), encoding="utf-8")

    result = validate_config(
        Settings(_env_file=None, topic_profile_path=str(topic_path)),
        url_safety_policy_path=url_safety_path,
        topic_learning_policy_path=topic_learning_path,
    )

    assert result["status"] == "invalid"
    messages = {error["message"] for error in result["errors"]}
    assert any("only one active topic profile" in message for message in messages)
    assert "must be an absolute http(s) URL" in messages


def test_validate_config_rejects_legacy_string_seed_urls(tmp_path) -> None:
    topic_path, url_safety_path, topic_learning_path = _write_valid_config(tmp_path)
    topic_payload = _valid_topic_payload()
    topic_payload["seed_urls"] = ["https://example.com/legacy"]
    topic_path.write_text(json.dumps(topic_payload), encoding="utf-8")

    result = validate_config(
        Settings(_env_file=None, topic_profile_path=str(topic_path)),
        url_safety_policy_path=url_safety_path,
        topic_learning_policy_path=topic_learning_path,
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


def _valid_url_safety_payload() -> dict[str, object]:
    return {
        "version": "url-safety-policy-v1",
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
        "page_admit_safety_limit": 300,
    }


def _valid_topic_learning_payload() -> dict[str, object]:
    return {
        "version": "topic-learning-policy-v1",
        "admit_threshold": 60,
        "admit_floor": 20,
        "probabilistic_admit_per_page": 2,
        "asset_cost_penalty": 10,
        "ml_priority_scale": 40.0,
        "fast_feedback_probability": 0.0,
    }


def _write_valid_config(tmp_path):
    topic_path = tmp_path / "topic-profile.json"
    url_safety_path = tmp_path / "url-safety-policy.json"
    topic_learning_path = tmp_path / "topic-learning-policy.json"
    topic_path.write_text(json.dumps(_valid_topic_payload()), encoding="utf-8")
    url_safety_path.write_text(
        json.dumps(_valid_url_safety_payload()),
        encoding="utf-8",
    )
    topic_learning_path.write_text(
        json.dumps(_valid_topic_learning_payload()),
        encoding="utf-8",
    )
    return topic_path, url_safety_path, topic_learning_path


def _validate_written_config(tmp_path) -> dict[str, object]:
    topic_path = tmp_path / "topic-profile.json"
    return validate_config(
        Settings(_env_file=None, topic_profile_path=str(topic_path)),
        url_safety_policy_path=tmp_path / "url-safety-policy.json",
        topic_learning_policy_path=tmp_path / "topic-learning-policy.json",
    )


def test_validate_config_rejects_inverted_admission_band(tmp_path) -> None:
    _write_valid_config(tmp_path)
    payload = _valid_topic_learning_payload()
    payload["admit_floor"] = 60
    (tmp_path / "topic-learning-policy.json").write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    result = _validate_written_config(tmp_path)

    assert result["status"] == "invalid"
    assert {
        "scope": "topic_learning_policy",
        "field": "admit_floor",
        "message": "must be lower than admit_threshold",
    } in result["errors"]


def test_validate_config_rejects_removed_url_suffix_policy(tmp_path) -> None:
    _write_valid_config(tmp_path)
    payload = _valid_url_safety_payload()
    payload["asset_suffixes"] = [".js"]
    (tmp_path / "url-safety-policy.json").write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    result = _validate_written_config(tmp_path)

    assert result["status"] == "invalid"
    assert {
        "scope": "url_safety_policy",
        "field": "$",
        "message": "unknown fields: asset_suffixes",
    } in result["errors"]


def test_validate_config_rejects_removed_url_learning_policy_fields(tmp_path) -> None:
    _write_valid_config(tmp_path)
    payload = _valid_topic_learning_payload()
    payload["asset_suffixes"] = [".jpg"]
    payload["search_query_keys"] = ["q"]
    payload["pending_training_per_domain"] = 16
    (tmp_path / "topic-learning-policy.json").write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    result = _validate_written_config(tmp_path)

    assert result["status"] == "invalid"
    assert {
        "scope": "topic_learning_policy",
        "field": "$",
        "message": (
            "unknown fields: asset_suffixes, pending_training_per_domain, "
            "search_query_keys"
        ),
    } in result["errors"]


def test_validate_config_rejects_policy_fields_owned_by_the_other_plane(tmp_path) -> None:
    _write_valid_config(tmp_path)
    url_safety = _valid_url_safety_payload()
    topic_learning = _valid_topic_learning_payload()
    url_safety["admit_threshold"] = topic_learning["admit_threshold"]
    topic_learning["allowed_schemes"] = url_safety["allowed_schemes"]
    (tmp_path / "url-safety-policy.json").write_text(
        json.dumps(url_safety),
        encoding="utf-8",
    )
    (tmp_path / "topic-learning-policy.json").write_text(
        json.dumps(topic_learning),
        encoding="utf-8",
    )

    result = _validate_written_config(tmp_path)

    assert result["status"] == "invalid"
    assert {
        (error["scope"], error["field"], error["message"])
        for error in result["errors"]
    } == {
        ("url_safety_policy", "$", "unknown fields: admit_threshold"),
        ("topic_learning_policy", "$", "unknown fields: allowed_schemes"),
    }


def test_validate_config_rejects_invalid_fast_feedback_probability(tmp_path) -> None:
    _write_valid_config(tmp_path)
    payload = _valid_topic_learning_payload()
    payload["fast_feedback_probability"] = 1.01
    (tmp_path / "topic-learning-policy.json").write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    result = _validate_written_config(tmp_path)

    assert result["status"] == "invalid"
    assert {
        "scope": "topic_learning_policy",
        "field": "fast_feedback_probability",
        "message": "must be a number in [0, 1]",
    } in result["errors"]


def test_default_split_policy_loaders_preserve_every_configured_value() -> None:
    root = Path(__file__).resolve().parents[4]
    url_safety_payload = json.loads(
        (root / "config/url-safety-policy.json").read_text(encoding="utf-8")
    )
    topic_learning_payload = json.loads(
        (root / "config/topic-learning-policy.json").read_text(encoding="utf-8")
    )

    _assert_policy_mapping(load_url_safety_policy(), url_safety_payload)
    _assert_policy_mapping(load_topic_learning_policy(), topic_learning_payload)


def _assert_policy_mapping(policy: object, payload: dict[str, object]) -> None:
    for field, configured in payload.items():
        loaded = getattr(policy, field)
        if isinstance(loaded, frozenset):
            assert loaded == frozenset(configured)
        elif isinstance(loaded, tuple):
            assert loaded == tuple(configured)
        else:
            assert loaded == configured
