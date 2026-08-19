"""Configuration gate for memory-only authoring exploration."""

from __future__ import annotations

import os
from collections.abc import Mapping


LIVE_EXPLORE_ENV = "AICHIVER_SITE_AI_LIVE_EXPLORE"
_DISABLED_VALUES = frozenset({"0", "false", "no", "off", "disabled"})


def live_explore_enabled(env: Mapping[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    value = str(source.get(LIVE_EXPLORE_ENV, "")).strip().casefold()
    return value not in _DISABLED_VALUES


__all__ = ["LIVE_EXPLORE_ENV", "live_explore_enabled"]
