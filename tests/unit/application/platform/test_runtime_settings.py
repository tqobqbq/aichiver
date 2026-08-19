from __future__ import annotations

import pytest

from aichiver.application.platform import runtime_settings

from aichiver.capture_identity import CAPTURE_TIMEOUT_MAX_SECONDS

from aichiver.settings import Settings


def test_authoring_settings_use_explicit_names() -> None:
    expected = {
        "site_ai_authoring_cgroup_root",
        "site_ai_authoring_run_root",
        "site_ai_authoring_cleanup_seconds",
    }
    assert expected <= Settings.model_fields.keys()
    assert expected <= set(runtime_settings.READ_ONLY_KEYS)


@pytest.mark.parametrize(
    "key",
    ("default_request_timeout_seconds", "default_playwright_timeout_seconds"),
)
def test_runtime_capture_timeout_uses_compact_capture_id_limit(key: str) -> None:
    spec = runtime_settings.SETTING_SPECS[key]

    assert spec.maximum == CAPTURE_TIMEOUT_MAX_SECONDS
    assert spec.validate(CAPTURE_TIMEOUT_MAX_SECONDS) == float(
        CAPTURE_TIMEOUT_MAX_SECONDS
    )
    with pytest.raises(ValueError, match=str(CAPTURE_TIMEOUT_MAX_SECONDS)):
        spec.validate(CAPTURE_TIMEOUT_MAX_SECONDS + 1)
