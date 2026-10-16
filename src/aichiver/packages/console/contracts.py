"""Stable request and pagination limits for the Site-AI console."""

from __future__ import annotations

from typing import Final


DEFAULT_CONTENT_PAGE_BYTES: Final = 64 * 1024
MAX_CONTENT_PAGE_BYTES: Final = 256 * 1024
MAX_FILE_LIST_PAGE: Final = 200
MAX_REVIEW_INSTRUCTION_BYTES: Final = 16 * 1024


__all__ = [
    "DEFAULT_CONTENT_PAGE_BYTES",
    "MAX_CONTENT_PAGE_BYTES",
    "MAX_FILE_LIST_PAGE",
    "MAX_REVIEW_INSTRUCTION_BYTES",
]
