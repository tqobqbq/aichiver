from pathlib import Path
from unittest.mock import patch

import pytest

from webarchiver.site_ai.script_generation import (
    DEFAULT_GENERATED_DIR,
    _generate_script_from_plan,
    generate_script_file,
)


def test_generate_script_file_returns_generated_path() -> None:
    with patch('webarchiver.site_ai.script_generation.write_script_template') as mock_write:
        mock_write.side_effect = lambda **kwargs: kwargs['file_path']

        path = generate_script_file('tmp_generated_example')

    assert path.startswith(str(DEFAULT_GENERATED_DIR))
    assert path.endswith('tmp_generated_example.py')


def test_generate_script_from_plan_needs_no_transport_field() -> None:
    with patch('webarchiver.site_ai.script_generation.write_script_template') as mock_write:
        mock_write.side_effect = lambda **kwargs: kwargs['file_path']

        result = _generate_script_from_plan(
            {
                'script_name': 'tmp_generated_plan',
                'script_tables': ['tmp_generated_plan_records'],
                'template_hints': {},
            }
        )

    assert result['script_name'] == 'tmp_generated_plan'
    assert result['script_path'].endswith('tmp_generated_plan.py')


def test_generate_script_file_rejects_url_path_bias_hints() -> None:
    with patch('webarchiver.site_ai.script_generation.write_script_template') as mock_write:
        mock_write.side_effect = lambda **kwargs: kwargs['file_path']

        with pytest.raises(ValueError, match="URL path bias template hints"):
            generate_script_file(
                'tmp_generated_logic',
                extra_logic={'thread_bias': True, 'article_bias': True},
            )

    mock_write.assert_not_called()


def test_generate_script_file_injects_default_allowed_capability_policy() -> None:
    with patch('webarchiver.site_ai.script_generation.write_script_template') as mock_write:
        mock_write.side_effect = lambda **kwargs: kwargs['file_path']

        generate_script_file('tmp_generated_policy')

    policy = mock_write.call_args.kwargs['extra_logic']['capability_policy']
    assert policy['policy_version'] == '2026-07-25.1'
    assert policy['status'] == 'allowed'
    assert policy['requested_capabilities'] == ['requests_fetch']
    assert policy['required_capabilities'] == ['requests_fetch']
    assert policy['missing_required_capabilities'] == []
    assert policy['checks']['required_capabilities_declared'] is True


def test_generate_script_file_declares_structured_extraction_when_schema_present() -> None:
    with patch('webarchiver.site_ai.script_generation.write_script_template') as mock_write:
        mock_write.side_effect = lambda **kwargs: kwargs['file_path']

        generate_script_file(
            'tmp_generated_extraction_policy',
            extra_logic={
                'extraction_schema': {
                    'record_type': 'article',
                    'fields': [],
                    'key_fields': [],
                }
            },
        )

    policy = mock_write.call_args.kwargs['extra_logic']['capability_policy']
    assert policy['requested_capabilities'] == ['requests_fetch', 'extract_structured']
    assert policy['required_capabilities'] == ['requests_fetch', 'extract_structured']
    assert policy['missing_required_capabilities'] == []


def test_generate_script_file_capability_policy_exposes_runtime_mapping_evidence() -> None:
    with patch('webarchiver.site_ai.script_generation.write_script_template') as mock_write:
        mock_write.side_effect = lambda **kwargs: kwargs['file_path']

        generate_script_file('tmp_generated_runtime_policy')

    policy = mock_write.call_args.kwargs['extra_logic']['capability_policy']
    assert policy['requested_capabilities'] == ['requests_fetch']
    assert policy['runtime_capabilities'] == ['requests_fetch']
    assert policy['runtime_policy_version']
    assert policy['runtime_capability_decision']['decision'] == 'allow'
    assert policy['runtime_capability_decision']['requested_capabilities'] == ['requests_fetch']


def test_generated_schema_declaration_is_non_runtime_evidence() -> None:
    with patch('webarchiver.site_ai.script_generation.write_script_template') as mock_write:
        mock_write.side_effect = lambda **kwargs: kwargs['file_path']

        generate_script_file(
            'tmp_generated_schema_policy',
            extra_logic={
                'capability_policy': {
                    'status': 'allowed',
                    'requested_capabilities': ['requests_fetch', 'schema_declaration'],
                },
            },
        )

    policy = mock_write.call_args.kwargs['extra_logic']['capability_policy']
    assert policy['runtime_capabilities'] == ['requests_fetch']
    assert policy['non_runtime_capabilities'] == ['schema_declaration']
    assert policy['runtime_capability_decision']['requested_capabilities'] == ['requests_fetch']


def test_generate_script_file_rejects_blocked_capability_policy() -> None:
    blocked_policy = {
        'status': 'blocked',
        'failures': ['unsupported capability: filesystem_write'],
    }

    with patch('webarchiver.site_ai.script_generation.write_script_template') as mock_write, pytest.raises(
        ValueError,
        match='capability_policy must be allowed',
    ):
        generate_script_file(
            'tmp_generated_blocked',
            extra_logic={'capability_policy': blocked_policy},
        )

    mock_write.assert_not_called()


def test_generate_script_file_revalidates_explicit_capability_policy() -> None:
    forged_policy = {
        'status': 'allowed',
        'requested_capabilities': [],
    }

    with patch('webarchiver.site_ai.script_generation.write_script_template') as mock_write, pytest.raises(
        ValueError,
        match='capability_policy must be allowed',
    ):
        generate_script_file(
            'tmp_generated_forged',
            extra_logic={'capability_policy': forged_policy},
        )

    mock_write.assert_not_called()


def test_generate_script_file_uses_configured_generated_dir(tmp_path) -> None:
    configured_dir = tmp_path / 'generated'

    with patch('webarchiver.site_ai.script_generation.get_settings', create=True) as mock_get_settings, patch(
        'webarchiver.site_ai.script_generation.write_script_template'
    ) as mock_write:
        mock_get_settings.return_value = type('Settings', (), {'generated_scripts_dir': str(configured_dir)})()
        mock_write.side_effect = lambda **kwargs: kwargs['file_path']

        path = generate_script_file('configured_example')

    assert Path(path).parent == configured_dir


@pytest.mark.parametrize(
    ("name", "tables", "message"),
    [
        ("../escape", None, "script_name must be a safe Python identifier"),
        (
            "safe_name",
            ["safe_table", "../escape"],
            "script_tables must contain safe Python identifiers",
        ),
    ],
)
def test_generate_script_file_rejects_unsafe_generated_inputs(name: str, tables: list[str] | None, message: str) -> None:
    with patch('webarchiver.site_ai.script_generation.write_script_template') as mock_write, pytest.raises(ValueError, match=message):
        generate_script_file(name, script_tables=tables)

    mock_write.assert_not_called()
