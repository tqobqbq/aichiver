"""Local-JSON AI-response-cache maintenance profile.

Extracted from the (now-removed) HTTP provider so the ``ai-response-cache-maintenance``
CLI command keeps working. Pure stdlib + env config; no provider dependency.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path


def _env_bool(name: str, *, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be boolean")


def _env_positive_int(name: str) -> int | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if value < 1:
        raise ValueError(f"{name} must be greater than 0")
    return value


def _ai_response_cache_policy() -> dict[str, object]:
    enabled = _env_bool("WEBARCHIVER_AI_RESPONSE_CACHE_ENABLED", default=False)
    max_entries = _env_positive_int("WEBARCHIVER_AI_RESPONSE_CACHE_MAX_ENTRIES") or 256
    ttl_seconds = _env_positive_int("WEBARCHIVER_AI_RESPONSE_CACHE_TTL_SECONDS") or 604_800
    backend = os.environ.get("WEBARCHIVER_AI_RESPONSE_CACHE_BACKEND", "memory").strip().lower() or "memory"
    if backend not in {"memory", "local_json"}:
        backend = "memory"
    cache_dir = os.environ.get("WEBARCHIVER_AI_RESPONSE_CACHE_DIR", ".artifacts/ai-response-cache").strip()
    max_entry_bytes = _env_positive_int("WEBARCHIVER_AI_RESPONSE_CACHE_MAX_ENTRY_BYTES") or 262_144
    return {
        "profile": "webarchiver-ai-provider-response-cache-policy-v1",
        "enabled": enabled,
        "scope": "local_filesystem_json" if backend == "local_json" else "single_process_memory",
        "backend": backend,
        "max_entries": max_entries,
        "ttl_seconds": ttl_seconds,
        "cache_dir": cache_dir,
        "cache_dir_configured": bool(cache_dir),
        "max_entry_bytes": max_entry_bytes,
        "stores_request_input": False,
        "stores_prompt_text": False,
        "stores_raw_completion_text": False,
        "stores_parsed_response_json": backend == "local_json",
        "stores_api_key": False,
    }


def ai_response_cache_maintenance_profile(
    *,
    cache_dir: str | None = None,
    ttl_seconds: int | None = None,
    max_entry_bytes: int | None = None,
    limit: int = 100,
    apply: bool = False,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be >= 1")
    policy = _ai_response_cache_policy()
    effective_cache_dir = cache_dir if cache_dir is not None else str(policy.get("cache_dir") or "")
    effective_ttl_seconds = ttl_seconds if ttl_seconds is not None else policy.get("ttl_seconds")
    effective_max_entry_bytes = max_entry_bytes if max_entry_bytes is not None else policy.get("max_entry_bytes")
    root = Path(str(effective_cache_dir).strip()) if str(effective_cache_dir or "").strip() else None
    now = time.time()
    sample_profiles: list[dict[str, object]] = []
    scanned_count = 0
    valid_count = 0
    expired_count = 0
    corrupt_count = 0
    oversize_count = 0
    deleted_count = 0
    total_bytes = 0
    delete_reason_counts: dict[str, int] = {}
    if root is not None and root.exists() and root.is_dir():
        for path in sorted(root.glob("*.json")):
            scanned_count += 1
            if scanned_count > limit:
                break
            status = "valid"
            reason = "valid"
            size_bytes = 0
            try:
                size_bytes = path.stat().st_size
                total_bytes += size_bytes
                if isinstance(effective_max_entry_bytes, int) and size_bytes > effective_max_entry_bytes:
                    status = "invalid"
                    reason = "oversize"
                    oversize_count += 1
                else:
                    envelope = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(envelope, dict) or not isinstance(envelope.get("payload"), dict):
                        status = "invalid"
                        reason = "corrupt"
                        corrupt_count += 1
                    else:
                        stored_at_epoch = envelope.get("stored_at_epoch")
                        if (
                            isinstance(effective_ttl_seconds, int)
                            and effective_ttl_seconds > 0
                            and isinstance(stored_at_epoch, (int, float))
                            and now - float(stored_at_epoch) > effective_ttl_seconds
                        ):
                            status = "invalid"
                            reason = "expired"
                            expired_count += 1
                        else:
                            valid_count += 1
            except (OSError, json.JSONDecodeError):
                status = "invalid"
                reason = "corrupt"
                corrupt_count += 1
            if status == "invalid" and apply:
                try:
                    path.unlink()
                    deleted_count += 1
                    delete_reason_counts[reason] = delete_reason_counts.get(reason, 0) + 1
                except OSError:
                    pass
            sample_profiles.append(
                {
                    "cache_key_digest_prefix": path.stem[:16],
                    "entry_status": status,
                    "reason": reason,
                    "size_bytes": size_bytes,
                }
            )
    return {
        "profile": "webarchiver-ai-provider-local-json-response-cache-maintenance-v1",
        "source": "webarchiver.ai.response_cache.ai_response_cache_maintenance_profile",
        "backend": "local_json",
        "cache_dir_configured": root is not None,
        "cache_dir_hash_prefix": hashlib.sha256(str(root or "").encode("utf-8")).hexdigest()[:16] if root else None,
        "limit": limit,
        "scanned_entry_count": min(scanned_count, limit),
        "sample_truncated": scanned_count > limit,
        "valid_entry_count": valid_count,
        "expired_entry_count": expired_count,
        "corrupt_entry_count": corrupt_count,
        "oversize_entry_count": oversize_count,
        "total_scanned_bytes": total_bytes,
        "apply": apply,
        "deleted_entry_count": deleted_count,
        "delete_reason_counts": dict(sorted(delete_reason_counts.items())),
        "entry_profiles": sample_profiles,
        "ttl_seconds": effective_ttl_seconds,
        "max_entry_bytes": effective_max_entry_bytes,
        "request_input_returned": False,
        "prompt_text_returned": False,
        "raw_completion_text_returned": False,
        "api_key_returned": False,
        "limitations": [
            "local_json_cache_only",
            "bounded_directory_scan",
            "no_raw_prompt_or_input_returned",
            "not_distributed_cache_invalidation",
            "not_cache_approval_workflow",
        ],
    }


def ai_response_cache_clear_profile(*, cache_dir: str | None = None) -> dict[str, object]:
    policy = _ai_response_cache_policy()
    effective_cache_dir = cache_dir if cache_dir is not None else str(policy.get("cache_dir") or "")
    root = Path(str(effective_cache_dir).strip()) if str(effective_cache_dir or "").strip() else None
    scanned_count = 0
    deleted_count = 0
    failed_count = 0
    if root is not None and root.exists() and root.is_dir():
        for path in sorted(root.glob("*.json")):
            scanned_count += 1
            try:
                path.unlink()
                deleted_count += 1
            except OSError:
                failed_count += 1
    return {
        "profile": "webarchiver-ai-provider-local-json-response-cache-clear-v1",
        "backend": "local_json",
        "cache_dir_configured": root is not None,
        "cache_dir_hash_prefix": hashlib.sha256(str(root or "").encode("utf-8")).hexdigest()[:16] if root else None,
        "scanned_entry_count": scanned_count,
        "deleted_entry_count": deleted_count,
        "failed_delete_count": failed_count,
        "request_input_returned": False,
        "prompt_text_returned": False,
        "raw_completion_text_returned": False,
        "api_key_returned": False,
    }
