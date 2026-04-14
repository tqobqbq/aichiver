from __future__ import annotations

from .settings import Settings, get_settings


def settings() -> Settings:
    return get_settings()
