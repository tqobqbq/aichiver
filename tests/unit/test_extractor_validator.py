from webarchiver.extract.validator import validate_extractor_source


def test_rejects_forbidden_imports_and_calls() -> None:
    source = "import os\nexec('print(1)')\n"
    errors = validate_extractor_source(source)
    assert any("Forbidden import" in error for error in errors)
    assert any("Forbidden call" in error for error in errors)


def test_accepts_simple_safe_function() -> None:
    source = "def extract(page):\n    return {'title': page.get('title')}\n"
    assert validate_extractor_source(source) == []
