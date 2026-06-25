from __future__ import annotations


def int_or_default(value: object, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def candidate_learning_reward(payload: dict[str, object]) -> float:
    reward = 0.0
    status = str(payload.get("status") or "")
    if status in {"captured", "trial_captured"}:
        reward += 0.2
    saved_summary = payload.get("saved_information_summary")
    if isinstance(saved_summary, dict):
        saved_count = int_or_default(saved_summary.get("saved_information_count"), 0)
        if saved_count > 0:
            reward += 0.6
    capture_summary = payload.get("capture_result_summary")
    if isinstance(capture_summary, dict):
        discovered_count = int_or_default(capture_summary.get("discovered_count"), 0)
        if discovered_count > 0:
            reward += min(0.2, discovered_count / 100.0)
    return max(0.0, min(1.0, reward))


__all__ = ["candidate_learning_reward", "int_or_default"]
