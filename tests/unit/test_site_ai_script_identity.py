from __future__ import annotations

import pytest

from webarchiver.site_ai.script_identity import (
    SiteScriptIdentityError,
    decode_site_script_id,
    encode_site_script_id,
    site_script_id_from_path,
)


def test_package_script_id_zero_is_valid_identity() -> None:
    assert encode_site_script_id(0, 0) == 0
    assert encode_site_script_id(0, 7) == 7
    assert decode_site_script_id(7) == (0, 7)


def test_site_script_identity_uses_script_id_directory(tmp_path) -> None:
    script_path = tmp_path / "site_packages" / "0" / "7.py"
    script_path.parent.mkdir(parents=True)
    script_path.write_text("# crawler\n", encoding="utf-8")

    assert site_script_id_from_path(script_path) == 7


def test_package_script_identity_rejects_negative_script_id() -> None:
    with pytest.raises(SiteScriptIdentityError, match="package_script_id must be non-negative"):
        encode_site_script_id(-1, 0)
