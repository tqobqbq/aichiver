from __future__ import annotations

import argparse
import json

import uvicorn

from webarchiver.api.app import app
from webarchiver.api.runtime import archive_service
from webarchiver.db.session import SessionLocal
from webarchiver.readiness import build_ai_provider_status
from webarchiver.settings import get_settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="WebArchiver CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve_parser = subparsers.add_parser("serve", help="Run the API server")
    serve_parser.add_argument("--host", default=None)
    serve_parser.add_argument("--port", type=int, default=None)

    subparsers.add_parser("print-config", help="Print resolved configuration")
    subparsers.add_parser("ai-provider-status", help="Print sanitized AI provider configuration status")
    subparsers.add_parser(
        "bootstrap",
        help="Create tables, seed codebooks, and register baseline scripts",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    settings = get_settings()

    if args.command == "print-config":
        print(settings.model_dump_json(indent=2))
        return

    if args.command == "ai-provider-status":
        print(json.dumps(build_ai_provider_status(), indent=2, sort_keys=True))
        return

    if args.command == "bootstrap":
        db = SessionLocal()
        try:
            result = archive_service.bootstrap(db)
        finally:
            db.close()
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "serve":
        uvicorn.run(app, host=args.host or settings.host, port=args.port or settings.port)
        return

    parser.error(f"Unknown command: {args.command}")


if __name__ == "__main__":
    main()
