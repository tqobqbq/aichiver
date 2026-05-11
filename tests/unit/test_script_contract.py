from pathlib import Path


def test_example_script_exists() -> None:
    assert (Path(__file__).resolve().parents[2] / "scripts" / "domain" / "example_com.py").exists()
