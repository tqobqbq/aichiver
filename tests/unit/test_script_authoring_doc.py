from pathlib import Path


def test_script_authoring_doc_exists() -> None:
    assert Path('/root/projects/webarchiver/docs/script-authoring.md').exists()
