from __future__ import annotations

from dataclasses import asdict
import json
import os
import sys

from webarchiver.worker.contracts import TrialCaptureRequest, WorkerResult
from webarchiver.worker.resource_limits import MEMORY_LIMIT_ENV, worker_memory_limit_log


RESULT_PREFIX = "WEBARCHIVER_WORKER_RESULT\t"
RESULT_PATH_ENV = "WEBARCHIVER_WORKER_RESULT_PATH"
RESULT_OUTPUT_LIMIT_CHARS = 65536


def _result_line(result: WorkerResult) -> str:
    try:
        body = json.dumps(asdict(result), sort_keys=True)
    except TypeError as exc:
        fallback = WorkerResult(ok=False, error=f"trial worker result is not JSON serializable: {exc}")
        body = json.dumps(asdict(fallback), sort_keys=True)
    result_line = f"{RESULT_PREFIX}{body}"
    if len(result_line) > RESULT_OUTPUT_LIMIT_CHARS:
        fallback = WorkerResult(ok=False, error="trial worker result exceeded output limit")
        result_line = f"{RESULT_PREFIX}{json.dumps(asdict(fallback), sort_keys=True)}"
    return result_line


def main() -> int:
    logs = _memory_limit_logs()
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        request = TrialCaptureRequest(**payload)
        from webarchiver.worker.runtime import run_trial_capture

        result = run_trial_capture(request)
    except Exception as exc:
        result = WorkerResult(ok=False, error=str(exc))
    if logs:
        result = WorkerResult(
            ok=result.ok,
            payload=result.payload,
            error=result.error,
            logs=logs + list(result.logs),
        )
    result_line = _result_line(result)
    if result_path := os.environ.get(RESULT_PATH_ENV):
        with open(result_path, "w", encoding="utf-8") as result_file:
            result_file.write(f"{result_line}\n")
            result_file.flush()
    else:
        print(result_line, flush=True)
    return 0


def _memory_limit_logs() -> list[dict[str, object]]:
    memory_limit = os.environ.get(MEMORY_LIMIT_ENV)
    if memory_limit is None:
        return []
    try:
        memory_limit_mb = int(memory_limit)
    except ValueError:
        return [
            {
                "stage": "trial_capture",
                "event": "memory_limit_configured",
                "worker": "subprocess",
                "memory_limit_mb": memory_limit,
                "enforced": False,
                "reason": "invalid_memory_limit",
            }
        ]
    return [worker_memory_limit_log("trial_capture", "subprocess", memory_limit_mb)]


if __name__ == "__main__":
    raise SystemExit(main())
