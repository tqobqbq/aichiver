from __future__ import annotations

from datetime import timedelta
from typing import Any


def adaptive_revisit_hint(
    state: Any,
    base_hint: str,
    *,
    content_signature: str | None,
) -> str:
    if content_signature is None:
        return base_hint
    previous_signature = getattr(state, "last_content_signature", None)
    if previous_signature is None:
        return base_hint
    if content_signature == previous_signature:
        hint_escalation = {"rapid": "normal", "normal": "slow", "slow": "rare"}
        return hint_escalation.get(base_hint, base_hint)
    hint_deescalation = {"rare": "slow", "slow": "normal", "normal": "rapid"}
    return hint_deescalation.get(base_hint, base_hint)


def revisit_delay(
    revisit_hint: str,
    *,
    refetch_policy: dict[str, object],
    default_delay: timedelta,
) -> timedelta:
    key = f"{revisit_hint}_revisit_seconds"
    value = refetch_policy.get(key)
    if isinstance(value, int) and value > 0:
        return timedelta(seconds=value)
    normal_value = refetch_policy.get("normal_revisit_seconds")
    if isinstance(normal_value, int) and normal_value > 0:
        return timedelta(seconds=normal_value)
    return default_delay
