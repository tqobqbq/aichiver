from __future__ import annotations

from datetime import UTC, datetime
import gzip
import hashlib
import json
import struct
from types import SimpleNamespace
from urllib.parse import urlsplit

from webarchiver.db.codebooks import content_type_codes, request_method_codes, scheme_codes
from webarchiver.db.models import ApexDomain, FullDomain, GetArtifact, PendingNetworkResponse, PostArtifact, Url
from webarchiver.scheduler.domain_identity import extract_domain_parts
from webarchiver.storage.factory import build_artifact_storage
from webarchiver.storage.payload_contract import artifact_payload_columns, artifact_payload_contract

PENDING_RESPONSE_BODY_ENVELOPE_MAGIC = b"WEBARCHIVER-PENDING-BODY\x00"
_PENDING_RESPONSE_BODY_MIN_COMPRESS_BYTES = 1024
_PENDING_RESPONSE_BODY_EXTERNAL_SHARD_COUNT = 1024

try:  # pragma: no cover - exercised through codec functions when dependency is installed
    import brotli as _brotli_module
except ImportError:  # pragma: no cover
    _brotli_module = None

try:  # pragma: no cover - exercised through codec functions when dependency is installed
    import zstandard as _zstandard_module
except ImportError:  # pragma: no cover
    _zstandard_module = None


def _brotli_compress(data: bytes) -> bytes:
    if _brotli_module is None:
        raise RuntimeError("brotli codec is not available")
    return _brotli_module.compress(data, quality=5)


def _brotli_decompress(data: bytes) -> bytes:
    if _brotli_module is None:
        raise RuntimeError("brotli codec is not available")
    return _brotli_module.decompress(data)


def _zstd_compress(data: bytes) -> bytes:
    if _zstandard_module is None:
        raise RuntimeError("zstd codec is not available")
    return _zstandard_module.ZstdCompressor(level=3).compress(data)


def _zstd_decompress(data: bytes) -> bytes:
    if _zstandard_module is None:
        raise RuntimeError("zstd codec is not available")
    return _zstandard_module.ZstdDecompressor().decompress(data)


def path_with_query(url: str) -> str:
    parts = urlsplit(url)
    path = parts.path or "/"
    if parts.query:
        return f"{path}?{parts.query}"
    return path


def get_or_create_apex_domain(db, url: str) -> ApexDomain | None:
    apex, _subdomain = extract_domain_parts(url)
    if not apex:
        return None
    row = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex).one_or_none()
    if row is None:
        row = ApexDomain(apex_hostname=apex)
        db.add(row)
        db.flush()
    scheme = (urlsplit(url).scheme or "").lower()
    if scheme == "http":
        row.seen_http = True
    if scheme == "https":
        row.seen_https = True
    return row


def get_or_create_full_domain(db, url: str) -> FullDomain | None:
    apex, subdomain = extract_domain_parts(url)
    if not apex:
        return None
    apex_row = get_or_create_apex_domain(db, url=url)
    row = (
        db.query(FullDomain)
        .filter(
            FullDomain.apex_domain_id == apex_row.id,
            FullDomain.subdomain == subdomain,
        )
        .one_or_none()
    )
    if row is None:
        row = FullDomain(apex_domain_id=apex_row.id, subdomain=subdomain)
        db.add(row)
        db.flush()
    return row


def get_or_create_url(db, url: str, method_name: str = "get") -> Url:
    full_domain = get_or_create_full_domain(db, url=url)
    scheme_code = scheme_codes.get_or_create(db, urlsplit(url).scheme or "https")
    method_code = request_method_codes.get_or_create(db, method_name)
    path = path_with_query(url)
    row = (
        db.query(Url)
        .filter(
            Url.full_domain_id == full_domain.id,
            Url.scheme_code == scheme_code,
            Url.method_code == method_code,
            Url.path == path,
        )
        .one_or_none()
    )
    if row is None:
        row = Url(
            full_domain_id=full_domain.id,
            scheme_code=scheme_code,
            method_code=method_code,
            path=path,
            original_url=url,
        )
        db.add(row)
        db.flush()
    return row


def ingest_discovered_url(db, url: str, method_name: str = "get") -> Url:
    row = get_or_create_url(db, url, method_name)
    now = datetime.now(UTC)
    if row.first_seen_at is None:
        row.first_seen_at = now
    row.last_seen_at = now
    return row


