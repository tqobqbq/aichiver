from __future__ import annotations

import io
import urllib.error
from pathlib import Path

import pytest

from local_experiments.site_ai import codex_provider_probe as probe


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "codex-home"
    home.mkdir()
    home.joinpath("config.toml").write_text(
        """model_provider = "selected"

[model_providers.selected]
base_url = "https://provider.invalid/v1"
env_key = "SELECTED_PROVIDER_KEY"
wire_api = "responses"
""",
        encoding="utf-8",
    )
    return home


class _HttpErrorOpener:
    def __init__(self, status: int) -> None:
        self.status = status
        self.requests = []

    def open(self, request, *, timeout: float):
        self.requests.append((request, timeout))
        raise urllib.error.HTTPError(
            request.full_url,
            self.status,
            "probe",
            {},
            io.BytesIO(b"provider body must not be retained"),
        )


@pytest.mark.parametrize(
    ("http_status", "expected_status", "expected_reason"),
    (
        (400, "ready", "invalid_request_rejected_by_provider"),
        (422, "ready", "invalid_request_rejected_by_provider"),
        (503, "not_ready", "provider_upstream_unavailable"),
        (429, "not_ready", "provider_rate_limited"),
    ),
)
def test_probe_classifies_validation_rejection_and_provider_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    http_status: int,
    expected_status: str,
    expected_reason: str,
) -> None:
    home = _home(tmp_path)
    opener = _HttpErrorOpener(http_status)
    monkeypatch.setenv("SELECTED_PROVIDER_KEY", "private-key")
    monkeypatch.setattr(probe, "_transport_environment", lambda _home: {})
    monkeypatch.setattr(probe.urllib.request, "build_opener", lambda *_args: opener)

    result = probe.probe_selected_codex_provider(
        codex_home=home,
        timeout_seconds=3,
    )

    assert result["status"] == expected_status
    assert result["reason"] == expected_reason
    assert result["http_status"] == http_status
    assert result["valid_model_request_sent"] is False
    assert result["response_body_retained"] is False
    assert "private-key" not in repr(result)
    request, timeout = opener.requests[0]
    assert request.data == b"{}"
    assert timeout == 3


def test_probe_defers_to_codex_for_managed_auth_provider(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    home = tmp_path / "codex-home"
    home.mkdir()
    home.joinpath("config.toml").write_text(
        """model_provider = "selected"

[model_providers.selected]
requires_openai_auth = true
wire_api = "responses"
""",
        encoding="utf-8",
    )

    def forbidden_network(*_args, **_kwargs):
        raise AssertionError("managed auth probe must not send a request")

    monkeypatch.setattr(probe.urllib.request, "build_opener", forbidden_network)

    result = probe.probe_selected_codex_provider(codex_home=home)

    assert result["status"] == "unverified"
    assert result["reason"] == "provider_uses_codex_managed_auth"
    assert result["valid_model_request_sent"] is False


def test_probe_fails_before_network_without_selected_credential(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    home = _home(tmp_path)
    monkeypatch.delenv("SELECTED_PROVIDER_KEY", raising=False)

    result = probe.probe_selected_codex_provider(codex_home=home)

    assert result["status"] == "not_ready"
    assert result["reason"] == "selected_provider_credential_unavailable"
    assert result["http_status"] is None
