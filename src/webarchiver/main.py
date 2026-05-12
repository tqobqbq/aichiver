from __future__ import annotations

import argparse
import json
import re

import uvicorn

from webarchiver.ai.providers.claude import ClaudeProvider
from webarchiver.api.app import app
from webarchiver.api.runtime import archive_service
from webarchiver.application.storage_lifecycle import audit_artifact_storage, cleanup_orphan_artifacts
from webarchiver.db.session import SessionLocal
from webarchiver.readiness import build_ai_provider_status, build_readiness_snapshot
from webarchiver.search.indexing import rebuild_capture_search_documents
from webarchiver.settings import get_settings

_SENSITIVE_KEY_MARKERS = ("api_key", "secret", "token", "password")
_SENSITIVE_CONFIG_FIELDS = {
    "database_url",
    "trial_database_url",
    "secret_key",
    "s3_access_key_id",
    "s3_secret_access_key",
}
_SECRET_VALUE_PATTERN = re.compile(
    r"(sk-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35})"
)
_AI_PROVIDER_SMOKE_SNAPSHOT = {
    "url": "https://example.com/webarchiver-smoke",
    "title": "WebArchiver AI provider smoke",
    "text": "A small deterministic page snapshot used to verify the configured LLM provider path.",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="WebArchiver CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve_parser = subparsers.add_parser("serve", help="Run the API server")
    serve_parser.add_argument("--host", default=None)
    serve_parser.add_argument("--port", type=int, default=None)

    subparsers.add_parser("print-config", help="Print resolved configuration")
    subparsers.add_parser("ai-provider-status", help="Print sanitized AI provider configuration status")
    subparsers.add_parser("ai-provider-smoke", help="Call the configured AI provider with a small smoke prompt")
    subparsers.add_parser("readiness-snapshot", help="Print readiness snapshot from the configured database")
    subparsers.add_parser(
        "bootstrap",
        help="Create tables, seed codebooks, and register baseline scripts",
    )
    storage_parser = subparsers.add_parser(
        "storage-audit",
        help="Audit artifact storage for DB-unreferenced orphan objects",
    )
    storage_parser.add_argument("--prefix", default=None, help="Only inspect storage keys under this prefix")
    storage_parser.add_argument("--limit", type=int, default=100, help="Maximum orphan keys to return or delete")
    storage_parser.add_argument("--delete", action="store_true", help="Delete the reported orphan keys")

    search_index_parser = subparsers.add_parser(
        "search-reindex",
        help="Rebuild capture search documents from stored captures",
    )
    search_index_parser.add_argument("--limit", type=int, default=500, help="Maximum GET and POST captures to index")

    frontier_expire_parser = subparsers.add_parser(
        "frontier-expire-leases",
        help="Mark expired claimed frontier leases as expired",
    )
    frontier_expire_parser.add_argument("--limit", type=int, default=100, help="Maximum stale leases to expire")
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    settings = get_settings()

    if args.command == "print-config":
        print(json.dumps(_public_settings_payload(settings), indent=2))
        return

    if args.command == "ai-provider-status":
        print(json.dumps(build_ai_provider_status(), indent=2, sort_keys=True))
        return

    if args.command == "ai-provider-smoke":
        smoke_result = build_ai_provider_smoke()
        print(json.dumps(smoke_result, indent=2, sort_keys=True))
        if smoke_result.get("status") == "error":
            raise SystemExit(1)
        return

    if args.command == "readiness-snapshot":
        db = SessionLocal()
        exit_code = 0
        try:
            result = build_readiness_snapshot(db)
        except Exception as exc:
            exit_code = 1
            result = {
                "status": "error",
                "command": "readiness-snapshot",
                "error_kind": type(exc).__name__,
                "message": _redact_secret_values(str(exc)),
            }
        finally:
            db.close()
        print(json.dumps(result, indent=2, sort_keys=True))
        if exit_code:
            raise SystemExit(exit_code)
        return

    if args.command == "bootstrap":
        db = SessionLocal()
        try:
            result = archive_service.bootstrap(db)
        finally:
            db.close()
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "storage-audit":
        db = SessionLocal()
        try:
            if args.delete:
                result = cleanup_orphan_artifacts(db, prefix=args.prefix, limit=args.limit)
            else:
                result = audit_artifact_storage(db, prefix=args.prefix, limit=args.limit)
        finally:
            db.close()
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "search-reindex":
        db = SessionLocal()
        try:
            result = rebuild_capture_search_documents(db, limit=args.limit)
        finally:
            db.close()
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "frontier-expire-leases":
        db = SessionLocal()
        try:
            rows = archive_service.frontier_runner.expire_stale_leases(db, limit=args.limit)
            result = {
                "expired_count": len(rows),
                "items": [_serialize_frontier_lease(row) for row in rows],
            }
        finally:
            db.close()
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "serve":
        uvicorn.run(app, host=args.host or settings.host, port=args.port or settings.port)
        return

    parser.error(f"Unknown command: {args.command}")


def build_ai_provider_smoke(*, provider: object | None = None) -> dict[str, object]:
    provider = provider or ClaudeProvider()
    provider_status = _provider_status_for_smoke(provider)
    try:
        result = provider.summarize_page(dict(_AI_PROVIDER_SMOKE_SNAPSHOT))
    except Exception as exc:
        return {
            "status": "error",
            "stage": "summarize_page",
            "error_kind": type(exc).__name__,
            "message": _redact_secret_values(str(exc)),
            "provider_status": provider_status,
        }
    summary = str(result.get("summary") or "").strip() if isinstance(result, dict) else ""
    prompt = result.get("prompt") if isinstance(result, dict) else {}
    lineage = result.get("lineage") if isinstance(result, dict) else {}
    public_lineage = _public_mapping(lineage if isinstance(lineage, dict) else {})
    public_prompt = {
        "key": prompt.get("key") if isinstance(prompt, dict) else None,
        "version": prompt.get("version") if isinstance(prompt, dict) else None,
        "schema_name": prompt.get("schema_name") if isinstance(prompt, dict) else None,
    }
    if not summary:
        return {
            "status": "error",
            "stage": result.get("stage") if isinstance(result, dict) else "summarize_page",
            "error_kind": "InvalidProviderOutput",
            "message": "AI provider smoke response did not include a non-empty summary",
            "provider": result.get("provider") if isinstance(result, dict) else None,
            "model": result.get("model") if isinstance(result, dict) else None,
            "summary_present": False,
            "summary_length": 0,
            "lineage": public_lineage,
            "prompt": public_prompt,
            "provider_status": provider_status,
        }
    return {
        "status": result.get("status") if isinstance(result, dict) else "unknown",
        "stage": result.get("stage") if isinstance(result, dict) else "summarize_page",
        "provider": result.get("provider") if isinstance(result, dict) else None,
        "model": result.get("model") if isinstance(result, dict) else None,
        "summary_present": True,
        "summary_length": len(summary),
        "confidence": result.get("confidence") if isinstance(result, dict) else None,
        "lineage": public_lineage,
        "prompt": public_prompt,
        "provider_status": provider_status,
    }


def _public_mapping(payload: dict[str, object]) -> dict[str, object]:
    return {
        key: value
        for key, value in payload.items()
        if not any(marker in key.lower() for marker in _SENSITIVE_KEY_MARKERS)
    }


def _redact_secret_values(text: str) -> str:
    return _SECRET_VALUE_PATTERN.sub("[REDACTED]", text)


def _provider_status_for_smoke(provider: object) -> dict[str, object]:
    config_resolver = getattr(provider, "_config_resolver", None)
    if not callable(config_resolver):
        return build_ai_provider_status()
    return build_ai_provider_status(config_resolver=config_resolver)


def _public_settings_payload(settings: object) -> dict[str, object]:
    payload = settings.model_dump()
    return {
        key: "[REDACTED]" if key in _SENSITIVE_CONFIG_FIELDS and value is not None else value
        for key, value in payload.items()
    }


def _serialize_frontier_lease(row: object) -> dict[str, object]:
    expires_at = getattr(row, "expires_at", None)
    finished_at = getattr(row, "finished_at", None)
    created_at = getattr(row, "created_at", None)
    return {
        "id": getattr(row, "id", None),
        "url_id": getattr(row, "url_id", None),
        "url": getattr(row, "url", None),
        "lease_token": getattr(row, "lease_token", None),
        "status": getattr(row, "status", None),
        "expires_at": expires_at.isoformat() if expires_at else None,
        "finished_at": finished_at.isoformat() if finished_at else None,
        "result": getattr(row, "result_json", None),
        "created_at": created_at.isoformat() if created_at else None,
    }


if __name__ == "__main__":
    main()