def store_get_artifact(db, data: bytes, content_type: str | None) -> GetArtifact:
    return _store_content_addressed_artifact(
        db,
        model=GetArtifact,
        namespace="get-artifacts",
        data=data,
        content_type=content_type,
    )


def store_post_artifact(db, data: bytes, content_type: str | None) -> PostArtifact:
    return _store_content_addressed_artifact(
        db,
        model=PostArtifact,
        namespace="post-artifacts",
        data=data,
        content_type=content_type,
    )


def content_addressed_artifact_key(*, namespace: str, content_hash: str, content_type: str | None) -> str:
    normalized_hash = str(content_hash).strip().lower()
    if len(normalized_hash) != 64 or any(char not in "0123456789abcdef" for char in normalized_hash):
        raise ValueError("content_hash must be a sha256 hex digest")
    normalized_namespace = namespace.strip().strip("/")
    if normalized_namespace not in {"get-artifacts", "post-artifacts"}:
        raise ValueError("unsupported artifact namespace")
    suffix = ".html" if normalized_namespace == "get-artifacts" and _is_html_content_type(content_type) else ".bin"
    return f"{normalized_namespace}/{normalized_hash[:2]}/{normalized_hash}{suffix}"


def _store_content_addressed_artifact(db, *, model, namespace: str, data: bytes, content_type: str | None):
    content_hash = hashlib.sha256(data).hexdigest()
    size_bytes = len(data)
    existing = (
        db.query(model)
        .filter(
            model.content_hash == content_hash,
            model.size_bytes == size_bytes,
            model.is_deleted.is_(False),
        )
        .one_or_none()
    )
    if existing:
        _apply_artifact_payload_contract(existing, namespace=namespace, content_type=content_type)
        return existing
    storage = build_artifact_storage()
    key = content_addressed_artifact_key(namespace=namespace, content_hash=content_hash, content_type=content_type)
    stored = storage.put_bytes(key, data, content_type=content_type)
    stored_key = str(getattr(stored, "storage_key", key) or key)
    stored_hash = str(getattr(stored, "content_hash", content_hash) or content_hash)
    stored_size = int(getattr(stored, "size_bytes", size_bytes) or size_bytes)
    contract = artifact_payload_contract(
        namespace=namespace,
        storage_key=stored_key,
        content_hash=stored_hash,
        size_bytes=stored_size,
        content_type=content_type,
    )
    row = model(
        storage_path=stored_key,
        content_hash=stored_hash,
        size_bytes=stored_size,
        content_type_code=content_type_codes.get_or_create(db, content_type or "application/octet-stream"),
        **artifact_payload_columns(contract),
    )
    db.add(row)
    db.flush()
    return row


def _apply_artifact_payload_contract(row: object, *, namespace: str, content_type: str | None) -> None:
    contract = artifact_payload_contract(
        namespace=namespace,
        storage_key=str(getattr(row, "storage_path", "")),
        content_hash=str(getattr(row, "content_hash", "")),
        size_bytes=int(getattr(row, "size_bytes", 0)),
        content_type=content_type,
    )
    for name, value in artifact_payload_columns(contract).items():
        if getattr(row, name, None) in (None, ""):
            setattr(row, name, value)


def _is_html_content_type(content_type: str | None) -> bool:
    return isinstance(content_type, str) and "html" in content_type.lower()


def store_pending_network_response(
    db,
    *,
    url_id: int,
    url: str,
    method_name: str,
    body: bytes,
    content_type: str | None,
    status_code: int | None,
    headers: dict | None,
    source_capture_kind: str,
    source_capture_id: int,
) -> PendingNetworkResponse:
    body_storage = pending_response_external_body_storage(body, content_type=content_type)
    stored_body = b"" if body_storage is not None else encode_pending_response_body(body, content_type=content_type)
    row = PendingNetworkResponse(
        url_id=url_id,
        url=url,
        method_code=request_method_codes.get_or_create(db, method_name),
        source_capture_kind=source_capture_kind,
        source_capture_id=source_capture_id,
        status_code=status_code,
        content_type=content_type,
        headers_json=headers,
        body_bytes=stored_body,
    )
    if body_storage is not None:
        row.body_storage_backend = body_storage["body_storage_backend"]
        row.body_storage_path = body_storage["body_storage_path"]
        row.body_digest = body_storage["body_digest"]
        row.body_compression_codec = body_storage["body_compression_codec"]
        row.body_uncompressed_size = body_storage["body_uncompressed_size"]
        row.body_compressed_size = body_storage["body_compressed_size"]
        row.body_storage_json = body_storage["body_storage_json"]
    db.add(row)
    db.flush()
    return row


