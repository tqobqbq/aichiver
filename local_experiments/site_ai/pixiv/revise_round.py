"""Revise a reviewed candidate through the formal API, preserving its round."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import time

from aichiver.cli.http_client import OperatorHttpClient
from local_experiments.site_ai.pixiv import run_round as generation


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--round-id", required=True)
    parser.add_argument("--revision-id", required=True)
    parser.add_argument("--instruction-file", type=Path, required=True)
    parser.add_argument("--repair-active", action="store_true", help="Start formal repair of this round's activated package")
    args = parser.parse_args()
    for value in (args.round_id, args.revision_id):
        if not value or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in value):
            parser.error("invalid round or revision ID")
    root = generation.ROUNDS_ROOT / args.round_id
    report_path = root / "round-report.json"
    report = json.loads(report_path.read_text())
    config = json.loads(Path(report["round_config"]).read_text())
    os.environ.update(config["environment"])
    revision = root / "revisions" / args.revision_id
    revision.mkdir(parents=True, exist_ok=False)
    generation._write_json(revision / "report-before.json", report)
    instruction = args.instruction_file.read_text().strip()
    (revision / "instruction.txt").write_text(instruction + "\n")
    job_id = report["final_job"]["job_id"]
    path = f"/api/site-ai/jobs/{job_id}"
    with OperatorHttpClient.from_environment() as client:
        current = client.request("GET", path)
        expected_state = "succeeded" if args.repair_active else "awaiting_review"
        if current["state"] != expected_state or current["candidate_commit_oid"] != report["candidate"]["commit_oid"]:
            raise RuntimeError("candidate is not the reviewed revision")
        if args.repair_active:
            package = client.request("GET", f"/api/site-ai/packages/{current['target_package_id']}")
            if package["status"] != "active" or package["current_commit_oid"] != current["candidate_commit_oid"]:
                raise RuntimeError("active package no longer matches this round")
            receipt = client.request("POST", "/api/site-ai/jobs", payload={
                "operation": "repair", "apex_domain_id": current["apex_domain_id"],
                "target_package_id": current["target_package_id"], "instruction": instruction,
            })
            path = f"/api/site-ai/jobs/{receipt['job_id']}"
        else:
            receipt = client.request("POST", path + "/review", payload={
                "action": "modify",
                "expected_candidate_commit_oid": current["candidate_commit_oid"],
                "expected_review_epoch": current["claim_epoch"],
                "instruction": instruction,
            })
        generation._write_json(revision / "receipt.json", receipt)
        while True:
            final = client.request("GET", path)
            generation._write_json(revision / "job.json", final)
            if final["state"] in {"awaiting_review", "failed", "cancelled", "rejected"}:
                break
            time.sleep(2)
        if final["state"] != "awaiting_review":
            raise RuntimeError(f"revision ended in {final['state']}")
        candidate = generation._collect_candidate(client=client, snapshot=final, output_root=revision)
    candidate["global_notes_path"] = str(root / "notes" / "global-notes.md")
    report["candidate"] = candidate
    report["final_job"] = final
    report.setdefault("revisions", []).append({
        "id": args.revision_id, "path": str(revision), "completed_at": generation._now(),
        "previous_commit_oid": current["candidate_commit_oid"], "commit_oid": candidate["commit_oid"],
    })
    generation._checkpoint_audit_metrics(root, report, Path(report["external_state"]) / "agent-runs")
    generation._write_json(report_path, report)
    print(json.dumps({"status": "awaiting_review", "candidate": candidate["commit_oid"]}))


if __name__ == "__main__":
    main()
