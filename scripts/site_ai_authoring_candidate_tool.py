#!/usr/bin/env python3
"""Check structure; optionally execute the actual rollback lifecycle on local source."""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path


_REPO_ROOT = Path(__file__).resolve().parent.parent
_SOURCE_ROOT = _REPO_ROOT / "src"
if _SOURCE_ROOT.is_dir() and str(_SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SOURCE_ROOT))

from aichiver.packages.contract import REQUIRED_FILES, read_frontend_registration


def _payload() -> dict[str, object]:
    root = Path(os.environ.get("AICHIVER_CANDIDATE_ROOT") or Path.cwd()).resolve()
    for name in REQUIRED_FILES:
        if not (root / name).is_file():
            raise ValueError(f"package {name} is missing")
    for path in sorted(root.rglob("*.py")):
        # Compile in memory: imports and top-level effects belong to host
        # validation, and the checker must not leave __pycache__ behind.
        compile(path.read_bytes(), path.relative_to(root).as_posix(), "exec", dont_inherit=True)
    frontend = read_frontend_registration(root)
    return {
        "status": "ok",
        "frontend": None if frontend is None else {
            "name": frontend.name, "static_root": frontend.static_root,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validate", action="store_true", help="run actual prepare and trial with SQL rollback")
    parser.add_argument("--package-id", type=int, help="target_package_id from TARGET CONTEXT; required with --validate")
    args = parser.parse_args()
    if args.validate and args.package_id is None:
        parser.error("--validate requires --package-id")
    try:
        payload, returncode = _payload(), 0
        if args.validate:
            from aichiver.authoring.candidate_validation import validate_candidate
            from aichiver.config import Settings

            configuration = json.loads(os.environ["AICHIVER_AUTHORING_VALIDATION_SETTINGS_JSON"])
            settings = Settings(
                _env_file=None, **configuration,
                database_url=os.environ["AICHIVER_DATABASE_URL"],
                local_artifact_root=str(Path(os.environ["AICHIVER_ARTIFACT_PACKFILE_ROOT"]).parent),
                scripts_root=str(_REPO_ROOT / "scripts"),
                site_ai_authoring_proxy_pool_json=os.environ["AICHIVER_SITE_AI_AUTHORING_PROXY_POOL_JSON"],
            )
            validate_candidate(Path(os.environ["AICHIVER_CANDIDATE_ROOT"]), args.package_id, settings)
            payload["validation"] = "prepare_and_trial_rolled_back"
    except Exception as exc:
        payload = {"status": "error", "error_type": type(exc).__name__, "message": str(exc)[:2_000]}
        returncode = 1
        if args.validate:
            traceback.print_exc(file=sys.stderr)
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return returncode


if __name__ == "__main__":
    raise SystemExit(main())
