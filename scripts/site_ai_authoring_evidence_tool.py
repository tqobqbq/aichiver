#!/usr/bin/env python3
"""Bounded views of domain bindings, capture evidence, source and observed package data."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

_SOURCE_ROOT = Path(__file__).resolve().parent.parent / "src"
if str(_SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SOURCE_ROOT))

from aichiver.application.domains.discovery import search_apexes
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.replay import capture_lookup
from aichiver.authoring import inspection
from aichiver.capture_identity import capture_finished_at, parse_capture_id_wire
from aichiver.http_content_type import encode_response_content_type_identity
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN

_DATABASE_ENV = "AICHIVER_DATABASE_URL"
_MAX_LIMIT = 32
_STDOUT_PATHS = {Path("-"), Path("/dev/stdout")}


class EvidenceToolError(ValueError):
    """The requested evidence view is unavailable."""


def _integer_argument(minimum: int, maximum: int):
    def parse(value: str) -> int:
        try:
            parsed = int(value)
        except ValueError:
            parsed = None
        if parsed is None or not minimum <= parsed <= maximum:
            raise argparse.ArgumentTypeError(f"must be an integer in {minimum}..{maximum}")
        return parsed

    return parse


def _summary(text: str | None, detail: bool) -> str | None:
    return text if detail or not text or len(text) <= 200 else text[:200] + "…"


def _selection_payload(selection: capture_lookup.ReplaySelection, *, detail: bool = True) -> dict:
    """One verified request/response fact, including failed or bodyless attempts."""
    capture = selection.capture
    artifact = selection.artifact
    fact = {
        "kind": selection.kind,
        "id": capture.id,
        "captured_at_utc": f"{capture_finished_at(capture.id):%Y-%m-%dT%H:%M:%SZ}",
        "http_status": capture.http_status,
        "content_type": encode_response_content_type_identity(
            selection.response_content_type, selection.response_content_encoding,
        ),
        "body_available": artifact is not None,
    }
    if detail or capture.error_kind is not None:
        fact.update(error_kind=capture.error_kind, error_message=_summary(capture.error_message, detail))
    payload = {
        "capture": fact,
        "url": selection.original_url,
        "artifact": None if artifact is None else {"id": artifact.id, "size": artifact.size_bytes},
    }
    if detail or selection.kind == "post" or capture.error_kind is not None:
        payload["request"] = {
            "method": selection.kind.upper(),
            "content_type": selection.request_content_type,
            "body_artifact_id": None if selection.request_artifact is None else selection.request_artifact.id,
        }
    if capture.final_url_override is not None:
        payload["final_url"] = capture.final_url_override
    return payload


def _required_env(*names: str) -> tuple[str, ...]:
    values = tuple(os.environ.get(name, "").strip() for name in names)
    if not all(values):
        raise EvidenceToolError(f"{' and '.join(names)} {'is' if len(names) == 1 else 'are'} required")
    return values


@contextmanager
def _session(database_url: str) -> Iterator[Session]:
    engine = create_engine(database_url, poolclass=NullPool)
    try:
        with Session(engine) as db:
            yield db
    finally:
        engine.dispose()


def _captures_payload(
    *, apex_domain_id: int, capture_kind: str, limit: int, before_id: int | None = None, detail: bool = False,
) -> dict[str, object]:
    database_url, = _required_env(_DATABASE_ENV)
    kinds = ("get", "post") if capture_kind == "all" else (capture_kind,)
    with _session(database_url) as db:
        captures = [
            _selection_payload(selection, detail=detail)
            for kind in kinds
            for selection in capture_lookup.capture_selections(
                db, capture_kind=kind, capture_ids=capture_lookup.domain_capture_ids(
                    db, capture_kind=kind, apex_domain_id=apex_domain_id,
                    max_capture_id=None if before_id is None else before_id - 1, limit=limit,
                ),
            )
        ]
    captures.sort(key=lambda item: item["capture"]["id"], reverse=True)
    return {
        "status": "ok",
        "apex_domain_id": apex_domain_id,
        "capture_kind": capture_kind,
        "per_kind_limit": limit,
        "capture_count": len(captures),
        "captures": captures,
    }


def _add_discovery_sources(items: list[dict], root: Path, detail: bool) -> None:
    """Match both package and revision. A release can change after the snapshot."""
    index = json.loads((root / "catalog.json").read_bytes())
    packages = {(p["package_id"], p["commit_oid"]): p for p in index["packages"]}
    shown = set()
    for item in items:
        ident = item["package_id"]
        package = packages.get((ident, item.pop("commit_oid")))
        item["source"] = None
        if not package or item["package_state"] != "ready" or not (root / package["source"]).is_dir():
            continue
        item["source"] = package["source"]
        if ident not in shown:
            shown.add(ident)
            hosts = package["apex_hostnames"]
            item["snapshot_apexes"] = hosts if detail else hosts[:8]
            item["snapshot_binding_count"] = len(hosts)


def _apexes_payload(*, query: str, limit: int, detail: bool = False) -> dict[str, object]:
    database_url, = _required_env(_DATABASE_ENV)
    root = os.environ.get("AICHIVER_DISCOVERY_ROOT")
    with _session(database_url) as db:
        result = search_apexes(db, query=query, limit=limit, include_revision=bool(root))
    for item in result["items"]:
        for job in (item["authoring_job"], item["package_writer"]):
            if job:
                job["resolution"] = _summary(job["resolution"], detail)
    if root:
        _add_discovery_sources(result["items"], Path(root), detail)
    return {"status": "ok", **result}


def _export_payload(*, capture_kind: str, capture_id: int, output: Path) -> dict[str, object]:
    database_url, packfiles = _required_env(_DATABASE_ENV, "AICHIVER_ARTIFACT_PACKFILE_ROOT")
    with _session(database_url) as db:
        selection = capture_lookup.capture_selection(db, capture_kind=capture_kind, capture_id=capture_id)
        if selection is None:
            raise EvidenceToolError(f"capture {capture_kind}:{capture_id} does not exist")
        evidence = _selection_payload(selection)
        if selection.artifact is None:
            return {
                **evidence, "status": "error", "error_type": "EvidenceToolError",
                "message": "This failed capture received no response body; no output was written.",
                "output": None, "size": None,
            }
        storage = LocalArtifactStorage(Path(packfiles).parent, packfile_max_bytes=1)
        body = capture_lookup.read_selection_bytes(selection, storage=storage)
        to_stdout = output in _STDOUT_PATHS
        if to_stdout:
            sys.stdout.buffer.write(body)
        else:
            output.write_bytes(body)
        return {
            **evidence,
            "status": "ok", "output": "-" if to_stdout else str(output.resolve()), "size": len(body),
        }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read domain bindings, capture and request/response evidence, package source and data."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    inspection.add_commands(subparsers)
    apexes = subparsers.add_parser("apexes", help="Search domains, live jobs and matching Discovery sources")
    apexes.add_argument("--query", required=True, help="Case-insensitive literal substring of an apex hostname")
    apexes.add_argument("--limit", type=_integer_argument(1, _MAX_LIMIT), default=20)
    apexes.add_argument("--detail", action="store_true", help="Include full resolutions and snapshot bindings")
    captures = subparsers.add_parser(
        "captures",
        help="List recent graph-verified captures for one apex domain",
    )
    captures.add_argument(
        "--apex-domain-id",
        required=True,
        type=_integer_argument(SIGNED_INT32_MIN, SIGNED_INT32_MAX),
        help="Apex id from the task or apexes search",
    )
    captures.add_argument(
        "--kind",
        choices=("get", "post", "all"),
        default="all",
        help="Capture family to list",
    )
    captures.add_argument(
        "--limit",
        type=_integer_argument(1, _MAX_LIMIT),
        default=8,
        help=f"Newest rows per capture family (1..{_MAX_LIMIT})",
    )
    captures.add_argument("--before-id", type=parse_capture_id_wire,
                          help="Only IDs below this capture ID. Page GET and POST separately.")
    captures.add_argument("--detail", action="store_true", help="Include GET request metadata and full errors")
    export = subparsers.add_parser(
        "export", help="Copy retained Capture bytes; failed captures may have partial or absent bodies",
    )
    export.add_argument("--kind", choices=("get", "post"), required=True)
    export.add_argument("--capture-id", type=int, required=True)
    export.add_argument(
        "--output", type=Path, required=True,
        help="Raw body file; '-' or /dev/stdout writes bytes to stdout and JSON metadata to stderr",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "export":
            payload = _export_payload(capture_kind=args.kind, capture_id=args.capture_id, output=args.output)
        elif args.command == "apexes":
            payload = _apexes_payload(query=args.query, limit=args.limit, detail=args.detail)
        elif args.command == "captures":
            payload = _captures_payload(
                apex_domain_id=args.apex_domain_id, capture_kind=args.kind, limit=args.limit,
                before_id=args.before_id, detail=args.detail,
            )
        else:
            payload = inspection.inspect_evidence(args)
    except Exception as exc:
        payload = {"status": "error", "error_type": type(exc).__name__, "message": str(exc)[:2_000]}
        returncode = 1
    else:
        returncode = 0 if payload["status"] == "ok" else 1
    stream = sys.stderr if args.command == "export" and args.output in _STDOUT_PATHS else sys.stdout
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")), file=stream)
    return returncode


if __name__ == "__main__":
    raise SystemExit(main())
