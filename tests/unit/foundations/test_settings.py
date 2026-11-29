from __future__ import annotations

import pytest

from aichiver.artifact_locator import ARTIFACT_OFFSET_LIMIT
from aichiver.capture_identity import CAPTURE_TIMEOUT_MAX_SECONDS
from aichiver.config import Settings


def test_background_crawl_defaults_on_and_can_be_disabled_by_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AICHIVER_BACKGROUND_CRAWL_ENABLED", raising=False)
    assert Settings(_env_file=None).background_crawl_enabled is True

    monkeypatch.setenv("AICHIVER_BACKGROUND_CRAWL_ENABLED", "false")
    assert Settings(_env_file=None).background_crawl_enabled is False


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


@pytest.mark.parametrize("configured, canonical", [
    (" HTTPS://Example.COM:443/ ", "https://example.com"),
    ("http://[2001:db8::1]:80/", "http://[2001:db8::1]"),
    ("https://console.example:8443/", "https://console.example:8443"),
])
def test_app_origin_is_canonical_before_use(configured: str, canonical: str) -> None:
    assert Settings(_env_file=None, app_origin=configured).app_origin == canonical
