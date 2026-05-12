from __future__ import annotations

from unittest.mock import MagicMock

from botocore.exceptions import ClientError

from webarchiver.storage.local_backend import LocalArtifactStorage
from webarchiver.storage.s3_backend import S3ArtifactStorage


def test_local_artifact_storage_reads_relative_and_absolute_keys(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path))

    stored = storage.put_bytes("captures/page.html", b"<html>stored</html>", "text/html")

    assert storage.get_bytes("captures/page.html") == b"<html>stored</html>"
    assert storage.get_bytes(stored.storage_key) == b"<html>stored</html>"


def test_local_artifact_storage_lists_relative_keys_and_deletes(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path))
    storage.put_bytes("captures/page.html", b"<html>stored</html>", "text/html")
    storage.put_bytes("captures/nested/other.html", b"<html>other</html>", "text/html")
    storage.put_bytes("logs/run.txt", b"run", "text/plain")

    assert storage.list_keys() == [
        str(tmp_path / "captures/nested/other.html"),
        str(tmp_path / "captures/page.html"),
        str(tmp_path / "logs/run.txt"),
    ]
    assert storage.list_keys(prefix="captures/") == [
        str(tmp_path / "captures/nested/other.html"),
        str(tmp_path / "captures/page.html"),
    ]

    storage.delete_key("captures/page.html")

    assert storage.list_keys(prefix="captures/") == [str(tmp_path / "captures/nested/other.html")]


def test_s3_artifact_storage_reads_bytes(monkeypatch) -> None:
    client = MagicMock()
    client.get_object.return_value = {"Body": MagicMock(read=MagicMock(return_value=b"stored"))}
    monkeypatch.setattr("webarchiver.storage.s3_backend.boto3.client", lambda *args, **kwargs: client)
    monkeypatch.setattr(
        "webarchiver.storage.s3_backend.get_settings",
        lambda: type(
            "Settings",
            (),
            {
                "s3_bucket": "archive-bucket",
                "s3_region": "us-east-1",
                "s3_endpoint_url": None,
                "s3_access_key_id": "key",
                "s3_secret_access_key": "secret",
                "s3_use_ssl": True,
            },
        )(),
    )

    storage = S3ArtifactStorage()

    assert storage.get_bytes("captures/page.html") == b"stored"
    client.get_object.assert_called_once_with(Bucket="archive-bucket", Key="captures/page.html")


def test_s3_artifact_storage_maps_missing_key_to_file_not_found(monkeypatch) -> None:
    client = MagicMock()
    client.get_object.side_effect = ClientError(
        {"Error": {"Code": "NoSuchKey", "Message": "missing"}},
        "GetObject",
    )
    monkeypatch.setattr("webarchiver.storage.s3_backend.boto3.client", lambda *args, **kwargs: client)
    monkeypatch.setattr(
        "webarchiver.storage.s3_backend.get_settings",
        lambda: type(
            "Settings",
            (),
            {
                "s3_bucket": "archive-bucket",
                "s3_region": "us-east-1",
                "s3_endpoint_url": None,
                "s3_access_key_id": "key",
                "s3_secret_access_key": "secret",
                "s3_use_ssl": True,
            },
        )(),
    )
    storage = S3ArtifactStorage()

    try:
        storage.get_bytes("captures/missing.html")
    except FileNotFoundError as exc:
        assert str(exc) == "captures/missing.html"
    else:
        raise AssertionError("expected FileNotFoundError")


def test_s3_artifact_storage_lists_keys_and_deletes(monkeypatch) -> None:
    client = MagicMock()
    paginator = MagicMock()
    paginator.paginate.return_value = [
        {"Contents": [{"Key": "captures/page.html"}]},
        {"Contents": [{"Key": "captures/nested/other.html"}]},
    ]
    client.get_paginator.return_value = paginator
    monkeypatch.setattr("webarchiver.storage.s3_backend.boto3.client", lambda *args, **kwargs: client)
    monkeypatch.setattr(
        "webarchiver.storage.s3_backend.get_settings",
        lambda: type(
            "Settings",
            (),
            {
                "s3_bucket": "archive-bucket",
                "s3_region": "us-east-1",
                "s3_endpoint_url": None,
                "s3_access_key_id": "key",
                "s3_secret_access_key": "secret",
                "s3_use_ssl": True,
            },
        )(),
    )
    storage = S3ArtifactStorage()

    assert storage.list_keys(prefix="captures/") == [
        "captures/page.html",
        "captures/nested/other.html",
    ]
    storage.delete_key("captures/page.html")

    client.get_paginator.assert_called_once_with("list_objects_v2")
    paginator.paginate.assert_called_once_with(Bucket="archive-bucket", Prefix="captures/")
    client.delete_object.assert_called_once_with(Bucket="archive-bucket", Key="captures/page.html")
