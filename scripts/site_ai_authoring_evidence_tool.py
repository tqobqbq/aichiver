#!/usr/bin/env python3
"""List bounded, graph-verified archive evidence for Site-AI authoring.

This tool exposes the stable capture/artifact graph so each model turn does not
need to rediscover the application's capture tables or packed-artifact locator.
Source evidence is read-only. Export can copy one verified body's bytes to a
scratch file without decoding or exposing the packfile layout to the caller.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.engine import Row
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

_SOURCE_ROOT = Path(__file__).resolve().parent.parent / "src"
if _SOURCE_ROOT.is_dir() and str(_SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SOURCE_ROOT))

from aichiver.artifact_identity import artifact_size_bytes
from aichiver.artifact_locator import unpack_artifact_id
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.replay import capture_lookup
from aichiver.application.domains.discovery import search_apexes
from aichiver.capture_identity import capture_finished_at
from aichiver.http_content_type import encode_response_content_type_identity
from aichiver.db.models import (
    ApexDomain,
    Artifact,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    GetUrl,
    PostCapture,
    PostUrl,
)
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from aichiver.url_identity import reconstruct_persisted_url

_DATABASE_ENV = "AICHIVER_DATABASE_URL"
_MAX_LIMIT = 32
_STDOUT_PATHS = {Path("-"), Path("/dev/stdout")}
_FAMILIES = {
    "get": (GetCapture, GetUrl, GetCapture.artifact_id),
    "post": (PostCapture, PostUrl, PostCapture.response_artifact_id),
}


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


def _rows(db: Session, kind: str, *, apex_domain_id: int, limit: int) -> list[Row]:
    """Newest captures whose URL, Artifact and Content-Type rows all exist."""

    capture, url, artifact_id = _FAMILIES[kind]
    return list(db.execute(
        select(
            capture.id, capture.http_status, capture.final_url_override,
            url.is_https, url.path, FullDomain.subdomain, ApexDomain.apex_hostname,
            Artifact.id.label("artifact_id"), Artifact.content_key,
            ContentTypeCode.name.label("content_type"),
        )
        .join(url, url.id == capture.url_id)
        .join(FullDomain, FullDomain.id == url.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .join(Artifact, Artifact.id == artifact_id)
        .join(ContentTypeCode, ContentTypeCode.id == capture.content_type_code)
        .where(FullDomain.apex_domain_id == apex_domain_id)
        .order_by(capture.id.desc())
        .limit(limit)
    ))


def _row_payload(row: Row, *, kind: str) -> dict[str, object]:
    file_id, offset = unpack_artifact_id(row.artifact_id)
    payload: dict[str, object] = {
        "capture": {
            "kind": kind,
            "id": row.id,
            "captured_at_utc": f"{capture_finished_at(row.id):%Y-%m-%dT%H:%M:%SZ}",
            "http_status": 200 if row.http_status is None else row.http_status,
            "content_type": row.content_type,
        },
        "url": reconstruct_persisted_url(
            apex_hostname=row.apex_hostname, subdomain=row.subdomain, is_https=row.is_https, path=row.path,
        ),
        "artifact": {"file": f"{file_id:020d}.pack", "offset": offset, "size": artifact_size_bytes(row.content_key)},
    }
    if row.final_url_override is not None:
        payload["final_url"] = row.final_url_override
    return payload


def _captures_payload(*, apex_domain_id: int, capture_kind: str, limit: int) -> dict[str, object]:
    database_url = os.environ.get(_DATABASE_ENV, "").strip()
    if not database_url:
        raise EvidenceToolError(f"{_DATABASE_ENV} is required")
    kinds = ("get", "post") if capture_kind == "all" else (capture_kind,)
    engine = create_engine(database_url, poolclass=NullPool)
    try:
        with Session(engine) as db:
            captures = [
                _row_payload(row, kind=kind)
                for kind in kinds
                for row in _rows(db, kind, apex_domain_id=apex_domain_id, limit=limit)
            ]
    finally:
        engine.dispose()
    captures.sort(key=lambda item: item["capture"]["id"], reverse=True)  # type: ignore[index]
    return {
        "status": "ok",
        "apex_domain_id": apex_domain_id,
        "capture_kind": capture_kind,
        "per_kind_limit": limit,
        "capture_count": len(captures),
        "captures": captures,
    }


def _apexes_payload(*, query: str, limit: int) -> dict[str, object]:
    database_url = os.environ.get(_DATABASE_ENV, "").strip()
    if not database_url:
        raise EvidenceToolError(f"{_DATABASE_ENV} is required")
    engine = create_engine(database_url, poolclass=NullPool)
    try:
        with Session(engine) as db:
            return {"status": "ok", **search_apexes(db, query=query, limit=limit)}
    finally:
        engine.dispose()


def _export_payload(*, capture_kind: str, capture_id: int, output: Path) -> dict[str, object]:
    database_url = os.environ.get(_DATABASE_ENV, "").strip()
    packfiles = os.environ.get("AICHIVER_ARTIFACT_PACKFILE_ROOT", "").strip()
    if not database_url or not packfiles:
        raise EvidenceToolError(f"{_DATABASE_ENV} and AICHIVER_ARTIFACT_PACKFILE_ROOT are required")
    engine = create_engine(database_url, poolclass=NullPool)
    try:
        with Session(engine) as db:
            selection = capture_lookup.capture_selection(db, capture_kind=capture_kind, capture_id=capture_id)
            if selection is None:
                raise EvidenceToolError(f"capture {capture_kind}:{capture_id} does not exist")
            storage = LocalArtifactStorage(Path(packfiles).parent, packfile_max_bytes=1)
            body = capture_lookup.read_selection_bytes(selection, storage=storage)
            to_stdout = output in _STDOUT_PATHS
            if to_stdout:
                sys.stdout.buffer.write(body)
            else:
                output.write_bytes(body)
            return {
                "status": "ok", "output": "-" if to_stdout else str(output.resolve()), "size": len(body),
                "url": selection.original_url,
                "final_url": selection.capture.final_url_override or selection.original_url,
                "capture": {
                    "kind": capture_kind, "id": capture_id,
                    "captured_at_utc": f"{capture_finished_at(capture_id):%Y-%m-%dT%H:%M:%SZ}",
                    "http_status": capture_lookup.response_status(selection),
                    "content_type": encode_response_content_type_identity(
                        selection.response_content_type, selection.response_content_encoding,
                    ),
                },
            }
    finally:
        engine.dispose()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="List bounded, read-only capture and artifact-range evidence."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    apexes = subparsers.add_parser("apexes", help="Search domain names and see current/in-progress packages")
    apexes.add_argument("--query", required=True, help="Case-insensitive literal substring of an apex hostname")
    apexes.add_argument("--limit", type=_integer_argument(1, _MAX_LIMIT), default=20)
    captures = subparsers.add_parser(
        "captures",
        help="List recent graph-verified captures for one apex domain",
    )
    captures.add_argument(
        "--apex-domain-id",
        required=True,
        type=_integer_argument(SIGNED_INT32_MIN, SIGNED_INT32_MAX),
        help="Apex id from the target catalog",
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
    export = subparsers.add_parser("export", help="Copy one verified Capture body to a scratch file")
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
            payload = _apexes_payload(query=args.query, limit=args.limit)
        else:
            payload = _captures_payload(apex_domain_id=args.apex_domain_id, capture_kind=args.kind, limit=args.limit)
    except Exception as exc:
        payload = {"status": "error", "error_type": type(exc).__name__, "message": str(exc)[:2_000]}
        returncode = 1
    else:
        returncode = 0
    stream = sys.stderr if args.command == "export" and args.output in _STDOUT_PATHS else sys.stdout
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")), file=stream)
    return returncode


if __name__ == "__main__":
    raise SystemExit(main())
