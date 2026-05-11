from unittest.mock import MagicMock

from webarchiver.ai import extractor_generator
from webarchiver.ai.script_generator import generate_extractor, generate_script


def test_script_generator_uses_preferred_name() -> None:
    provider = MagicMock()
    provider.generate.return_value = {"script_name": "generated"}

    result = generate_script(provider, {"suggested_script_name": "generated"}, [{"url": "https://example.com"}])

    provider.generate.assert_called_once_with(
        profile={"suggested_script_name": "generated"},
        samples=[{"url": "https://example.com"}],
    )
    assert result == {"script_name": "generated"}


def test_script_generator_keeps_legacy_alias() -> None:
    assert generate_script is generate_extractor


def test_legacy_extractor_generator_module_delegates_to_script_generator() -> None:
    assert extractor_generator.generate_extractor is generate_script
