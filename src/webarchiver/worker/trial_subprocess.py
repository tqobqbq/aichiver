from __future__ import annotations

from dataclasses import asdict
import json
import sys

from webarchiver.worker.contracts import TrialCaptureRequest, WorkerResult


RESULT_PREFIX = "WEBARCHIVER_WORKER_RESULT\t"


def _result_line(result: WorkerResult) -> str:
    try:
        body = json.dumps(asdict(result), sort_keys=True)
    except TypeError as exc:
        fallback = WorkerResult(ok=False, error=f"trial worker result is not JSON serializable: {exc}")
        body = json.dumps(asdict(fallback), sort_keys=True)
    return f"{RESULT_PREFIX}{body}"


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        request = TrialCaptureRequest(**payload)
        from webarchiver.worker.runtime import run_trial_capture

        result = run_trial_capture(request)
    except Exception as exc:
        result = WorkerResult(ok=False, error=str(exc))
    print(_result_line(result), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
