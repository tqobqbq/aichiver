from __future__ import annotations

import json
from pathlib import Path

import pytest

from aichiver.application.platform.config_validation import validate_config
from aichiver.artifact_locator import ARTIFACT_OFFSET_LIMIT
from aichiver.capture_identity import CAPTURE_TIMEOUT_MAX_SECONDS
from aichiver.learning.discovery.policy import load_topic_learning_policy
from aichiver.settings import Settings


def test_application_deployment_revision_is_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AICHIVER_APPLICATION_DEPLOYMENT_REVISION", raising=False)

    with pytest.raises(ValueError, match="application_deployment_revision"):
        Settings(_env_file=None)


def test_capture_timeout_round_trips_at_compact_id_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        _env_file=None,
        default_request_timeout_seconds=CAPTURE_TIMEOUT_MAX_SECONDS,
    )
    assert settings.default_request_timeout_seconds == CAPTURE_TIMEOUT_MAX_SECONDS

    with pytest.raises(ValueError, match="default_request_timeout_seconds"):
        Settings(
            _env_file=None,
            default_request_timeout_seconds=CAPTURE_TIMEOUT_MAX_SECONDS + 1,
        )

    monkeypatch.setenv(
        "AICHIVER_DEFAULT_REQUEST_TIMEOUT_SECONDS",
        str(CAPTURE_TIMEOUT_MAX_SECONDS),
    )
    assert (
        Settings(_env_file=None).default_request_timeout_seconds
        == CAPTURE_TIMEOUT_MAX_SECONDS
    )


def test_non_behavioral_settings_are_not_configuration_surface() -> None:
    removed = {
        "debug",
        "default_playwright_timeout_seconds",
        "plan_degraded_after",
        "plan_failure_retry_seconds",
    }

    assert removed.isdisjoint(Settings.model_fields)


@pytest.mark.parametrize(
    "field_name",
    ("database_url",),
)
def test_database_urls_reject_malformed_values_without_leaking_input(
    field_name: str,
) -> None:
    secret_marker = "malformed-url-secret-marker"

    with pytest.raises(ValueError, match="valid SQLAlchemy URL") as raised:
        Settings(_env_file=None, **{field_name: secret_marker})

    assert secret_marker not in str(raised.value)


@pytest.mark.parametrize(
    "role",
    ("", "owner; RESET ROLE", "two roles", "9owner", "x" * 64),
)
def test_database_owner_role_is_one_safe_postgres_identifier(role: str) -> None:
    with pytest.raises(ValueError, match="database owner role"):
        Settings(_env_file=None, database_owner_role=role)


def test_artifact_packfile_limit_matches_locator_width() -> None:
    settings = Settings(
        _env_file=None,
        local_artifact_packfile_max_bytes=ARTIFACT_OFFSET_LIMIT - 1,
    )

    assert settings.local_artifact_packfile_max_bytes == ARTIFACT_OFFSET_LIMIT - 1
    with pytest.raises(ValueError, match="local_artifact_packfile_max_bytes"):
        Settings(
            _env_file=None,
            local_artifact_packfile_max_bytes=ARTIFACT_OFFSET_LIMIT,
        )


def test_validate_config_accepts_single_active_topic_profile(tmp_path) -> None:
    topic_path, topic_learning_path = _write_valid_config(tmp_path)

    result = validate_config(
        Settings(_env_file=None, topic_profile_path=str(topic_path)),
        topic_learning_policy_path=topic_learning_path,
    )

    assert result["status"] == "valid"
    assert result["single_active_topic_profile"] is True
    assert result["topic_learning_policy_path"] == str(topic_learning_path)
    assert result["errors"] == []


def test_validate_config_rejects_profile_registry_and_bad_seed_url(tmp_path) -> None:
    topic_path, topic_learning_path = _write_valid_config(tmp_path)
    topic_payload = _valid_topic_payload()
    topic_payload["profiles"] = [{"canonical_name": "second"}]
    topic_payload["seed_urls"] = [{"url": "ftp://example.com/file"}]
    topic_path.write_text(json.dumps(topic_payload), encoding="utf-8")

    result = validate_config(
        Settings(_env_file=None, topic_profile_path=str(topic_path)),
        topic_learning_policy_path=topic_learning_path,
    )

    assert result["status"] == "invalid"
    messages = {error["message"] for error in result["errors"]}
    assert any("only one active topic profile" in message for message in messages)
    assert "must be an absolute http(s) URL" in messages


