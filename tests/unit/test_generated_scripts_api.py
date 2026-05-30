from __future__ import annotations

import pytest

from webarchiver.api import routes_generated_scripts


def test_create_generated_script_rejects_non_list_samples() -> None:
    with pytest.raises(Exception) as exc_info:
        routes_generated_scripts.create_generated_script({"samples": "bad"}, db=object())

    assert getattr(exc_info.value, "status_code", None) == 400
    assert getattr(exc_info.value, "detail", None) == "samples must be a list"
