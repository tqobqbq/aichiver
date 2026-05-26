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

    def object_lock_metadata(self, key: str) -> dict[str, object]:
        retention: dict[str, object] = {}
        legal_hold: dict[str, object] = {}
        error_kinds: list[str] = []
        try:
            retention_response = self.client.get_object_retention(Bucket=self.bucket, Key=key)
            raw_retention = retention_response.get("Retention")
            if isinstance(raw_retention, dict):
                retention = raw_retention
        except ClientError as exc:
            error_code = str(exc.response.get("Error", {}).get("Code", ""))
            if error_code in {"404", "NoSuchKey", "NotFound"}:
                raise FileNotFoundError(key) from exc
            error_kinds.append(_s3_object_lock_error_kind(error_code))
        try:
            legal_hold_response = self.client.get_object_legal_hold(Bucket=self.bucket, Key=key)
            raw_legal_hold = legal_hold_response.get("LegalHold")
            if isinstance(raw_legal_hold, dict):
                legal_hold = raw_legal_hold
        except ClientError as exc:
            error_code = str(exc.response.get("Error", {}).get("Code", ""))
            if error_code in {"404", "NoSuchKey", "NotFound"}:
                raise FileNotFoundError(key) from exc
            error_kinds.append(_s3_object_lock_error_kind(error_code))
        retention_mode = retention.get("Mode")
        legal_hold_status = legal_hold.get("Status")
        retain_until_date = retention.get("RetainUntilDate")
        covered = bool(retention_mode) or legal_hold_status == "ON"
        if covered:
            verification_status = "retention_or_legal_hold_present"
            object_lock_status = "covered"
        elif error_kinds:
            verification_status = "object_lock_metadata_missing"
            object_lock_status = "missing"
        else:
            verification_status = "object_lock_metadata_missing"
            object_lock_status = "missing"
        return {
            "profile": "s3-object-lock-object-metadata-v1",
            "backend": "s3-compatible",
            "object_lock_supported": True,
            "verification_status": verification_status,
            "object_lock_status": object_lock_status,
            "retention_mode": str(retention_mode).lower() if isinstance(retention_mode, str) else None,
            "retain_until_date": retain_until_date.isoformat() if hasattr(retain_until_date, "isoformat") else None,
            "legal_hold_status": str(legal_hold_status).lower() if isinstance(legal_hold_status, str) else None,
            "error_kind": "+".join(sorted(set(error_kinds)))[:80] if error_kinds else None,
        }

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


def _s3_object_lock_error_kind(error_code: str) -> str:
    normalized = error_code.strip() or "unknown_client_error"
    if normalized in {"NoSuchObjectLockConfiguration", "ObjectLockConfigurationNotFoundError"}:
        return "object_lock_not_configured"
    if normalized in {"NotImplemented", "NotSupported", "XNotImplemented"}:
        return "object_lock_not_supported"
    if normalized in {"AccessDenied", "Forbidden", "403"}:
        return "access_denied"
    return normalized[:80]
