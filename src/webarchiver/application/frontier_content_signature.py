from __future__ import annotations

import hashlib
import json


def content_signature(result: dict | None) -> str | None:
    if not isinstance(result, dict):
        return None
    content_hash = result.get("content_hash")
    if isinstance(content_hash, str) and content_hash:
        return content_hash
    structured_fields = result.get("structured_fields")
    if isinstance(structured_fields, dict):
        canonical = json.dumps(structured_fields, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(canonical.encode()).hexdigest()
    return None
