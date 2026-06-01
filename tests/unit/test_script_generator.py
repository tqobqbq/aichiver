from unittest.mock import MagicMock

from webarchiver.site_ai.script_generator import generate_script


def test_script_generator_uses_preferred_name() -> None:
    provider = MagicMock()
    provider.generate.return_value = {"script_name": "generated"}

    result = generate_script(provider, {"suggested_script_name": "generated"}, [{"url": "https://example.com"}])

    provider.generate.assert_called_once_with(
        profile={"suggested_script_name": "generated"},
        samples=[{"url": "https://example.com"}],
    )
    assert result == {"script_name": "generated"}
