from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from webarchiver.api.app import create_app
from webarchiver.api.runtime_site_ai import SiteAiReviewService


def _fake_package(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(id=7, package_path=str(tmp_path))


def _service() -> SiteAiReviewService:
    return SiteAiReviewService(generation_service=MagicMock())


def _populate(tmp_path: Path) -> None:
    (tmp_path / "1.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    (tmp_path / "router.py").write_text("ROUTES = []\n", encoding="utf-8")
    (tmp_path / "reviews").mkdir()
    (tmp_path / "reviews" / "update_notes.md").write_text("note", encoding="utf-8")


def test_list_package_files_walks_package_dir(tmp_path: Path) -> None:
    _populate(tmp_path)
    service = _service()

    with patch("webarchiver.api.runtime_site_ai._package", return_value=_fake_package(tmp_path)):
        payload = service.list_package_files(MagicMock(), package_id=7)

    assert payload["package_id"] == 7
    paths = [item["path"] for item in payload["items"]]
    assert paths == ["1.py", "reviews/update_notes.md", "router.py"]
    assert all(item["size"] > 0 for item in payload["items"])


def test_read_package_file_returns_content(tmp_path: Path) -> None:
    _populate(tmp_path)
    service = _service()

    with patch("webarchiver.api.runtime_site_ai._package", return_value=_fake_package(tmp_path)):
        payload = service.read_package_file(MagicMock(), package_id=7, relative_path="reviews/update_notes.md")

    assert payload["content"] == "note"
    assert payload["path"] == "reviews/update_notes.md"
    assert payload["truncated"] is False


@pytest.mark.parametrize(
    "attack",
    ["../secret.txt", "..", "/etc/passwd", "reviews/../../secret.txt", ""],
)
def test_read_package_file_rejects_path_traversal(tmp_path: Path, attack: str) -> None:
    _populate(tmp_path)
    (tmp_path.parent / "secret.txt").write_text("leak", encoding="utf-8")
    service = _service()

    with patch("webarchiver.api.runtime_site_ai._package", return_value=_fake_package(tmp_path)):
        with pytest.raises(LookupError):
            service.read_package_file(MagicMock(), package_id=7, relative_path=attack)


def test_read_package_file_rejects_symlink_escape(tmp_path: Path) -> None:
    _populate(tmp_path)
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("leak", encoding="utf-8")
    (tmp_path / "link.txt").symlink_to(outside)
    service = _service()

    with patch("webarchiver.api.runtime_site_ai._package", return_value=_fake_package(tmp_path)):
        with pytest.raises(LookupError):
            service.read_package_file(MagicMock(), package_id=7, relative_path="link.txt")


def test_read_package_file_missing_raises_lookup(tmp_path: Path) -> None:
    service = _service()

    with patch("webarchiver.api.runtime_site_ai._package", return_value=_fake_package(tmp_path)):
        with pytest.raises(LookupError):
            service.read_package_file(MagicMock(), package_id=7, relative_path="missing.py")


def test_package_file_routes_roundtrip(tmp_path: Path) -> None:
    _populate(tmp_path)
    client = TestClient(create_app())

    with patch("webarchiver.api.runtime_site_ai._package", return_value=_fake_package(tmp_path)):
        listing = client.get("/api/site-ai/packages/7/files")
        assert listing.status_code == 200
        assert [item["path"] for item in listing.json()["items"]] == [
            "1.py",
            "reviews/update_notes.md",
            "router.py",
        ]

        detail = client.get("/api/site-ai/packages/7/files/reviews/update_notes.md")
        assert detail.status_code == 200
        assert detail.json()["content"] == "note"

        missing = client.get("/api/site-ai/packages/7/files/nope.py")
        assert missing.status_code == 404


def test_package_file_routes_404_for_unknown_package() -> None:
    client = TestClient(create_app())

    with patch("webarchiver.api.runtime_site_ai._package", side_effect=LookupError("nope")):
        response = client.get("/api/site-ai/packages/999/files")

    assert response.status_code == 404
