from __future__ import annotations

import hashlib

import boto3

from webarchiver.settings import get_settings
from webarchiver.storage.artifacts import StoredArtifact


class S3ArtifactStorage:
    def __init__(self) -> None:
        settings = get_settings()
        self.bucket = settings.s3_bucket
        self.client = boto3.client(
            "s3",
            region_name=settings.s3_region,
            endpoint_url=settings.s3_endpoint_url,
            aws_access_key_id=settings.s3_access_key_id,
            aws_secret_access_key=settings.s3_secret_access_key,
            use_ssl=settings.s3_use_ssl,
        )

    def put_bytes(self, key: str, data: bytes, content_type: str | None = None) -> StoredArtifact:
        kwargs = {"Bucket": self.bucket, "Key": key, "Body": data}
        if content_type:
            kwargs["ContentType"] = content_type
        response = self.client.put_object(**kwargs)
        return StoredArtifact(
            storage_key=key,
            version_id=response.get("VersionId"),
            size_bytes=len(data),
            content_hash=hashlib.sha256(data).hexdigest(),
        )
