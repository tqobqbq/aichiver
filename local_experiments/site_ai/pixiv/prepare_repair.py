"""Freeze an explicit same-round runtime revision without resetting site data."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from aichiver.authoring.generation.prompts import AUTONOMOUS_BUILD_PROMPT, VALIDATION_REVISION_PROMPT
from local_experiments.site_ai.pixiv import run_round as generation


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--round-id", required=True)
    parser.add_argument("--revision-id", required=True)
    args = parser.parse_args()
    for value in (args.round_id, args.revision_id):
        if not value or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in value):
            parser.error("invalid round or revision ID")
    root = generation.ROUNDS_ROOT / args.round_id
    report = json.loads((root / "round-report.json").read_text())
    previous_path = Path(report["round_config"])
    config = json.loads(previous_path.read_text())
    config["environment"]["AICHIVER_BACKGROUND_CRAWL_ENABLED"] = "false"
    config["environment"].pop("AICHIVER_SWEEP_MIN_ROUND_INTERVAL_SECONDS", None)
    revision = root / "runtime-revisions" / args.revision_id
    revision.mkdir(parents=True, exist_ok=False)
    baseline = revision / "formal-input-baseline"
    changed = generation._formal_authoring_input_content_changes(Path(config["source_baseline"]))
    snapshot = generation._formal_authoring_input_snapshot(copy_root=baseline)
    external = Path(report["external_state"])
    config.update(
        source_baseline=str(baseline),
        inputs_root=str(external / f"frozen-inputs-{args.revision_id}"),
        resume_notes=True,
        build_prompt=AUTONOMOUS_BUILD_PROMPT,
        repair_prompt=VALIDATION_REVISION_PROMPT,
    )
    config_path = external / f"round-config-{args.revision_id}.json"
    with open(config_path, "x", encoding="utf-8", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
        stream.write(json.dumps(config, ensure_ascii=False, indent=2) + "\n")
    generation._write_json(revision / "formal-inputs-before.json", snapshot)
    receipt = {
        "created_at": generation._now(), "kind": "same_round_runtime_repair",
        "previous_config": str(previous_path), "round_config": str(config_path),
        "changed_paths": changed,
        "data_reset": False, "working_notes_preserved": True,
        "original_frozen_inputs_preserved": True,
        "background_crawl_enabled": False,
    }
    generation._write_json(revision / "receipt.json", receipt)
    report.setdefault("runtime_revisions", []).append(receipt)
    report["round_config"] = str(config_path)
    generation._write_json(root / "round-report.json", report)
    print(json.dumps({"status": "repair_inputs_prepared", "round_config": str(config_path)}))


if __name__ == "__main__":
    main()