def compress_pending_response_body_for_external_object(body: bytes, *, codec: str = "gzip") -> bytes:
    raw_body = bytes(body or b"")
    if codec == "gzip":
        return gzip.compress(raw_body, compresslevel=6)
    if codec == "brotli":
        return _brotli_compress(raw_body)
    if codec == "zstd":
        return _zstd_compress(raw_body)
    raise ValueError("unsupported pending response external body codec")


def pending_response_external_body_storage(body: bytes, *, content_type: str | None = None) -> dict[str, object] | None:
    raw_body = bytes(body or b"")
    if len(raw_body) < _PENDING_RESPONSE_BODY_MIN_COMPRESS_BYTES:
        return None
    codec, compressed = _best_pending_response_external_body_codec(raw_body, content_type=content_type)
    if codec is None or compressed is None:
        return None
    if len(compressed) + 256 >= len(raw_body):
        return None
    digest = hashlib.sha256(raw_body).hexdigest()
    digest_prefix = digest[:16]
    shard_id = int(digest_prefix, 16) % _PENDING_RESPONSE_BODY_EXTERNAL_SHARD_COUNT
    extension = _pending_response_body_codec_extension(codec)
    key = f"pending-network-responses/{shard_id:04d}/{digest[:2]}/{digest}.{extension}"
    stored = build_artifact_storage().put_bytes(
        key,
        compressed,
        content_type=_pending_response_body_object_content_type(codec),
    )
    storage_key = str(getattr(stored, "storage_key", key) or key)
    compressed_size = int(getattr(stored, "size_bytes", len(compressed)) or len(compressed))
    return {
        "body_storage_backend": "artifact-storage",
        "body_storage_path": storage_key,
        "body_digest": f"sha256:{digest}",
        "body_compression_codec": codec,
        "body_uncompressed_size": len(raw_body),
        "body_compressed_size": compressed_size,
        "body_storage_json": {
            "profile": "pending-network-response-external-body-object-v1",
            "content_type": content_type,
            "codec_source": codec,
            "shard_count": _PENDING_RESPONSE_BODY_EXTERNAL_SHARD_COUNT,
            "shard_id": shard_id,
            "sha256_prefix": digest[:2],
        },
    }


def _best_pending_response_external_body_codec(
    raw_body: bytes,
    *,
    content_type: str | None,
) -> tuple[str | None, bytes | None]:
    for codec in _pending_response_body_codec_candidates(content_type):
        try:
            compressed = compress_pending_response_body_for_external_object(raw_body, codec=codec)
        except RuntimeError:
            continue
        if len(compressed) + 256 < len(raw_body):
            return codec, compressed
    return None, None


def _pending_response_body_codec_candidates(content_type: str | None) -> list[str]:
    if _is_text_like_content_type(content_type):
        return ["brotli", "zstd", "gzip"]
    return ["zstd", "gzip"]


def _is_text_like_content_type(content_type: str | None) -> bool:
    if not isinstance(content_type, str):
        return False
    normalized = content_type.lower()
    return normalized.startswith("text/") or any(
        marker in normalized
        for marker in (
            "html",
            "json",
            "javascript",
            "xml",
            "css",
            "svg",
        )
    )


def _pending_response_body_codec_extension(codec: str) -> str:
    if codec == "gzip":
        return "gzip"
    if codec == "brotli":
        return "br"
    if codec == "zstd":
        return "zst"
    raise ValueError("unsupported pending response external body codec")


def _pending_response_body_object_content_type(codec: str) -> str:
    if codec == "gzip":
        return "application/gzip"
    if codec == "brotli":
        return "application/x-brotli"
    if codec == "zstd":
        return "application/zstd"
    raise ValueError("unsupported pending response external body codec")


def encode_pending_response_body(body: bytes, *, content_type: str | None = None) -> bytes:
    raw_body = bytes(body or b"")
    if len(raw_body) < _PENDING_RESPONSE_BODY_MIN_COMPRESS_BYTES:
        return raw_body
    compressed = gzip.compress(raw_body, compresslevel=6)
    if len(compressed) + len(PENDING_RESPONSE_BODY_ENVELOPE_MAGIC) + 64 >= len(raw_body):
        return raw_body
    metadata = {
        "profile": "pending-network-response-compressed-body-envelope-v1",
        "codec": "gzip",
        "content_type": content_type,
        "uncompressed_size": len(raw_body),
        "compressed_size": len(compressed),
        "sha256": hashlib.sha256(raw_body).hexdigest(),
    }
    metadata_bytes = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return PENDING_RESPONSE_BODY_ENVELOPE_MAGIC + struct.pack(">I", len(metadata_bytes)) + metadata_bytes + compressed


