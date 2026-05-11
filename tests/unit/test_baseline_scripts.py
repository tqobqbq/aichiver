from pathlib import Path


def test_requests_baseline_script_exists() -> None:
    assert (Path(__file__).resolve().parents[2] / "scripts" / "domain" / "requests_baseline.py").exists()


def test_playwright_baseline_script_exists() -> None:
    assert (Path(__file__).resolve().parents[2] / "scripts" / "domain" / "playwright_baseline.py").exists()


def test_post_baseline_script_exists() -> None:
    assert (Path(__file__).resolve().parents[2] / "scripts" / "domain" / "post_baseline.py").exists()
