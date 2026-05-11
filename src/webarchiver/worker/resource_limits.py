from __future__ import annotations

MEMORY_LIMIT_ENV = "WEBARCHIVER_WORKER_MEMORY_LIMIT_MB"


def worker_memory_limit_log(stage: str, worker: str, memory_limit_mb: int) -> dict[str, object]:
    log = {
        "stage": stage,
        "event": "memory_limit_configured",
        "worker": worker,
        "memory_limit_mb": memory_limit_mb,
    }
    log.update(_apply_memory_limit(memory_limit_mb))
    return log


def _apply_memory_limit(memory_limit_mb: int) -> dict[str, object]:
    limit_bytes = int(memory_limit_mb) * 1024 * 1024
    try:
        import resource
    except ImportError:
        return {
            "enforced": False,
            "reason": "resource_module_unavailable",
            "memory_limit_bytes": limit_bytes,
        }

    try:
        _soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        target_hard = limit_bytes if hard == resource.RLIM_INFINITY or hard > limit_bytes else hard
        target_soft = limit_bytes if target_hard == resource.RLIM_INFINITY or limit_bytes <= target_hard else target_hard
        resource.setrlimit(resource.RLIMIT_AS, (target_soft, target_hard))
    except (AttributeError, OSError, ValueError) as exc:
        return {
            "enforced": False,
            "reason": "setrlimit_failed",
            "error_kind": type(exc).__name__,
            "memory_limit_bytes": limit_bytes,
        }
    return {
        "enforced": True,
        "memory_limit_bytes": target_soft,
    }