def decode_pending_response_body(stored_body: bytes) -> bytes:
    payload = bytes(stored_body or b"")
    if not payload.startswith(PENDING_RESPONSE_BODY_ENVELOPE_MAGIC):
        return payload
    offset = len(PENDING_RESPONSE_BODY_ENVELOPE_MAGIC)
    if len(payload) < offset + 4:
        raise ValueError("pending response body envelope metadata length is missing")
    metadata_length = struct.unpack(">I", payload[offset : offset + 4])[0]
    metadata_start = offset + 4
    metadata_end = metadata_start + metadata_length
    if metadata_length < 1 or len(payload) < metadata_end:
        raise ValueError("pending response body envelope metadata is truncated")
    metadata = json.loads(payload[metadata_start:metadata_end].decode("utf-8"))
    if not isinstance(metadata, dict) or metadata.get("codec") != "gzip":
        raise ValueError("unsupported pending response body envelope codec")
    decoded = gzip.decompress(payload[metadata_end:])
    expected_size = metadata.get("uncompressed_size")
    if isinstance(expected_size, int) and expected_size != len(decoded):
        raise ValueError("pending response body envelope size mismatch")
    expected_digest = metadata.get("sha256")
    if isinstance(expected_digest, str) and hashlib.sha256(decoded).hexdigest() != expected_digest:
        raise ValueError("pending response body envelope digest mismatch")
    return decoded


def pending_network_response_body(row: object) -> bytes:
    body_storage_path = getattr(row, "body_storage_path", None)
    if body_storage_path:
        return _decode_pending_response_external_body(row, str(body_storage_path))
    return decode_pending_response_body(bytes(getattr(row, "body_bytes", b"") or b""))


def _decode_pending_response_external_body(row: object, storage_path: str) -> bytes:
    if getattr(row, "body_storage_backend", None) not in {None, "artifact-storage"}:
        raise ValueError("unsupported pending response body storage backend")
    stored_body = build_artifact_storage().get_bytes(storage_path)
    codec = getattr(row, "body_compression_codec", None)
    if codec == "gzip":
        decoded = gzip.decompress(stored_body)
    elif codec == "brotli":
        decoded = _brotli_decompress(stored_body)
    elif codec == "zstd":
        decoded = _zstd_decompress(stored_body)
    elif codec in {None, ""}:
        decoded = bytes(stored_body or b"")
    else:
        raise ValueError("unsupported pending response external body codec")
    expected_size = getattr(row, "body_uncompressed_size", None)
    if isinstance(expected_size, int) and expected_size != len(decoded):
        raise ValueError("pending response external body size mismatch")
    expected_digest = getattr(row, "body_digest", None)
    if isinstance(expected_digest, str):
        normalized_digest = expected_digest.removeprefix("sha256:")
        if hashlib.sha256(decoded).hexdigest() != normalized_digest:
            raise ValueError("pending response external body digest mismatch")
    return decoded


def consume_pending_network_response(db, url: str, method_name: str = "get") -> PendingNetworkResponse | None:
    url_row = get_or_create_url(db, url, method_name)
    method_code = request_method_codes.get_or_create(db, method_name)
    row = (
        db.query(PendingNetworkResponse)
        .filter(
            PendingNetworkResponse.url_id == url_row.id,
            PendingNetworkResponse.method_code == method_code,
            PendingNetworkResponse.used_at.is_(None),
        )
        .order_by(PendingNetworkResponse.id.desc())
        .one_or_none()
    )
    if row is None:
        return None
    row.used_at = datetime.now(UTC)
    return _pending_response_decoded_view(row)


def _pending_response_decoded_view(row: object) -> object:
    decoded_body = pending_network_response_body(row)
    stored_body = bytes(getattr(row, "body_bytes", b"") or b"")
    if decoded_body == stored_body:
        return row
    values = {
        key: value
        for key, value in getattr(row, "__dict__", {}).items()
        if not key.startswith("_")
    }
    values["body_bytes"] = decoded_body
    return SimpleNamespace(**values)
