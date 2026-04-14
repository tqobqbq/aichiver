from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class ImportedSessionCredential:
    source: str
    encrypted_blob: bytes
    allowed_domains: list[str]
