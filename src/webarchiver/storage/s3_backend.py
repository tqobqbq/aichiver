from __future__ import annotations

import hashlib

import boto3
from botocore.exceptions import ClientError

from webarchiver.settings import get_settings
from webarchiver.storage.artifacts import StoredArtifact


class S3ArtifactStorage:
    def __init__(self) -> None:
        settings = get_settings()
        self.bucket = settings.s3_bucket
        self.endpoint_url_configured = bool(settings.s3_endpoint_url)
        self.client = boto3.client(
            "s3",
            region_name=settings.s3_region,
            endpoint_url=settings.s3_endpoint_url,
            aws_access_key_id=settings.s3_access_key_id,
            aws_secret_access_key=settings.s3_secret_access_key,
            use_ssl=settings.s3_use_ssl,
        )

    def put_bytes(self, key: str, data: bytes, content_type: str | None = None) -> StoredArtifact:
        content_hash = hashlib.sha256(data).hexdigest()
        kwargs = {"Bucket": self.bucket, "Key": key, "Body": data, "IfNoneMatch": "*"}
        if content_type:
            kwargs["ContentType"] = content_type
        try:
            response = self.client.put_object(**kwargs)
        except ClientError as exc:
            error_code = str(exc.response.get("Error", {}).get("Code", ""))
            if error_code in {"412", "PreconditionFailed"}:
                return StoredArtifact(
                    storage_key=key,
                    version_id=None,
                    size_bytes=len(data),
                    content_hash=content_hash,
                )
            raise
        return StoredArtifact(
            storage_key=key,
            version_id=response.get("VersionId"),
            size_bytes=len(data),
            content_hash=content_hash,
        )

    def get_bytes(self, key: str) -> bytes:
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            error_code = str(exc.response.get("Error", {}).get("Code", ""))
            if error_code in {"404", "NoSuchKey", "NotFound"}:
                raise FileNotFoundError(key) from exc
            raise
        return response["Body"].read()

    def list_keys(self, prefix: str | None = None) -> list[str]:
        paginator = self.client.get_paginator("list_objects_v2")
        kwargs = {"Bucket": self.bucket}
        if prefix:
            kwargs["Prefix"] = prefix
        keys: list[str] = []
        for page in paginator.paginate(**kwargs):
            for item in page.get("Contents", []):
                key = item.get("Key")
                if isinstance(key, str):
                    keys.append(key)
        return keys

    def list_keys_page(self, *, prefix: str | None = None, limit: int = 100, cursor: str | None = None) -> dict[str, object]:
        if limit <= 0:
            raise ValueError("limit must be positive")
        kwargs = {"Bucket": self.bucket, "MaxKeys": limit}
        if prefix:
            kwargs["Prefix"] = prefix
        if cursor:
            kwargs["ContinuationToken"] = cursor
        page = self.client.list_objects_v2(**kwargs)
        keys = [item["Key"] for item in page.get("Contents", []) if isinstance(item.get("Key"), str)]
        next_cursor = page.get("NextContinuationToken")
        return {
            "keys": keys,
            "next_cursor": next_cursor if isinstance(next_cursor, str) and next_cursor else None,
            "has_more": bool(page.get("IsTruncated")),
        }

    def delete_key(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)

    def backend_capability_profile(self) -> dict[str, object]:
        return {
            "profile": "artifact-storage-backend-capability-profile-v1",
            "backend": "s3-compatible",
            "object_store_profile": "s3-api",
            "bucket": self.bucket,
            "endpoint_url_configured": self.endpoint_url_configured,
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
