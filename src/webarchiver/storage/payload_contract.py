from __future__ import annotations

ARTIFACT_PAYLOAD_STORAGE_CONTRACT_PROFILE = "webarchiver-artifact-payload-storage-contract-v1"
PAYLOAD_STORAGE_BACKEND = "artifact_storage"
PAYLOAD_HASH_ALGORITHM = "sha256"

ARTIFACT_NAMESPACE_PAYLOAD_DEFAULTS = {
    "get-artifacts": {
        "payload_kind": "raw_response_body",
        "payload_role": "primary",
    },
    "post-artifacts": {
        "payload_kind": "raw_request_body",
        "payload_role": "request_evidence",
    },
}


def artifact_payload_contract(
    *,
    namespace: str,
    storage_key: str,
    content_hash: str,
    size_bytes: int,
    content_type: str | None,
) -> dict[str, object]:
    normalized_namespace = _normalize_namespace(namespace)
    defaults = ARTIFACT_NAMESPACE_PAYLOAD_DEFAULTS[normalized_namespace]
    normalized_hash = _normalize_sha256_hex(content_hash)
    normalized_size = _non_negative_int(size_bytes)
    normalized_storage_key = _required_storage_key(storage_key)
    payload_role = str(defaults["payload_role"])
    return {
        "profile": ARTIFACT_PAYLOAD_STORAGE_CONTRACT_PROFILE,
        "payload_role": payload_role,
        "payload_kind": str(defaults["payload_kind"]),
        "single_primary_payload": payload_role == "primary",
        "payload_storage_key": normalized_storage_key,
        "primary_payload_pointer_field": "storage_path",
        "db_inline_primary_payload_allowed": False,
        "payload_storage_backend": PAYLOAD_STORAGE_BACKEND,
        "payload_hash_algorithm": PAYLOAD_HASH_ALGORITHM,
        "payload_digest": f"sha256:{normalized_hash}",
        "payload_size_bytes": normalized_size,
        "content_type": content_type,
    }


def artifact_payload_columns(contract: dict[str, object]) -> dict[str, object]:
    return {
        "payload_kind": str(contract["payload_kind"]),
        "payload_role": str(contract["payload_role"]),
        "payload_storage_backend": str(contract["payload_storage_backend"]),
        "payload_hash_algorithm": str(contract["payload_hash_algorithm"]),
    }


def _normalize_namespace(value: str) -> str:
    namespace = str(value).strip().strip("/")
    if namespace not in ARTIFACT_NAMESPACE_PAYLOAD_DEFAULTS:
        raise ValueError("unsupported artifact namespace")
    return namespace


def _required_storage_key(value: str) -> str:
    storage_key = str(value).strip()
    if not storage_key:
        raise ValueError("payload_storage_key is required")
    return storage_key


def _normalize_sha256_hex(value: str) -> str:
    digest = str(value).strip().lower().removeprefix("sha256:")
    if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
        raise ValueError("payload digest must be a sha256 hex digest")
    return digest


def _non_negative_int(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("payload_size_bytes must be a non-negative integer")
    if value < 0:
        raise ValueError("payload_size_bytes must be a non-negative integer")
    return value
