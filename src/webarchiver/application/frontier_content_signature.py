from __future__ import annotations


SIGNATURES_ENABLED = False


def content_signature(_result: dict | None) -> None:
    """Reserved interface for a future content-deduplication phase."""

    return None


def simhash_signature(_result: dict | None) -> None:
    """Reserved interface for a future near-duplicate phase."""

    return None


__all__ = ["SIGNATURES_ENABLED", "content_signature", "simhash_signature"]
