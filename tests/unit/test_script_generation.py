from pathlib import Path
from unittest.mock import patch

from webarchiver.application.script_generation import DEFAULT_GENERATED_DIR, generate_script_file


def test_generate_script_file_returns_generated_path() -> None:
    path = generate_script_file('tmp_generated_example', 'webarchiver.capture.requests_capture.fetch_url')
    assert path.startswith(str(DEFAULT_GENERATED_DIR))
    assert path.endswith('tmp_generated_example.py')


def test_generate_script_file_supports_extra_logic() -> None:
    path = generate_script_file(
        'tmp_generated_logic',
        'webarchiver.capture.requests_capture.fetch_url',
        extra_logic={'thread_bias': True, 'article_bias': True},
    )
    assert path.endswith('tmp_generated_logic.py')


def test_generate_script_file_uses_configured_generated_dir(tmp_path) -> None:
    configured_dir = tmp_path / 'generated'

    with patch('webarchiver.application.script_generation.get_settings', create=True) as mock_get_settings, patch(
        'webarchiver.application.script_generation.write_script_template'
    ) as mock_write:
        mock_get_settings.return_value = type('Settings', (), {'generated_scripts_dir': str(configured_dir)})()
        mock_write.side_effect = lambda **kwargs: kwargs['file_path']

        path = generate_script_file('configured_example', 'webarchiver.capture.requests_capture.fetch_url')

    assert Path(path).parent == configured_dir
