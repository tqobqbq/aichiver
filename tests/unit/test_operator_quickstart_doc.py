from pathlib import Path


def test_operator_quickstart_doc_exists() -> None:
    assert Path('/root/projects/webarchiver/docs/operator-quickstart.md').exists()
