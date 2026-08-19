"""Inspect and explicitly promote Site-AI candidate knowledge proposals."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = REPO_ROOT / "src"
for value in (str(SOURCE_ROOT), str(REPO_ROOT)):
    if value not in sys.path:
        sys.path.insert(0, value)

from aichiver.site_ai.authoring.review.knowledge import (  # noqa: E402
    inspect_candidate_review_snapshot,
    promote_candidate_review_snapshot,
)
from aichiver.site_ai.authoring.review.budgets import (  # noqa: E402
    CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Review one explicit Site-AI candidate-knowledge snapshot."
    )
    parser.add_argument("--compact", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)

    inspect = commands.add_parser("inspect")
    inspect.add_argument("--manifest", type=Path, required=True)
    inspect.add_argument("--expected-snapshot-sha256", required=True)

    promote = commands.add_parser("promote")
    promote.add_argument("--manifest", type=Path, required=True)
    promote.add_argument("--expected-snapshot-sha256", required=True)
    promote.add_argument("--candidate-path", required=True)
    promote.add_argument("--expected-candidate-sha256", required=True)
    promote.add_argument("--approved-path", required=True)
    promote.add_argument("--reviewed-file", type=Path, required=True)
    promote.add_argument("--expected-approved-sha256", required=True)
    promote.add_argument("--confirm-reviewed-generic", action="store_true")
    return parser


def _read_reviewed_file(path: Path) -> str:
    payload = path.read_bytes()
    if len(payload) > CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES:
        raise ValueError("reviewed content exceeds the topic byte limit")
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("reviewed content must be UTF-8") from exc


def _print(value: object, *, compact: bool) -> None:
    print(
        json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            indent=None if compact else 2,
            separators=(",", ":") if compact else None,
        )
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "inspect":
            result = inspect_candidate_review_snapshot(
                args.manifest,
                expected_snapshot_sha256=args.expected_snapshot_sha256,
            )
        else:
            result = promote_candidate_review_snapshot(
                args.manifest,
                expected_snapshot_sha256=args.expected_snapshot_sha256,
                candidate_path=args.candidate_path,
                expected_candidate_sha256=args.expected_candidate_sha256,
                approved_path=args.approved_path,
                reviewed_content=_read_reviewed_file(args.reviewed_file),
                expected_approved_sha256=args.expected_approved_sha256,
                reviewed_generic_attestation=args.confirm_reviewed_generic,
            )
    except (OSError, ValueError) as exc:
        _print(
            {"status": "error", "error_kind": type(exc).__name__, "message": str(exc)},
            compact=args.compact,
        )
        return 2
    _print(result, compact=args.compact)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
