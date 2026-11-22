from pathlib import Path

import pytest

from aichiver.package_ui import Field, Frontend, HomePage, SettingsPage


def frontend(field: Field) -> Frontend:
    return Frontend(
        root=Path("."),
        title="Settings",
        home=HomePage(load=lambda: {}),
        settings=SettingsPage(fields=(field,), load=lambda: {}, save_action="save"),
    )


@pytest.mark.parametrize("kind", ["integer", "number"])
def test_optional_numeric_blank_is_null(kind):
    ui = frontend(Field("limit", "Limit", kind=kind, minimum=1, maximum=10))
    assert ui.validate_settings({"limit": None}) == {"limit": None}
    assert ui.validate_settings({"limit": 3}) == {"limit": 3}


@pytest.mark.parametrize("kind", ["integer", "number"])
def test_required_numeric_blank_is_invalid(kind):
    ui = frontend(Field("limit", "Limit", kind=kind, required=True))
    with pytest.raises(ValueError, match="invalid value for limit"):
        ui.validate_settings({"limit": None})


@pytest.mark.parametrize("kind", ["text", "password", "boolean", "lines", "select"])
def test_other_optional_fields_do_not_accept_null(kind):
    ui = frontend(Field("value", "Value", kind=kind))
    with pytest.raises(ValueError, match="invalid value for value"):
        ui.validate_settings({"value": None})


@pytest.mark.parametrize("value", [True, False, "2", 0, 11, float("inf"), float("nan")])
@pytest.mark.parametrize("kind", ["integer", "number"])
def test_numeric_types_bounds_and_finiteness_remain_enforced(kind, value):
    ui = frontend(Field("limit", "Limit", kind=kind, minimum=1, maximum=10))
    with pytest.raises(ValueError, match="invalid value for limit"):
        ui.validate_settings({"limit": value})


def test_integer_and_number_keep_their_distinct_types():
    with pytest.raises(ValueError, match="invalid value for value"):
        frontend(Field("value", "Value", kind="integer")).validate_settings({"value": 1.5})
    assert frontend(Field("value", "Value", kind="number")).validate_settings({"value": 1.5}) == {"value": 1.5}


def test_required_boolean_accepts_an_explicit_false():
    assert frontend(Field("enabled", "Enabled", kind="boolean", required=True)).validate_settings(
        {"enabled": False}
    ) == {"enabled": False}


@pytest.mark.parametrize("payload", [{}, {"limit": None, "extra": 1}, None])
def test_complete_declared_field_set_is_still_required(payload):
    with pytest.raises(ValueError, match="send exactly the declared settings fields"):
        frontend(Field("limit", "Limit", kind="number")).validate_settings(payload)