def test_validate_config_rejects_legacy_string_seed_urls(tmp_path) -> None:
    topic_path, topic_learning_path = _write_valid_config(tmp_path)
    topic_payload = _valid_topic_payload()
    topic_payload["seed_urls"] = ["https://example.com/legacy"]
    topic_path.write_text(json.dumps(topic_payload), encoding="utf-8")

    result = validate_config(
        Settings(_env_file=None, topic_profile_path=str(topic_path)),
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


def _valid_topic_learning_payload() -> dict[str, object]:
    return {
        "version": "topic-learning-policy-v2",
        "mode": "disabled",
        "value": {
            "aggregate_top_k": 8,
            "aggregate_power": 4.0,
            "aggregate_saturation": 1.6,
            "lower_bound_expansion_floor": 0.8,
            "weak_expansion_scale": 0.2,
            "weak_expansion_min_weight": 0.05,
        },
        "admission": {
            "threshold": 0.6,
            "floor": 0.2,
            "cold_exploration": 0.9,
            "mature_exploration": 0.02,
        },
        "fast_feedback": {
            "uniform_exploration_probability": 0.1,
            "capacity": 256,
            "max_burst": 8,
        },
        "sweep": {
            "urgency_max": 1_000_000,
            "threshold_initial": 1_000_000,
            "threshold_min": 1,
            "target_fraction": 0.1,
            "adapt_rate": 0.25,
            "deadband": 0.05,
            "min_change_factor": 0.8,
            "max_change_factor": 1.25,
            "interest_floor": 0.05,
            "uncertainty_weight": 0.5,
            "base_interval_seconds": 86_400.0,
            "completion_exponent": 0.5,
            "urgency_scale": 1_000_000.0,
        },
    }


def _write_valid_config(tmp_path):
    topic_path = tmp_path / "topic-profile.json"
    topic_learning_path = tmp_path / "topic-learning-policy.json"
    topic_path.write_text(json.dumps(_valid_topic_payload()), encoding="utf-8")
    topic_learning_path.write_text(
        json.dumps(_valid_topic_learning_payload()),
        encoding="utf-8",
    )
    return topic_path, topic_learning_path


def _validate_written_config(tmp_path) -> dict[str, object]:
    topic_path = tmp_path / "topic-profile.json"
    return validate_config(
        Settings(_env_file=None, topic_profile_path=str(topic_path)),
        topic_learning_policy_path=tmp_path / "topic-learning-policy.json",
    )


def test_validate_config_rejects_inverted_admission_band(tmp_path) -> None:
    _write_valid_config(tmp_path)
    payload = _valid_topic_learning_payload()
    admission = dict(payload["admission"])
    admission["floor"] = 0.6
    payload["admission"] = admission
    (tmp_path / "topic-learning-policy.json").write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    result = _validate_written_config(tmp_path)

    assert result["status"] == "invalid"
    assert {
        "scope": "topic_learning_policy",
        "field": "admission.floor",
        "message": "admission.floor must be lower than admission.threshold",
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
            "$ has unknown fields: asset_suffixes, pending_training_per_domain, "
            "search_query_keys"
        ),
    } in result["errors"]


def test_validate_config_rejects_non_learning_policy_fields(tmp_path) -> None:
    _write_valid_config(tmp_path)
    topic_learning = _valid_topic_learning_payload()
    topic_learning["allowed_schemes"] = ["http", "https"]
    (tmp_path / "topic-learning-policy.json").write_text(
        json.dumps(topic_learning),
        encoding="utf-8",
    )

    result = _validate_written_config(tmp_path)

    assert result["status"] == "invalid"
    assert {
        "scope": "topic_learning_policy",
        "field": "$",
        "message": "$ has unknown fields: allowed_schemes",
    } in result["errors"]


def test_validate_config_rejects_invalid_fast_feedback_probability(tmp_path) -> None:
    _write_valid_config(tmp_path)
    payload = _valid_topic_learning_payload()
    fast_feedback = dict(payload["fast_feedback"])
    fast_feedback["uniform_exploration_probability"] = 1.01
    payload["fast_feedback"] = fast_feedback
    (tmp_path / "topic-learning-policy.json").write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    result = _validate_written_config(tmp_path)

    assert result["status"] == "invalid"
    assert {
        "scope": "topic_learning_policy",
        "field": "fast_feedback.uniform_exploration_probability",
        "message": (
            "fast_feedback.uniform_exploration_probability must be in [0.0, 1.0]"
        ),
    } in result["errors"]


def test_default_learning_policy_loader_preserves_every_configured_value() -> None:
    root = Path(__file__).resolve().parents[4]
    topic_learning_payload = json.loads(
        (root / "config/topic-learning-policy.json").read_text(encoding="utf-8")
    )

    learning = load_topic_learning_policy()
    assert learning.version == topic_learning_payload["version"]
    assert learning.mode.value == topic_learning_payload["mode"]
    for section in ("value", "admission", "fast_feedback", "sweep"):
        _assert_policy_mapping(
            getattr(learning, section),
            topic_learning_payload[section],
        )


def _assert_policy_mapping(policy: object, payload: dict[str, object]) -> None:
    for field, configured in payload.items():
        loaded = getattr(policy, field)
        if isinstance(loaded, frozenset):
            assert loaded == frozenset(configured)
        elif isinstance(loaded, tuple):
            assert loaded == tuple(configured)
        else:
            assert loaded == configured
