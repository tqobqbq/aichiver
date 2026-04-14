from pathlib import Path


def test_example_script_exists() -> None:
    assert Path('/root/projects/webarchiver/scripts/domain/example_com.py').exists()
