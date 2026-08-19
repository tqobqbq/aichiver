from __future__ import annotations

from aichiver.site_ai.authoring.tools.context import SiteAiToolContext


def list_reference_files(
    context: SiteAiToolContext,
    arguments: dict[str, object],
) -> dict[str, object]:
    root = _reference_root(context)
    if root is None:
        return _reference_unavailable(
            "the verified production reference tree is unavailable"
        )
    from aichiver.site_ai.authoring.generation.reference import list_reference_files

    return list_reference_files(
        root,
        expected_sha256=context.reference_sha256,
        prefix=str(arguments.get("prefix") or ""),
        limit=arguments.get("limit", 100),
        offset=arguments.get("offset", 0),
    )


def read_reference_file(
    context: SiteAiToolContext,
    arguments: dict[str, object],
) -> dict[str, object]:
    root = _reference_root(context)
    if root is None:
        return _reference_unavailable(
            "the verified production reference tree is unavailable"
        )
    from aichiver.site_ai.authoring.generation.reference import read_reference_file

    return read_reference_file(
        root,
        expected_sha256=context.reference_sha256,
        path=str(arguments.get("path") or ""),
        symbol=(
            str(arguments["symbol"]) if arguments.get("symbol") is not None else None
        ),
        offset=arguments.get("offset", 0),
        max_chars=arguments.get("max_chars", 12_000),
    )


def search_reference_files(
    context: SiteAiToolContext,
    arguments: dict[str, object],
) -> dict[str, object]:
    root = _reference_root(context)
    if root is None:
        return _reference_unavailable(
            "the verified production source snapshot is unavailable"
        )
    from aichiver.site_ai.authoring.generation.reference import search_reference_files

    return search_reference_files(
        root,
        expected_sha256=context.reference_sha256,
        query=str(arguments.get("query") or ""),
        prefix=str(arguments.get("prefix") or ""),
        limit=arguments.get("limit", 50),
        offset=arguments.get("offset", 0),
    )


def _reference_root(context: SiteAiToolContext) -> str | None:
    root = str(context.reference_root or "").strip()
    return root or None


def _reference_unavailable(message: str) -> dict[str, object]:
    return {
        "status": "error",
        "error": "reference_unavailable",
        "message": message,
    }


__all__ = [
    "list_reference_files",
    "read_reference_file",
    "search_reference_files",
]
