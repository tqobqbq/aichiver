#!/usr/bin/env python3
"""Query SDK interfaces, check structure, or execute the rollback lifecycle."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path


_REPO_ROOT = Path(__file__).resolve().parent.parent
_SOURCE_ROOT = _REPO_ROOT / "src"
if str(_SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SOURCE_ROOT))

from aichiver.authoring.feedback import validation_feedback
from aichiver.packages.contract import check_package_structure, check_site_notes
from aichiver.packages.contracts import ValidationReport


def _payload(root: Path, package_id: int) -> dict[str, object]:
    frontend = check_package_structure(root)
    return {
        "frontend": None if frontend is None else {
            "name": frontend.name, "static_root": frontend.static_root,
        },
        "site_notes": check_site_notes(root, package_id),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--api", nargs="*", metavar="TOPIC", help="list topics, show signatures and contracts, or expand a qualified symbol such as http.get")
    action.add_argument("--check", action="store_true", help="check files, direct SDK call signatures and frontend assets without importing package code (default)")
    action.add_argument("--validate", action="store_true", help="run actual prepare and trial with SQL rollback")
    action.add_argument("--init-ui", metavar="NAME", help="copy shared frontend assets and descriptor; NAME is a stable URL segment, e.g. site-archive; display title uses Frontend.title; no overwrite; see --api ui")
    parser.add_argument("--detail", action="store_true", help="include full method and record documentation for --api topics")
    parser.add_argument("--static-root", default="web", help="package-relative asset directory for --init-ui (default: web)")
    args = parser.parse_args()
    if args.detail and not args.api:
        parser.error("--detail requires --api TOPIC")
    started = time.monotonic()
    phase = "api" if args.api is not None else "configuration"
    root = Path(os.environ.get("AICHIVER_CANDIDATE_ROOT") or Path.cwd()).resolve()
    try:
        returncode = 0
        if args.api is not None:
            from aichiver.authoring.sdk_reference import sdk_help

            payload = sdk_help(args.api, detail=args.detail)
        elif args.init_ui is not None:
            from aichiver.package_ui import initialize

            phase = "ui_initialization"
            payload = {"initialized": initialize(root, name=args.init_ui, static_root=args.static_root)}
        else:
            package_id = int(os.environ["AICHIVER_TARGET_PACKAGE_ID"])
            phase = "structure"
            if not args.validate:
                payload = _payload(root, package_id)
                payload.update(ValidationReport(
                    time.monotonic() - started, {}, phase=phase, validation_scope="structure",
                ).as_dict())
        if args.validate:
            check_site_notes(root, package_id)
            from aichiver.authoring.candidate_validation import validate_candidate
            from aichiver.config import Settings

            phase = "configuration"
            configuration = json.loads(os.environ["AICHIVER_AUTHORING_VALIDATION_SETTINGS_JSON"])
            settings = Settings(
                _env_file=None, **configuration,
                database_url=os.environ["AICHIVER_DATABASE_URL"],
                local_artifact_root=str(Path(os.environ["AICHIVER_ARTIFACT_PACKFILE_ROOT"]).parent),
                scripts_root=str(_REPO_ROOT / "scripts"),
                site_ai_authoring_proxy_pool_json=os.environ["AICHIVER_SITE_AI_AUTHORING_PROXY_POOL_JSON"],
            )
            phase = "validation"
            payload = validate_candidate(root, package_id, settings).as_dict()
        if args.api is None and payload.get("status") == "ok":
            from aichiver.authoring.testing import frontend_diagnostics

            if diagnostics := frontend_diagnostics(root):
                payload["frontend_diagnostics"] = diagnostics
    except Exception as exc:
        payload = validation_feedback(exc, root, phase=phase, seconds=time.monotonic() - started).to_prompt()
        returncode = 1
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return returncode


if __name__ == "__main__":
    raise SystemExit(main())
