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


def test_local_artifact_storage_lists_key_pages_with_cursor(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path))
    storage.put_bytes("captures/a.html", b"a", "text/html")
    storage.put_bytes("captures/b.html", b"b", "text/html")
    storage.put_bytes("captures/c.html", b"c", "text/html")

    first = storage.list_keys_page(prefix="captures/", limit=2)
    second = storage.list_keys_page(prefix="captures/", limit=2, cursor=first["next_cursor"])

    assert first == {
        "keys": [
            str(tmp_path / "captures/a.html"),
            str(tmp_path / "captures/b.html"),
        ],
        "next_cursor": "2",
        "has_more": True,
    }
    assert second == {
        "keys": [str(tmp_path / "captures/c.html")],
        "next_cursor": None,
        "has_more": False,
    }


def test_local_artifact_storage_treats_existing_content_addressed_key_as_immutable(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path))
    key = "get-artifacts/aa/" + "a" * 64 + ".html"
    first = storage.put_bytes(key, b"original", "text/html")

    second = storage.put_bytes(key, b"replacement", "text/html")

    assert first.storage_key == second.storage_key
    assert storage.get_bytes(key) == b"original"
    assert second.size_bytes == len(b"original")


def test_local_artifact_storage_backend_capability_profile_marks_live_listing_as_non_scale_path(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path))

    profile = storage.backend_capability_profile()

    assert profile == {
        "profile": "artifact-storage-backend-capability-profile-v1",
        "backend": "local-filesystem",
        "object_store_profile": "posix-paths",
        "s3_compatible": False,
        "content_addressed_put": {
            "conditional_create": True,
            "idempotent_existing_key": True,
            "payload_digest_returned": True,
        },
        "listing": {
            "live_listing_supported": True,
            "paged_listing_supported": True,
            "live_listing_scale": "development-only",
            "recommended_billion_object_audit": "external_inventory_required",
        },
        "retention": {
            "versioning_supported": False,
            "object_lock_supported": False,
            "lifecycle_policy_supported": False,
        },
        "inventory": {
            "scheduled_inventory_supported": False,
            "inventory_manifest_formats": [],
        },
        "key_shape": {
            "returned_storage_key": "absolute_path",
            "stable_relative_key_lookup_supported": True,
        },
        "limitations": [
            "not_distributed_storage",
            "live_listing_not_suitable_for_billion_object_audit",
            "no_native_object_lock",
            "no_native_version_id",
        ],
    }


def test_s3_artifact_storage_uses_conditional_put_for_immutable_keys(monkeypatch) -> None:
    client = MagicMock()
    client.put_object.return_value = {}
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

    storage.put_bytes("get-artifacts/aa/page.html", b"stored", "text/html")

    client.put_object.assert_called_once_with(
        Bucket="archive-bucket",
        Key="get-artifacts/aa/page.html",
        Body=b"stored",
        IfNoneMatch="*",
        ContentType="text/html",
    )


def test_s3_artifact_storage_reuses_existing_key_when_conditional_put_loses_race(monkeypatch) -> None:
    client = MagicMock()
    client.put_object.side_effect = ClientError(
        {"Error": {"Code": "PreconditionFailed", "Message": "already exists"}},
        "PutObject",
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

    stored = storage.put_bytes("get-artifacts/aa/page.html", b"stored", "text/html")

    assert stored.storage_key == "get-artifacts/aa/page.html"
    assert stored.version_id is None
    assert stored.size_bytes == len(b"stored")


def test_s3_artifact_storage_backend_capability_profile_marks_s3_compatible_inventory_path(monkeypatch) -> None:
    client = MagicMock()
    monkeypatch.setattr("webarchiver.storage.s3_backend.boto3.client", lambda *args, **kwargs: client)
    monkeypatch.setattr(
        "webarchiver.storage.s3_backend.get_settings",
        lambda: type(
            "Settings",
            (),
            {
                "s3_bucket": "archive-bucket",
                "s3_region": "us-east-1",
                "s3_endpoint_url": "https://ozone.example.invalid",
                "s3_access_key_id": "key",
                "s3_secret_access_key": "secret",
                "s3_use_ssl": True,
            },
        )(),
    )
    storage = S3ArtifactStorage()

    profile = storage.backend_capability_profile()

    assert profile == {
        "profile": "artifact-storage-backend-capability-profile-v1",
        "backend": "s3-compatible",
        "object_store_profile": "s3-api",
        "bucket": "archive-bucket",
        "endpoint_url_configured": True,
        "s3_compatible": True,
        "content_addressed_put": {
            "conditional_create": True,
            "idempotent_existing_key": True,
            "payload_digest_returned": True,
        },
        "listing": {
            "live_listing_supported": True,
            "paged_listing_supported": True,
            "live_listing_scale": "bounded-prefix-only",
            "recommended_billion_object_audit": "scheduled_inventory_manifest",
        },
        "retention": {
            "versioning_supported": "provider-dependent",
            "object_lock_supported": "provider-dependent",
            "lifecycle_policy_supported": "provider-dependent",
        },
        "inventory": {
            "scheduled_inventory_supported": "provider-dependent",
            "inventory_manifest_formats": ["parquet", "orc", "csv"],
        },
        "key_shape": {
            "returned_storage_key": "object_key",
            "stable_relative_key_lookup_supported": True,
        },
        "limitations": [
            "capabilities_not_live_probed",
            "provider_may_not_support_s3_inventory",
            "live_list_objects_not_suitable_for_full_billion_object_audit",
        ],
    }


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


def test_s3_artifact_storage_lists_key_page_with_continuation_token(monkeypatch) -> None:
    client = MagicMock()
    client.list_objects_v2.return_value = {
        "Contents": [{"Key": "captures/page.html"}],
        "NextContinuationToken": "next-token",
        "IsTruncated": True,
    }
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

    page = storage.list_keys_page(prefix="captures/", limit=25, cursor="cursor-token")

    assert page == {
        "keys": ["captures/page.html"],
        "next_cursor": "next-token",
        "has_more": True,
    }
    client.list_objects_v2.assert_called_once_with(
        Bucket="archive-bucket",
        Prefix="captures/",
        MaxKeys=25,
        ContinuationToken="cursor-token",
    )
