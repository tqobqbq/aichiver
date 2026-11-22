"""Authoring experiment regression: module help includes usable record shapes."""
from aichiver.authoring.sdk_reference import sdk_reference


def test_module_help_exposes_mapping_and_attribute_record_contracts():
    accounts = sdk_reference("auth")
    assert accounts["types"]["types.AccountInfo"].startswith("dict {")
    assert "name:" in accounts["types"]["types.AccountInfo"]
    assert "value['field']" in accounts["record_access"]
    periodic = sdk_reference("periodic")
    assert "enabled:" in periodic["types"]["types.PeriodicPlanView"]
    assert not periodic["types"]["types.PeriodicPlanView"].startswith("dict ")
    assert "value.field" in periodic["record_access"]


def test_qualified_help_only_includes_records_used_by_that_function():
    accounts = sdk_reference("auth.list_accounts")
    assert set(accounts["types"]) == {"types.AccountInfo"}
    assert "types.Credentials" in sdk_reference("auth")["types"]


def test_all_public_records_can_be_described_including_builtin_exception_constructors():
    from aichiver.authoring.sdk_reference import _record_types

    for name in _record_types():
        reference = sdk_reference(f"types.{name}")
        assert f"types.{name}" in reference["interfaces"]
    assert sdk_reference("types.ContentDecodingError")["interfaces"]["types.ContentDecodingError"] == "(*args)"


def test_testing_help_exposes_operations_without_host_setup():
    reference=sdk_reference('testing')
    assert 'testing.sandbox' in reference['interfaces']
    assert 'packfile_bytes' in reference['details']['testing.Sandbox.storage_stats']
    assert 'scheduler' in reference['details']['testing.Sandbox.call']
    assert 'application data' in reference['semantics']
    assert set(sdk_reference('testing.Sandbox.frontend')['interfaces'])=={'testing.Sandbox.frontend'}
