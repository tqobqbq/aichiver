"""Request exact existing URLs through the formal retry and topic operator APIs."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path

from aichiver.cli.http_client import OperatorHttpClient


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url-id", type=int, action="append", required=True)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--max-seconds", type=float, default=120)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.repeat < 1 or args.max_seconds <= 0:
        parser.error("repeat and max-seconds must be positive")
    report = {"started_at": datetime.now(UTC).isoformat(), "runs": [], "status": "running"}
    def save():
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    save()
    try:
        with OperatorHttpClient.from_environment() as client:
            for index in range(args.repeat):
                run = {"iteration": index + 1, "retry_receipts": []}
                report["runs"].append(run)
                for url_id in args.url_id:
                    run["retry_receipts"].append(client.request("POST", f"/api/frontier/{url_id}/retry"))
                    save()
                run["result"] = client.request("POST", "/api/operator/topic/run", payload={
                    "seed": False, "max_iterations": len(args.url_id), "max_seconds": args.max_seconds,
                }, operation_seconds=args.max_seconds)
                outcomes = run["result"]["phases"]["crawl"]["outcomes"]
                run["requested_urls_completed"] = {
                    item["url_id"] for item in outcomes if item.get("status") == "completed"
                } == set(args.url_id)
                save()
        report["status"] = (
            "all_requested_completed" if all(run["requested_urls_completed"] for run in report["runs"])
            else "completion_not_confirmed"
        )
    except Exception as exc:
        report.update(status="error", error={"type": type(exc).__name__, "message": str(exc)[:1000]})
        raise
    finally:
        report["finished_at"] = datetime.now(UTC).isoformat()
        save()
    print(json.dumps({"status": report["status"], "output": str(args.output)}))
    if report["status"] != "all_requested_completed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
