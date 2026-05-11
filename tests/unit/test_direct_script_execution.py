from webarchiver.application.archive_service import ArchiveService


def test_capture_url_with_script_exists() -> None:
    service = ArchiveService()
    assert callable(service.capture_url_with_script)
