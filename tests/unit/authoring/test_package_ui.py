import asyncio
import json

import pytest

from aichiver.authoring.sdk_reference import sdk_reference
from aichiver.package_ui import Field, Frontend, HomePage, SettingsPage, initialize


def test_help_validation_and_non_overwriting_initialization(tmp_path):
    ui = Frontend(root=tmp_path, title="Example", home=HomePage(lambda: {}), settings=SettingsPage(
        fields=[Field("count", "Count", "integer", minimum=1), Field("enabled", "Enabled", "boolean")],
        load=lambda: {"count": 1, "enabled": False}, save_action="save_settings"))
    assert ui.validate_settings({"count": 2, "enabled": False}) == {"count": 2, "enabled": False}
    for value in ({"count": True, "enabled": False}, {"count": 0, "enabled": False}, {"count": 3}):
        with pytest.raises(ValueError):
            ui.validate_settings(value)
    assert asyncio.run(ui.read(path="custom", query={})) is None
    help = sdk_reference("ui")
    assert "ui.Frontend.read" in help["interfaces"]
    assert "OPERATIONS.md" in help["semantics"]
    initialize(tmp_path, name="shared-ui")
    old = (tmp_path / "web/ui.js").read_bytes()
    with pytest.raises(ValueError, match="overwrite"):
        initialize(tmp_path, name="replacement")
    assert (tmp_path / "web/ui.js").read_bytes() == old
    assert json.loads((tmp_path / "frontend.json").read_text())["name"] == "shared-ui"
