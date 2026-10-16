from __future__ import annotations

import json
from pathlib import Path

import pytest

from aichiver.packages.contract import read_frontend_registration
from aichiver.packages.contracts import PackageContractError
from aichiver.packages.frontend.materialize import FrontendRegistrationIdentity


def test_absent_descriptor_registers_no_frontend(tmp_path: Path) -> None:
    assert read_frontend_registration(tmp_path) is None


def test_frontend_descriptor_reads_only_the_two_needed_fields(tmp_path: Path) -> None:
    (tmp_path / "frontend.json").write_text(
        json.dumps({"name": "example", "static_root": "web", "author_note": {"anything": [1, 2, 3]}})
    )

    assert read_frontend_registration(tmp_path) == FrontendRegistrationIdentity(name="example", static_root="web")


@pytest.mark.parametrize("manifest", [
    "not JSON",
    "[]",
    "{}",
    '{"name": "example"}',
    '{"name": 1, "static_root": "web"}',
    '{"name": "example", "static_root": null}',
    '{"name": "example", "static_root": "../outside"}',
])
def test_invalid_frontend_descriptor_fails(tmp_path: Path, manifest: str) -> None:
    (tmp_path / "frontend.json").write_text(manifest)

    with pytest.raises(PackageContractError, match="frontend.json"):
        read_frontend_registration(tmp_path)
