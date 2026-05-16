from pathlib import Path
from unittest.mock import patch

import pytest

from webarchiver.application.script_generation import DEFAULT_GENERATED_DIR, generate_script_file


def test_generate_script_file_returns_generated_path() -> None:
    with patch('webarchiver.application.script_generation.write_script_template') as mock_write:
        mock_write.side_effect = lambda **kwargs: kwargs['file_path']

        path = generate_script_file('tmp_generated_example', 'webarchiver.capture.requests_capture.fetch_url')

    assert path.startswith(str(DEFAULT_GENERATED_DIR))
    assert path.endswith('tmp_generated_example.py')


def test_generate_script_file_supports_extra_logic() -> None:
    with patch('webarchiver.application.script_generation.write_script_template') as mock_write:
        mock_write.side_effect = lambda **kwargs: kwargs['file_path']

        path = generate_script_file(
            'tmp_generated_logic',
            'webarchiver.capture.requests_capture.fetch_url',
            extra_logic={'thread_bias': True, 'article_bias': True},
        )

    assert path.endswith('tmp_generated_logic.py')


def test_generate_script_file_injects_default_allowed_capability_policy() -> None:
    with patch('webarchiver.application.script_generation.write_script_template') as mock_write:
        mock_write.side_effect = lambda **kwargs: kwargs['file_path']

        generate_script_file('tmp_generated_policy', 'webarchiver.capture.requests_capture.fetch_url')

    policy = mock_write.call_args.kwargs['extra_logic']['capability_policy']
    assert policy['status'] == 'allowed'
    assert policy['requested_capabilities'] == ['http_get']
    assert policy['checks']['transport_allowed'] is True
    assert policy['checks']['transport_capabilities_declared'] is True


def test_generate_script_file_capability_policy_exposes_runtime_mapping_evidence() -> None:
    with patch('webarchiver.application.script_generation.write_script_template') as mock_write:
        mock_write.side_effect = lambda **kwargs: kwargs['file_path']

        generate_script_file('tmp_generated_runtime_policy', 'webarchiver.capture.requests_capture.fetch_url')

    policy = mock_write.call_args.kwargs['extra_logic']['capability_policy']
    assert policy['requested_capabilities'] == ['http_get']
    assert policy['runtime_capabilities'] == ['requests_fetch']
    assert policy['runtime_capability_mapping'] == [
        {'generated_capability': 'http_get', 'runtime_capability': 'requests_fetch'}
    ]
    assert policy['runtime_policy_version']
    assert policy['runtime_capability_decision']['decision'] == 'allow'
    assert policy['runtime_capability_decision']['requested_capabilities'] == ['requests_fetch']


def test_generated_schema_declaration_is_non_runtime_evidence() -> None:
    with patch('webarchiver.application.script_generation.write_script_template') as mock_write:
        mock_write.side_effect = lambda **kwargs: kwargs['file_path']

        generate_script_file(
            'tmp_generated_schema_policy',
            'webarchiver.capture.requests_capture.fetch_url',
            extra_logic={
                'capability_policy': {
                    'status': 'allowed',
                    'requested_capabilities': ['http_get', 'schema_declaration'],
                    'allowed_capabilities': ['http_get', 'schema_declaration'],
                    'blocked_capabilities': [],
                    'required_transport_capabilities': ['http_get'],
                    'missing_transport_capabilities': [],
                    'checks': {
                        'transport_allowed': True,
                        'requested_capabilities_supported': True,
                        'transport_capabilities_declared': True,
                        'script_name_safe': True,
                        'script_tables_safe': True,
                    },
                    'failures': [],
                },
            },
        )

    policy = mock_write.call_args.kwargs['extra_logic']['capability_policy']
    assert policy['runtime_capabilities'] == ['requests_fetch']
    assert policy['non_runtime_capabilities'] == ['schema_declaration']
    assert policy['runtime_capability_mapping'] == [
        {'generated_capability': 'http_get', 'runtime_capability': 'requests_fetch'},
        {'generated_capability': 'schema_declaration', 'runtime_capability': None},
    ]
    assert policy['runtime_capability_decision']['requested_capabilities'] == ['requests_fetch']


def test_generate_script_file_rejects_blocked_capability_policy() -> None:
    blocked_policy = {
        'status': 'blocked',
        'failures': ['unsupported capability: filesystem_write'],
    }

    with patch('webarchiver.application.script_generation.write_script_template') as mock_write, pytest.raises(
        ValueError,
        match='capability_policy must be allowed',
    ):
        generate_script_file(
            'tmp_generated_blocked',
            'webarchiver.capture.requests_capture.fetch_url',
            extra_logic={'capability_policy': blocked_policy},
        )

    mock_write.assert_not_called()


def test_generate_script_file_revalidates_explicit_capability_policy() -> None:
    forged_policy = {
        'status': 'allowed',
        'requested_capabilities': [],
    }

    with patch('webarchiver.application.script_generation.write_script_template') as mock_write, pytest.raises(
        ValueError,
        match='capability_policy must be allowed',
    ):
        generate_script_file(
            'tmp_generated_forged',
            'webarchiver.capture.requests_capture.fetch_url',
            extra_logic={'capability_policy': forged_policy},
        )

    mock_write.assert_not_called()


def test_generate_script_file_uses_configured_generated_dir(tmp_path) -> None:
    configured_dir = tmp_path / 'generated'

    with patch('webarchiver.application.script_generation.get_settings', create=True) as mock_get_settings, patch(
        'webarchiver.application.script_generation.write_script_template'
    ) as mock_write:
        mock_get_settings.return_value = type('Settings', (), {'generated_scripts_dir': str(configured_dir)})()
        mock_write.side_effect = lambda **kwargs: kwargs['file_path']

        path = generate_script_file('configured_example', 'webarchiver.capture.requests_capture.fetch_url')

    assert Path(path).parent == configured_dir


@pytest.mark.parametrize(
    ("name", "transport", "tables", "message"),
    [
        ("../escape", "webarchiver.capture.requests_capture.fetch_url", None, "script_name must be a safe Python identifier"),
        ("safe_name", "os.system", None, "transport must be an allowed generated-script transport"),
        (
            "safe_name",
            "webarchiver.capture.requests_capture.fetch_url",
            ["safe_table", "../escape"],
            "script_tables must contain safe Python identifiers",
        ),
    ],
)
def test_generate_script_file_rejects_unsafe_generated_inputs(name: str, transport: str, tables: list[str] | None, message: str) -> None:
    with patch('webarchiver.application.script_generation.write_script_template') as mock_write, pytest.raises(ValueError, match=message):
        generate_script_file(name, transport, script_tables=tables)

    mock_write.assert_not_called()
