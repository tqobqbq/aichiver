"""Build and serve a clean-room production-source snapshot for site AI.

The model may inspect the complete *relevant production implementation*, but it
must not inherit the repository's evaluation harness, tests, prior artifacts,
local configuration, credentials, generated packages, or instruction files.
This module therefore copies the physical working tree through a positive
source profile.  Allowed dirty and untracked files are included; Git history is
not consulted.

Every copied file is plain UTF-8 text, non-executable, and individually hashed.
``SOURCE_SNAPSHOT.json`` contains only relative model-visible paths and hashes.
Validation recomputes the complete file set and aggregate digest, so additions,
deletions, edits, symlinks, and special files fail closed.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import stat
from bisect import bisect_right
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aichiver.site_ai.package.path_safety import (
    PathSafetyError,
    assert_no_symlinks,
    require_outside,
    resolve_under,
)

REFERENCE_PROFILE = "aichiver-site-ai-production-source-snapshot-v66"
REFERENCE_MANIFEST_VERSION = 1
REFERENCE_MANIFEST_FILE = "SOURCE_SNAPSHOT.json"
REFERENCE_README_FILE = "AGENT_REFERENCE.md"

_REFERENCE_LIST_MAX = 200
_REFERENCE_READ_MAX_CHARS = 50_000
_REFERENCE_SEARCH_MAX_QUERY_CHARS = 256
_REFERENCE_SEARCH_MAX_MATCHES = 10_000
_REFERENCE_MAX_FILE_BYTES = 1_500_000
_REFERENCE_MAX_TOTAL_BYTES = 16_000_000
_REFERENCE_MAX_FILES = 2_000

# These roots contain the production implementation needed to understand fresh
# package authoring and execution.  Tests, benchmark drivers, local
# data/configuration, and authored packages are deliberately not source roots.
_SOURCE_TREES = (
    "src/site_package_sdk",
    "src/aichiver",
    "src/aichiver_site_package_sdk",
    "migrations",
    "frontend/src",
)
_SOURCE_DIRECT_FILES = frozenset(
    {
        "Makefile",
        "README.md",
        "pyproject.toml",
        "frontend/index.html",
        "frontend/package.json",
        "frontend/tsconfig.app.json",
        "frontend/tsconfig.json",
        "frontend/tsconfig.node.json",
        "frontend/vite.config.ts",
        "config/topic-learning-policy.json",
        "config/url-safety-policy.json",
        "docs/architecture.md",
        "docs/persistence-principles.md",
        "docs/repository-structure.md",
        "docs/requirements-and-framework.md",
        "docs/script-authoring.md",
        "docs/script-runtime.md",
        "docs/security.md",
        "docs/site-ai-package-sdk-design-and-execution-plan.md",
    }
)
_SOURCE_EXCLUDED_FILES = frozenset(
    {
        # Host-only review/evaluation implementations are not package authoring
        # interfaces and can reveal acceptance or generation-control internals.
        # authoring_tool_contract.py remains because the pinned MCP runtime
        # imports it before serving any model tool request.
        "src/aichiver/site_ai/authoring/audit.py",
        "src/aichiver/site_ai/authoring/review/knowledge.py",
    }
)
# These host-control modules remain in the signed source tree because the
# anonymous MCP subprocess imports from that same pinned tree.  They are not
# candidate interfaces, so the model-facing reference tools must treat them as
# absent.  The Codex workspace has no filesystem route to this runtime tree.
_MODEL_HIDDEN_SOURCE_FILES = frozenset(
    {
        # These files must remain in the signed runtime snapshot because the
        # authoring MCP imports them.  Their effective prompt/schema/reference
        # text is already injected, however, and exposing their source would
        # duplicate input and reveal the model-visibility implementation.
        "src/aichiver/site_ai/authoring/generation/reference.py",
        "src/aichiver/site_ai/authoring/process/lock_guard.py",
        "src/aichiver/site_ai/authoring/agents/failures.py",
        "src/aichiver/site_ai/authoring/agents/session_driver.py",
        "src/aichiver/site_ai/authoring/generation/constraints.py",
        "src/aichiver/site_ai/authoring/generation/conversation.py",
        "src/aichiver/site_ai/authoring/generation/errors.py",
        "src/aichiver/site_ai/authoring/generation/metrics.py",
        "src/aichiver/site_ai/authoring/generation/prompt_routing.py",
        "src/aichiver/site_ai/authoring/generation/provider.py",
        "src/aichiver/site_ai/authoring/generation/target_catalog.py",
        "src/aichiver/site_ai/authoring/generation/target_selection.py",
        "src/aichiver/site_ai/authoring/generation/visibility_inputs.py",
        "src/aichiver/site_ai/authoring/generation/workflow_admission.py",
        "src/aichiver/site_ai/authoring/generation/workflow_conversation.py",
        "src/aichiver/site_ai/authoring/generation/workflow_inputs.py",
        "src/aichiver/site_ai/authoring/generation/workflow_invocation.py",
        "src/aichiver/site_ai/authoring/generation/workflow_policy.py",
        "src/aichiver/site_ai/authoring/agents/codex/turn.py",
        # Stream limits are host-side admission policy. Exposing their names
        # would disclose the operator budget surface to the model.
        "src/aichiver/site_ai/authoring/agents/codex/stream_budget.py",
        "src/aichiver/site_ai/authoring/generation/flow.py",
        "src/aichiver/site_ai/authoring/generation/prompts.py",
        "src/aichiver/site_ai/authoring/agents/supervisor.py",
        "src/aichiver/site_ai/authoring/generation/workflow_adapter.py",
        "src/aichiver/site_ai/authoring/tools/broker/audit.py",
        "src/aichiver/site_ai/authoring/tools/broker/budget.py",
        "src/aichiver/site_ai/authoring/tools/broker/models.py",
        "src/aichiver/site_ai/authoring/tools/broker/lifetime.py",
        "src/aichiver/site_ai/authoring/tools/broker/stage_gate.py",
        "src/aichiver/site_ai/authoring/tools/broker/broker.py",
        "src/aichiver/site_ai/authoring/tools/broker/transport.py",
        "src/aichiver/site_ai/authoring/tools/contracts.py",
        "src/aichiver/site_ai/authoring/review/candidate_visibility.py",
        "src/aichiver/site_ai/authoring/generation/guide.py",
        "src/aichiver/site_ai/authoring/visibility/__init__.py",
        "src/aichiver/site_ai/authoring/visibility/aggregate.py",
        "src/aichiver/site_ai/authoring/visibility/codex_rollout.py",
        "src/aichiver/site_ai/authoring/visibility/credentials.py",
        "src/aichiver/site_ai/authoring/visibility/mcp.py",
        "src/aichiver/site_ai/authoring/visibility/models.py",
        "src/aichiver/site_ai/authoring/visibility/python_source.py",
        "src/aichiver/site_ai/authoring/visibility/scan.py",
        "src/aichiver/site_ai/authoring/preflight/codex.py",
        "src/aichiver/site_ai/authoring/preflight/database.py",
        "src/aichiver/site_ai/authoring/preflight/filesystem.py",
        "src/aichiver/site_ai/authoring/preflight/host.py",
        "src/aichiver/site_ai/authoring/preflight/mcp.py",
        "src/aichiver/site_ai/authoring/preflight/paths.py",
        "src/aichiver/site_ai/authoring/preflight/providers.py",
        "src/aichiver/site_ai/authoring/preflight/report.py",
        "src/aichiver/site_ai/authoring/tools/catalog.py",
    }
)
_REQUIRED_SOURCE_FILES = frozenset(
    {
        "docs/requirements-and-framework.md",
        "docs/script-authoring.md",
        "docs/script-runtime.md",
        "docs/site-ai-package-sdk-design-and-execution-plan.md",
        "src/site_package_sdk/__init__.py",
        "src/aichiver/site_ai/authoring/generation/prompts.py",
        "src/aichiver/site_ai/authoring/generation/guide.py",
        "src/aichiver/site_ai/package/contract.py",
        "src/aichiver/site_ai/runtime/context/archive.py",
        "src/aichiver/site_ai/runtime/context/base.py",
        "src/aichiver/site_ai/runtime/context/browser.py",
        "src/aichiver/site_ai/runtime/context/controls.py",
        "src/aichiver/site_ai/runtime/context/factory.py",
        "src/aichiver/site_ai/runtime/context/http.py",
        "src/aichiver/site_ai/runtime/context/urls.py",
        "src/aichiver/site_ai/runtime/dispatch.py",
        "src/aichiver/site_ai/runtime/protocol/operations.py",
        "src/aichiver/site_ai/runtime/package_registry.py",
        "src/aichiver/site_ai/runtime/settlement/driver.py",
        "src/aichiver/site_ai/runtime/worker.py",
        "src/aichiver/site_ai/authoring/tools/catalog.py",
        "src/aichiver_site_package_sdk/__init__.py",
        "src/aichiver_site_package_sdk/base.py",
        "src/aichiver_site_package_sdk/context_types.py",
        "src/aichiver_site_package_sdk/pipelines/process_url.py",
    }
)
_SOURCE_TEXT_SUFFIXES = frozenset(
    {
        ".css",
        ".html",
        ".js",
        ".json",
        ".mako",
        ".md",
        ".py",
        ".pyi",
        ".sql",
        ".svg",
        ".toml",
        ".ts",
        ".tsx",
        ".txt",
        ".yaml",
        ".yml",
    }
)
_EXCLUDED_COMPONENTS = frozenset(
    {
        ".artifacts",
        ".cache",
        ".claude",
        ".codex",
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".venv",
        "__pycache__",
        "build",
        "coverage",
        "dist",
        "g2_benchmarks",
        "htmlcov",
        "node_modules",
        "site_packages",
        "test",
        "tests",
        "venv",
    }
)
_INSTRUCTION_FILE_NAMES = frozenset(
    {
        "agents.md",
        "agents.override.md",
        "claude.md",
        "rtk.md",
    }
)
_SENSITIVE_FILE_NAMES = frozenset(
    {
        ".npmrc",
        ".pypirc",
        "auth.json",
        "config.toml",
        "cookies.json",
        "credentials.json",
        "id_dsa",
        "id_ed25519",
        "id_rsa",
    }
)
_RUNTIME_SUFFIXES = (
    ".bak",
    ".db",
    ".db-shm",
    ".db-wal",
    ".jsonl",
    ".log",
    ".pem",
    ".pfx",
    ".p12",
    ".pyc",
    ".pyo",
    ".sqlite",
    ".sqlite3",
    ".swp",
    ".tmp",
    ".tsbuildinfo",
)
_EVALUATION_NAME_RE = re.compile(
    r"(?:^|[_.-])(?:benchmarks?|evaluations?|fixtures?|holdouts?|reports?|smoke|tests?)(?:[_.-]|$)",
    re.IGNORECASE,
)
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_SECRET_TOKEN_RE = re.compile(
    rb"(?:sk-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|"
    rb"AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35})"
)
_PRIVATE_KEY_RE = re.compile(rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")

# Root listings give the model a compact route into the source without forcing
# it to enumerate hundreds of files.  Literal search and direct reads remain
# available for every snapshot-indexed file.
_REFERENCE_ENTRYPOINTS: tuple[dict[str, object], ...] = (
    {
        "role": "package_runtime_contract",
        "purpose": (
            "authoritative route, handler, context, lifecycle, periodic, frontend, "
            "archive, and render contract"
        ),
        "path": "docs/script-runtime.md",
        "symbols": [],
    },
    {
        "role": "package_contract",
        "purpose": (
            "static fixed-entry validation for router.py:route and "
            "lifecycle.py:prepare/trial"
        ),
        "path": "src/aichiver/site_ai/package/contract.py",
        "symbols": ["ROUTER_PATH", "LIFECYCLE_PATH", "parse_package_contract"],
    },
    {
        "role": "public_sdk",
        "purpose": "stable package-facing facade for handlers, contexts, and results",
        "path": "src/site_package_sdk/__init__.py",
        "symbols": ["ProcessUrlResult", "CaptureRef", "RenderResult"],
    },
    {
        "role": "handler_defaults",
        "purpose": "optional default admission, process-hook, and render pipelines",
        "path": "src/aichiver_site_package_sdk/base.py",
        "symbols": ["DefaultSiteScript", "default_url_admission"],
    },
    {
        "role": "package_contexts",
        "purpose": (
            "typed route, operation, lifecycle, periodic, frontend-action, and "
            "read-only-convention render context surfaces"
        ),
        "path": "src/aichiver_site_package_sdk/context_types.py",
        "symbols": [
            "RouteContext",
            "PackageOperationContext",
            "LifecyclePrepareContext",
            "RenderContext",
        ],
    },
    {
        "role": "default_process_pipeline",
        "purpose": "stable default hook order available for per-handler customization",
        "path": "src/aichiver_site_package_sdk/pipelines/process_url.py",
        "symbols": ["default_process_hooks"],
    },
    {
        "role": "operation_contract",
        "purpose": "strict request types and envelopes for disposable-worker operations",
        "path": "src/aichiver/site_ai/runtime/protocol/operations.py",
        "symbols": ["OperationEnvelope", "ProcessUrlOperation", "RenderOperation"],
    },
    {
        "role": "direct_context_factory",
        "purpose": "operation-specific contexts built from explicit runtime dependencies",
        "path": "src/aichiver/site_ai/runtime/context/factory.py",
        "symbols": ["DirectContextFactory"],
    },
    {
        "role": "direct_context_models",
        "purpose": "root-session context values exposed to fully trusted package code",
        "path": "src/aichiver/site_ai/runtime/context/base.py",
        "symbols": ["DirectContextDependencies", "DirectProcessUrlContext"],
    },
    {
        "role": "direct_url_admission",
        "purpose": (
            "same-worker source-to-target routing, exact-bool admission, and "
            "transaction-bound frontier mutation"
        ),
        "path": "src/aichiver/site_ai/runtime/context/urls.py",
        "symbols": ["DirectUrls"],
    },
    {
        "role": "direct_archive",
        "purpose": "archived response-body byte persistence and typed capture reads",
        "path": "src/aichiver/site_ai/runtime/context/archive.py",
        "symbols": ["DirectArchive"],
    },
    {
        "role": "direct_extension_controls",
        "purpose": "root-transaction periodic scheduling and prepare-only frontend registration",
        "path": "src/aichiver/site_ai/runtime/context/controls.py",
        "symbols": ["DirectPeriodicControl", "DirectFrontendRegistration"],
    },
    {
        "role": "trusted_worker",
        "purpose": "one fully trusted disposable process for one operation",
        "path": "src/aichiver/site_ai/runtime/worker.py",
        "symbols": ["TrustedPackageWorker"],
    },
    {
        "role": "operation_dispatch",
        "purpose": "trusted package invocation and operation-specific transaction outcome",
        "path": "src/aichiver/site_ai/runtime/dispatch.py",
        "symbols": ["dispatch_operation"],
    },
    {
        "role": "package_loading",
        "purpose": "revision-namespaced loading for live and exact package snapshots",
        "path": "src/aichiver/site_ai/runtime/package_registry.py",
        "symbols": ["PackageRegistry", "PackageSnapshot"],
    },
)
_PROFILE_MARKER = f"Profile: `{REFERENCE_PROFILE}`."


@dataclass(frozen=True, slots=True)
class _SourceFile:
    path: str
    payload: bytes
    sha256: str

    @property
    def size(self) -> int:
        return len(self.payload)

    def fingerprint(self) -> dict[str, object]:
        return {"path": self.path, "bytes": self.size, "sha256": self.sha256}


def build_agent_reference_tree(
    source_root: str | Path,
    destination: str | Path,
    *,
    forbidden_literals: Iterable[object] = (),
) -> dict[str, object]:
    """Copy a stable, positive-profile production snapshot into destination.

    The physical working tree is read twice.  A change in file membership or
    content between the two passes aborts the build rather than producing a
    mixed-generation snapshot.
    """

    source_lexical = Path(source_root).expanduser()
    if source_lexical.is_symlink():
        raise PathSafetyError("production source root must not be a symlink")
    source = source_lexical.resolve(strict=True)
    if not source.is_dir():
        raise NotADirectoryError("production source root is not a directory")
    target_lexical = Path(destination).expanduser()
    if target_lexical.is_symlink():
        raise PathSafetyError("agent reference destination must not be a symlink")
    target = target_lexical.resolve(strict=False)
    require_outside(target, source, label="agent reference tree")
    if target.exists():
        if not target.is_dir() or any(target.iterdir()):
            raise ValueError("agent reference destination is not empty")
    else:
        target.mkdir(parents=True, exist_ok=True)

    forbidden = _normalized_forbidden_literals(forbidden_literals)
    first = _collect_source_files(source, forbidden_literals=forbidden)
    second = _collect_source_files(source, forbidden_literals=forbidden)
    if _source_pass_signature(first) != _source_pass_signature(second):
        raise RuntimeError("production source changed while snapshot was being built")

    for source_file in first:
        _write_snapshot_file(target / source_file.path, source_file.payload)

    readme_payload = _reference_readme(first).encode("utf-8")
    _write_snapshot_file(target / REFERENCE_README_FILE, readme_payload)
    content_files = [
        *first,
        _SourceFile(
            path=REFERENCE_README_FILE,
            payload=readme_payload,
            sha256=hashlib.sha256(readme_payload).hexdigest(),
        ),
    ]
    content_files.sort(key=lambda item: item.path)
    aggregate = _aggregate_fingerprints(item.fingerprint() for item in content_files)
    manifest_payload: dict[str, object] = {
        "aggregate_sha256": aggregate,
        "file_count": len(content_files),
        "files": [item.fingerprint() for item in content_files],
        "profile": REFERENCE_PROFILE,
        "scope": "model-visible relevant production source",
        "version": REFERENCE_MANIFEST_VERSION,
    }
    manifest_bytes = _manifest_bytes(manifest_payload)
    _write_snapshot_file(target / REFERENCE_MANIFEST_FILE, manifest_bytes)

    validated = _load_and_validate_snapshot(
        target,
        expected_sha256=aggregate,
        forbidden_literals=forbidden,
    )
    manifest_fingerprint = {
        "path": REFERENCE_MANIFEST_FILE,
        "bytes": len(manifest_bytes),
        "sha256": hashlib.sha256(manifest_bytes).hexdigest(),
    }
    model_visible_files = [*validated["files"], manifest_fingerprint]
    model_visible_files.sort(key=lambda row: str(row["path"]))
    return {
        "profile": REFERENCE_PROFILE,
        "root": str(target),
        "file_count": len(model_visible_files),
        "content_file_count": len(validated["files"]),
        "total_bytes": sum(int(row["bytes"]) for row in model_visible_files),
        "sha256": aggregate,
        "manifest_sha256": manifest_fingerprint["sha256"],
        "files": model_visible_files,
    }


def validate_agent_reference_tree(
    reference_root: str | Path,
    *,
    expected_sha256: str | None = None,
    forbidden_literals: Iterable[object] = (),
) -> dict[str, object]:
    """Fail closed unless the complete tree matches its content manifest."""

    snapshot = _load_and_validate_snapshot(
        _validated_reference_root(reference_root),
        expected_sha256=expected_sha256,
        forbidden_literals=_normalized_forbidden_literals(forbidden_literals),
    )
    return {
        "status": "ok",
        "profile": REFERENCE_PROFILE,
        "file_count": len(snapshot["files"]) + 1,
        "content_file_count": len(snapshot["files"]),
        "sha256": snapshot["aggregate_sha256"],
        "manifest_sha256": snapshot["manifest_sha256"],
    }


def list_reference_files(
    reference_root: str | Path,
    *,
    expected_sha256: str | None = None,
    prefix: str = "",
    limit: int = 100,
    offset: int = 0,
) -> dict[str, object]:
    """List manifest-verified relative files with bounded pagination."""

    root = _validated_reference_root(reference_root)
    snapshot = _load_and_validate_snapshot(
        root,
        expected_sha256=expected_sha256,
    )
    relative = _reference_relative_path(prefix, allow_empty=True, label="prefix")
    permitted = _snapshot_paths_below(
        _model_visible_snapshot_paths(snapshot),
        relative,
    )
    if not permitted:
        raise FileNotFoundError(
            f"reference prefix does not exist: {relative.as_posix()}"
        )
    bounded_limit = _bounded_int(
        limit,
        default=100,
        minimum=1,
        maximum=_REFERENCE_LIST_MAX,
    )
    bounded_offset = _bounded_int(
        offset,
        default=0,
        minimum=0,
        maximum=1_000_000,
    )

    metadata = _snapshot_metadata(snapshot)
    files = [metadata[path] for path in permitted]
    page = (
        []
        if not relative.parts
        else files[bounded_offset : bounded_offset + bounded_limit]
    )
    next_offset = bounded_offset + len(page)
    return {
        "status": "ok",
        "profile": REFERENCE_PROFILE,
        "prefix": relative.as_posix() if relative.parts else "",
        "offset": bounded_offset,
        "limit": bounded_limit,
        "total": len(files),
        "items": page,
        "next_offset": (
            next_offset if relative.parts and next_offset < len(files) else None
        ),
        **(
            {"reference_workflow": _reference_workflow(root, snapshot)}
            if not relative.parts
            else {}
        ),
    }


def read_reference_file(
    reference_root: str | Path,
    *,
    expected_sha256: str | None = None,
    path: str,
    symbol: str | None = None,
    offset: int = 0,
    max_chars: int = 12_000,
) -> dict[str, object]:
    """Read one manifest-verified UTF-8 file page or top-level symbol."""

    root = _validated_reference_root(reference_root)
    snapshot = _load_and_validate_snapshot(
        root,
        expected_sha256=expected_sha256,
    )
    metadata = _snapshot_metadata(snapshot)
    relative = _reference_relative_path(path, allow_empty=False, label="path")
    if relative.as_posix() not in _model_visible_snapshot_paths(snapshot):
        raise FileNotFoundError(
            f"reference file is outside the source snapshot: {relative.as_posix()}"
        )
    content = _read_reference_text(
        root,
        relative,
        fingerprint=metadata[relative.as_posix()],
    )
    projection: dict[str, object] = {}
    if symbol is not None:
        content, projection = _reference_symbol_projection(
            content,
            path=relative.as_posix(),
            symbol=symbol,
        )
    bounded_offset = _bounded_int(
        offset,
        default=0,
        minimum=0,
        maximum=len(content),
    )
    bounded_chars = _bounded_int(
        max_chars,
        default=12_000,
        minimum=1,
        maximum=_REFERENCE_READ_MAX_CHARS,
    )
    text = content[bounded_offset : bounded_offset + bounded_chars]
    next_offset = bounded_offset + len(text)
    return {
        "status": "ok",
        "profile": REFERENCE_PROFILE,
        "path": relative.as_posix(),
        **projection,
        "offset": bounded_offset,
        "max_chars": bounded_chars,
        "total_chars": len(content),
        "total_bytes": len(content.encode("utf-8")),
        "text": text,
        "next_offset": next_offset if next_offset < len(content) else None,
    }


def search_reference_files(
    reference_root: str | Path,
    *,
    expected_sha256: str | None = None,
    query: str,
    prefix: str = "",
    limit: int = 50,
    offset: int = 0,
) -> dict[str, object]:
    """Search for a bounded literal and return locations, never regex output."""

    needle = str(query)
    if (
        len(needle) < 2
        or len(needle) > _REFERENCE_SEARCH_MAX_QUERY_CHARS
        or "\x00" in needle
    ):
        raise ValueError(
            "reference search query must contain 2 to "
            f"{_REFERENCE_SEARCH_MAX_QUERY_CHARS} non-NUL characters"
        )
    bounded_limit = _bounded_int(limit, default=50, minimum=1, maximum=100)
    bounded_offset = _bounded_int(
        offset,
        default=0,
        minimum=0,
        maximum=_REFERENCE_SEARCH_MAX_MATCHES,
    )
    root = _validated_reference_root(reference_root)
    snapshot = _load_and_validate_snapshot(
        root,
        expected_sha256=expected_sha256,
    )
    relative = _reference_relative_path(prefix, allow_empty=True, label="prefix")
    paths = _snapshot_paths_below(
        _model_visible_snapshot_paths(snapshot),
        relative,
    )
    if not paths:
        raise FileNotFoundError(
            f"reference prefix does not exist: {relative.as_posix()}"
        )

    matches: list[dict[str, object]] = []
    metadata = _snapshot_metadata(snapshot)
    matched_files: set[str] = set()
    scanned_chars = 0
    truncated = False
    for relative_path in paths:
        content = _read_reference_text(
            root,
            Path(relative_path),
            fingerprint=metadata[relative_path],
        )
        scanned_chars += len(content)
        symbol_ranges = (
            _reference_search_symbol_ranges(content, path=relative_path)
            if needle in content
            else ()
        )
        symbol_starts = [item[0] for item in symbol_ranges]
        line_starts = [0]
        line_starts.extend(
            index + 1 for index, character in enumerate(content) if character == "\n"
        )
        start = 0
        while True:
            index = content.find(needle, start)
            if index < 0:
                break
            line_index = bisect_right(line_starts, index) - 1
            match = {
                "path": relative_path,
                "line": line_index + 1,
                "column": index - line_starts[line_index] + 1,
            }
            symbol = _reference_search_symbol_at(
                symbol_ranges,
                symbol_starts=symbol_starts,
                start=index,
                end=index + len(needle),
            )
            if symbol is not None:
                match["symbol"] = symbol
            matches.append(match)
            matched_files.add(relative_path)
            start = index + max(1, len(needle))
            if len(matches) >= _REFERENCE_SEARCH_MAX_MATCHES:
                truncated = True
                break
        if truncated:
            break

    page = matches[bounded_offset : bounded_offset + bounded_limit]
    next_offset = bounded_offset + len(page)
    return {
        "status": "ok",
        "profile": REFERENCE_PROFILE,
        "query_chars": len(needle),
        "prefix": relative.as_posix() if relative.parts else "",
        "offset": bounded_offset,
        "limit": bounded_limit,
        "total": len(matches),
        "total_is_lower_bound": truncated,
        "matched_file_count": len(matched_files),
        "scanned_file_count": len(paths),
        "scanned_chars": scanned_chars,
        "items": page,
        "next_offset": next_offset if next_offset < len(matches) else None,
    }


def _collect_source_files(
    source: Path,
    *,
    forbidden_literals: tuple[bytes, ...],
) -> list[_SourceFile]:
    relative_paths = set(_existing_direct_source_files(source))
    for relative_tree in _SOURCE_TREES:
        tree = _source_target(source, Path(relative_tree))
        if not tree.exists():
            continue
        if tree.is_symlink():
            raise PathSafetyError("production source profile contains a symlink")
        if not tree.is_dir():
            raise PathSafetyError("production source profile contains a special entry")
        relative_paths.update(_walk_source_tree(source, tree))

    missing = sorted(_REQUIRED_SOURCE_FILES - relative_paths)
    if missing:
        raise ValueError(
            "production source snapshot is missing required files: "
            + ", ".join(missing)
        )
    if len(relative_paths) > _REFERENCE_MAX_FILES:
        raise ValueError("production source snapshot contains too many files")

    collected: list[_SourceFile] = []
    total_bytes = 0
    for relative in sorted(relative_paths):
        payload = _read_source_bytes(source, Path(relative))
        if len(payload) > _REFERENCE_MAX_FILE_BYTES:
            raise ValueError("production source snapshot contains an oversized file")
        total_bytes += len(payload)
        if total_bytes > _REFERENCE_MAX_TOTAL_BYTES:
            raise ValueError("production source snapshot exceeds its byte budget")
        _validate_source_payload(payload, forbidden_literals=forbidden_literals)
        collected.append(
            _SourceFile(
                path=relative,
                payload=payload,
                sha256=hashlib.sha256(payload).hexdigest(),
            )
        )
    return collected


def _existing_direct_source_files(source: Path) -> list[str]:
    existing: list[str] = []
    for relative in sorted(_SOURCE_DIRECT_FILES):
        target = _source_target(source, Path(relative))
        if not target.exists():
            continue
        info = target.stat(follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode):
            raise PathSafetyError("production source profile contains a symlink")
        if not stat.S_ISREG(info.st_mode):
            raise PathSafetyError("production source profile contains a special entry")
        existing.append(relative)
    return existing


def _walk_source_tree(source: Path, directory: Path) -> list[str]:
    selected: list[str] = []
    try:
        entries = sorted(os.scandir(directory), key=lambda item: item.name)
    except OSError as exc:
        raise RuntimeError("production source tree could not be enumerated") from exc
    for entry in entries:
        path = Path(entry.path)
        relative = path.relative_to(source)
        try:
            info = entry.stat(follow_symlinks=False)
        except OSError as exc:
            raise RuntimeError(
                "production source entry could not be inspected"
            ) from exc
        if stat.S_ISLNK(info.st_mode):
            raise PathSafetyError("production source profile contains a symlink")
        if stat.S_ISDIR(info.st_mode):
            if _source_path_excluded(relative):
                continue
            selected.extend(_walk_source_tree(source, path))
            continue
        if not stat.S_ISREG(info.st_mode):
            raise PathSafetyError("production source profile contains a special entry")
        if _source_relative_allowed(relative):
            selected.append(relative.as_posix())
    return selected


def _source_relative_allowed(relative: Path) -> bool:
    if relative.as_posix() in _SOURCE_DIRECT_FILES:
        return True
    if relative.as_posix() in _MODEL_HIDDEN_SOURCE_FILES:
        return True
    if _source_path_excluded(relative):
        return False
    if relative.suffix.casefold() not in _SOURCE_TEXT_SUFFIXES:
        return False
    return any(
        relative == Path(root) or Path(root) in relative.parents
        for root in _SOURCE_TREES
    )


def _source_path_excluded(relative: Path) -> bool:
    if relative.as_posix() in _SOURCE_EXCLUDED_FILES:
        return True
    lowered_parts = tuple(part.casefold() for part in relative.parts)
    name = lowered_parts[-1] if lowered_parts else ""
    if any(part in _EXCLUDED_COMPONENTS for part in lowered_parts):
        return True
    if name in _INSTRUCTION_FILE_NAMES or name in _SENSITIVE_FILE_NAMES:
        return True
    if name == ".env" or name.startswith(".env."):
        return True
    if name.endswith("~") or name.endswith(_RUNTIME_SUFFIXES):
        return True
    return _EVALUATION_NAME_RE.search(name) is not None


def _source_target(source: Path, relative: Path) -> Path:
    walked = source
    for part in relative.parts:
        walked = walked / part
        if walked.is_symlink():
            raise PathSafetyError("production source profile contains a symlink")
    try:
        return resolve_under(source, relative, label="production source path")
    except PathSafetyError as exc:
        raise PathSafetyError("production source path escapes its root") from exc


def _read_source_bytes(source: Path, relative: Path) -> bytes:
    target = _source_target(source, relative)
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(target, flags)
    except OSError as exc:
        raise RuntimeError("production source file could not be opened") from exc
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise PathSafetyError("production source profile contains a special entry")
        chunks: list[bytes] = []
        remaining = _REFERENCE_MAX_FILE_BYTES + 1
        while remaining > 0:
            chunk = os.read(descriptor, min(65_536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        if remaining == 0 and os.read(descriptor, 1):
            raise ValueError("production source snapshot contains an oversized file")
        after = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    identity_before = (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    )
    identity_after = (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    )
    if identity_before != identity_after:
        raise RuntimeError("production source changed while it was being read")
    payload = b"".join(chunks)
    if len(payload) != after.st_size:
        raise RuntimeError("production source file changed while it was being read")
    return payload


def _validate_source_payload(
    payload: bytes,
    *,
    forbidden_literals: tuple[bytes, ...],
) -> None:
    if b"\x00" in payload:
        raise ValueError("production source snapshot accepts UTF-8 text only")
    try:
        payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("production source snapshot accepts UTF-8 text only") from exc
    if _SECRET_TOKEN_RE.search(payload) or _PRIVATE_KEY_RE.search(payload):
        raise ValueError("production source snapshot contains credential material")
    if any(literal in payload for literal in forbidden_literals):
        raise ValueError("production source snapshot contains a forbidden literal")


def _forbidden_literal(value: object) -> bytes:
    if isinstance(value, bytes):
        return value.strip()
    return str(value or "").strip().encode("utf-8")


def _normalized_forbidden_literals(values: Iterable[object]) -> tuple[bytes, ...]:
    return tuple(
        literal for item in values if len(literal := _forbidden_literal(item)) >= 4
    )


def _source_pass_signature(
    files: Iterable[_SourceFile],
) -> tuple[tuple[object, ...], ...]:
    return tuple((item.path, item.size, item.sha256) for item in files)


def _write_snapshot_file(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(
            path,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0),
            0o400,
        )
    except OSError as exc:
        raise RuntimeError("source snapshot destination could not be created") from exc
    try:
        view = memoryview(payload)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise OSError("short source snapshot write")
            view = view[written:]
        os.fsync(descriptor)
        os.fchmod(descriptor, 0o444)
    finally:
        os.close(descriptor)


def _manifest_bytes(payload: Mapping[str, object]) -> bytes:
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def _aggregate_fingerprints(
    fingerprints: Iterable[Mapping[str, object]],
) -> str:
    aggregate = hashlib.sha256()
    for row in sorted(fingerprints, key=lambda item: str(item["path"])):
        aggregate.update(str(row["path"]).encode("utf-8"))
        aggregate.update(b"\0")
        aggregate.update(str(row["bytes"]).encode("ascii"))
        aggregate.update(b"\0")
        aggregate.update(str(row["sha256"]).encode("ascii"))
        aggregate.update(b"\0")
    return aggregate.hexdigest()


def _load_and_validate_snapshot(
    root: Path,
    *,
    expected_sha256: str | None = None,
    forbidden_literals: tuple[bytes, ...] = (),
) -> dict[str, object]:
    assert_no_symlinks(root, label="agent reference tree")
    manifest_path = _reference_target(
        root, Path(REFERENCE_MANIFEST_FILE), label="manifest"
    )
    try:
        manifest_bytes = manifest_path.read_bytes()
    except OSError as exc:
        raise ValueError("agent reference tree manifest is unavailable") from exc
    if len(manifest_bytes) > _REFERENCE_MAX_FILE_BYTES:
        raise ValueError("agent reference tree manifest is oversized")
    _validate_source_payload(
        manifest_bytes,
        forbidden_literals=forbidden_literals,
    )
    try:
        payload = json.loads(manifest_bytes)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("agent reference tree manifest is invalid") from exc
    if not isinstance(payload, dict) or set(payload) != {
        "aggregate_sha256",
        "file_count",
        "files",
        "profile",
        "scope",
        "version",
    }:
        raise ValueError("agent reference tree manifest is invalid")
    if (
        payload.get("profile") != REFERENCE_PROFILE
        or payload.get("version") != REFERENCE_MANIFEST_VERSION
        or payload.get("scope") != "model-visible relevant production source"
    ):
        raise ValueError("agent reference tree manifest profile does not match")
    if _manifest_bytes(payload) != manifest_bytes:
        raise ValueError("agent reference tree manifest is not canonical")

    raw_files = payload.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        raise ValueError("agent reference tree manifest has no files")
    files: list[dict[str, object]] = []
    seen: set[str] = set()
    for raw_row in raw_files:
        if not isinstance(raw_row, dict) or set(raw_row) != {"bytes", "path", "sha256"}:
            raise ValueError("agent reference tree manifest file entry is invalid")
        path = raw_row.get("path")
        size = raw_row.get("bytes")
        digest = raw_row.get("sha256")
        if not isinstance(path, str):
            raise ValueError("agent reference tree manifest path is invalid")
        relative = _reference_relative_path(
            path, allow_empty=False, label="manifest path"
        )
        normalized = relative.as_posix()
        if normalized in seen or normalized == REFERENCE_MANIFEST_FILE:
            raise ValueError("agent reference tree manifest path is invalid")
        if normalized != REFERENCE_README_FILE and not _source_relative_allowed(
            relative
        ):
            raise ValueError(
                "agent reference tree manifest path is outside its source profile"
            )
        if (
            not isinstance(size, int)
            or isinstance(size, bool)
            or size < 0
            or size > _REFERENCE_MAX_FILE_BYTES
            or not isinstance(digest, str)
            or _SHA256_RE.fullmatch(digest) is None
        ):
            raise ValueError("agent reference tree manifest file entry is invalid")
        seen.add(normalized)
        files.append({"path": normalized, "bytes": size, "sha256": digest})
    if (
        not isinstance(payload.get("file_count"), int)
        or isinstance(payload.get("file_count"), bool)
        or payload["file_count"] != len(files)
        or len(files) > _REFERENCE_MAX_FILES
    ):
        raise ValueError("agent reference tree manifest file count is invalid")

    expected_files = {*seen, REFERENCE_MANIFEST_FILE}
    actual_files: set[str] = set()
    actual_directories: set[str] = set()
    try:
        entries = sorted(root.rglob("*"))
    except OSError as exc:
        raise RuntimeError("agent reference tree could not be inspected") from exc
    for path in entries:
        info = path.stat(follow_symlinks=False)
        relative = path.relative_to(root).as_posix()
        if stat.S_ISREG(info.st_mode):
            actual_files.add(relative)
        elif stat.S_ISDIR(info.st_mode):
            actual_directories.add(relative)
        else:
            raise PathSafetyError("agent reference tree contains a special entry")
    expected_directories = {
        parent.as_posix()
        for relative in expected_files
        for parent in Path(relative).parents
        if parent != Path(".")
    }
    if actual_files != expected_files or actual_directories != expected_directories:
        raise ValueError("agent reference tree file set does not match its manifest")

    verified: list[dict[str, object]] = []
    total_bytes = 0
    for row in sorted(files, key=lambda item: str(item["path"])):
        target = _reference_target(root, Path(str(row["path"])), label="manifest file")
        info = target.stat(follow_symlinks=False)
        if stat.S_IMODE(info.st_mode) & 0o222:
            raise ValueError("agent reference tree contains a writable file")
        try:
            content = target.read_bytes()
        except OSError as exc:
            raise RuntimeError("agent reference tree file could not be read") from exc
        total_bytes += len(content)
        if total_bytes > _REFERENCE_MAX_TOTAL_BYTES:
            raise ValueError("agent reference tree exceeds its byte budget")
        try:
            content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("agent reference tree file is not UTF-8 text") from exc
        _validate_source_payload(
            content,
            forbidden_literals=forbidden_literals,
        )
        digest = hashlib.sha256(content).hexdigest()
        if len(content) != row["bytes"] or digest != row["sha256"]:
            raise ValueError("agent reference tree file digest does not match")
        verified.append(dict(row))
    manifest_info = manifest_path.stat(follow_symlinks=False)
    if stat.S_IMODE(manifest_info.st_mode) & 0o222:
        raise ValueError("agent reference tree contains a writable file")
    aggregate = _aggregate_fingerprints(verified)
    declared_aggregate = payload.get("aggregate_sha256")
    if (
        not isinstance(declared_aggregate, str)
        or _SHA256_RE.fullmatch(declared_aggregate) is None
        or aggregate != declared_aggregate
        or (expected_sha256 is not None and aggregate != expected_sha256)
    ):
        raise ValueError("agent reference tree aggregate digest does not match")
    readme = _reference_target(root, Path(REFERENCE_README_FILE), label="readme")
    try:
        marker_text = readme.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError("agent reference tree profile marker is unreadable") from exc
    if _PROFILE_MARKER not in marker_text.splitlines():
        raise ValueError("agent reference tree profile marker does not match")
    return {
        "aggregate_sha256": aggregate,
        "files": verified,
        "manifest_bytes": len(manifest_bytes),
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
    }


def _snapshot_paths(snapshot: Mapping[str, object]) -> set[str]:
    return {
        str(row["path"])
        for row in snapshot["files"]
        if isinstance(row, Mapping) and isinstance(row.get("path"), str)
    } | {REFERENCE_MANIFEST_FILE}


def _model_visible_snapshot_paths(snapshot: Mapping[str, object]) -> set[str]:
    """Project the signed runtime tree onto the model-readable reference."""

    return _snapshot_paths(snapshot) - {
        REFERENCE_MANIFEST_FILE,
        *_MODEL_HIDDEN_SOURCE_FILES,
    }


def _snapshot_metadata(snapshot: Mapping[str, object]) -> dict[str, dict[str, object]]:
    metadata = {
        str(row["path"]): {
            "path": str(row["path"]),
            "bytes": int(row["bytes"]),
            "sha256": str(row["sha256"]),
        }
        for row in snapshot["files"]
        if isinstance(row, Mapping)
    }
    root_manifest = {
        "path": REFERENCE_MANIFEST_FILE,
        "bytes": int(snapshot["manifest_bytes"]),
        "sha256": str(snapshot["manifest_sha256"]),
    }
    metadata[REFERENCE_MANIFEST_FILE] = root_manifest
    return metadata


def _snapshot_paths_below(paths: Iterable[str], prefix: Path) -> list[str]:
    if not prefix.parts:
        return sorted(paths)
    text = prefix.as_posix()
    directory_prefix = text + "/"
    return sorted(
        path for path in paths if path == text or path.startswith(directory_prefix)
    )


def _read_reference_text(
    root: Path,
    relative: Path,
    *,
    fingerprint: Mapping[str, object],
) -> str:
    target = _reference_target(root, relative, label="path")
    expected_size = fingerprint.get("bytes")
    expected_sha256 = fingerprint.get("sha256")
    if (
        not isinstance(expected_size, int)
        or isinstance(expected_size, bool)
        or expected_size < 0
        or not isinstance(expected_sha256, str)
        or _SHA256_RE.fullmatch(expected_sha256) is None
    ):
        raise ValueError("reference file fingerprint is invalid")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(target, flags)
    except FileNotFoundError as exc:
        raise FileNotFoundError(
            f"reference file does not exist: {relative.as_posix()}"
        ) from exc
    except OSError as exc:
        raise RuntimeError(
            f"reference file could not be opened: {relative.as_posix()}"
        ) from exc
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise PathSafetyError("reference path is not a plain file")
        payload = bytearray()
        remaining = expected_size + 1
        while remaining > 0:
            chunk = os.read(descriptor, min(65_536, remaining))
            if not chunk:
                break
            payload.extend(chunk)
            remaining -= len(chunk)
        after = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    if (
        (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
        != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
        or len(payload) != expected_size
        or after.st_size != expected_size
        or hashlib.sha256(payload).hexdigest() != expected_sha256
    ):
        raise ValueError("reference file changed after snapshot validation")
    try:
        return bytes(payload).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("reference file is not UTF-8 text") from exc


def _reference_symbol_projection(
    content: str,
    *,
    path: str,
    symbol: str,
) -> tuple[str, dict[str, object]]:
    requested = str(symbol)
    if (
        len(requested) > 128
        or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", requested) is None
    ):
        raise ValueError("reference symbol must be an ASCII Python identifier")
    if not path.endswith(".py"):
        raise ValueError("reference symbol projection requires a Python file")
    try:
        module = ast.parse(content)
    except SyntaxError as exc:
        raise ValueError("reference Python file could not be parsed") from exc

    matches = [
        node
        for node in module.body
        for bound_name in _top_level_bound_names(node)
        if bound_name == requested
    ]
    if not matches:
        raise FileNotFoundError(
            f"reference symbol does not exist in the file: {path}:{requested}"
        )
    if len(matches) != 1:
        raise ValueError(f"reference symbol is ambiguous: {path}:{requested}")

    node = matches[0]
    start_line = int(node.lineno)
    start_column = int(node.col_offset)
    decorators = getattr(node, "decorator_list", ())
    if decorators:
        start_line = min(int(decorator.lineno) for decorator in decorators)
        start_column = 0
    end_line = int(node.end_lineno or node.lineno)
    end_column = int(node.end_col_offset or node.col_offset)
    source = content.encode("utf-8")
    line_starts = [0]
    for line in content.splitlines(keepends=True):
        line_starts.append(line_starts[-1] + len(line.encode("utf-8")))
    start = line_starts[start_line - 1] + start_column
    end = line_starts[end_line - 1] + end_column
    try:
        projected = source[start:end].decode("utf-8")
    except (
        UnicodeDecodeError
    ) as exc:  # pragma: no cover - AST positions are UTF-8 bytes
        raise ValueError("reference symbol source boundaries are invalid") from exc
    return projected, {
        "symbol": requested,
        "source_start_line": start_line,
        "source_end_line": end_line,
    }


def _top_level_bound_names(node: ast.stmt) -> tuple[str, ...]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return (node.name,)
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return tuple(
            alias.asname or alias.name.split(".", 1)[0]
            for alias in node.names
            if alias.name != "*"
        )
    if isinstance(node, ast.Assign):
        return tuple(
            target.id for target in node.targets if isinstance(target, ast.Name)
        )
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return (node.target.id,)
    return ()


def _reference_search_symbol_ranges(
    content: str,
    *,
    path: str,
) -> tuple[tuple[int, int, str], ...]:
    """Return directly readable, uniquely named top-level Python ranges."""

    if not path.endswith(".py"):
        return ()
    try:
        module = ast.parse(content)
    except (SyntaxError, ValueError):
        return ()

    names_by_node: list[tuple[ast.stmt, tuple[str, ...]]] = []
    name_counts: dict[str, int] = {}
    for node in module.body:
        names = _top_level_bound_names(node)
        names_by_node.append((node, names))
        for name in names:
            name_counts[name] = name_counts.get(name, 0) + 1

    lines = content.splitlines(keepends=True)
    line_starts = [0]
    for line in lines:
        line_starts.append(line_starts[-1] + len(line))

    def character_offset(line_number: int, byte_column: int) -> int:
        if line_number < 1 or line_number > len(lines) or byte_column < 0:
            raise ValueError("reference AST source boundary is invalid")
        line = lines[line_number - 1]
        encoded = line.encode("utf-8")
        if byte_column > len(encoded):
            raise ValueError("reference AST source boundary is invalid")
        return line_starts[line_number - 1] + len(encoded[:byte_column].decode("utf-8"))

    ranges: list[tuple[int, int, str]] = []
    for node, names in names_by_node:
        readable_names = [name for name in names if name_counts.get(name) == 1]
        if not readable_names:
            continue
        start_line = int(node.lineno)
        start_column = int(node.col_offset)
        decorators = getattr(node, "decorator_list", ())
        if decorators:
            start_line = min(int(decorator.lineno) for decorator in decorators)
            start_column = 0
        end_line = int(node.end_lineno or node.lineno)
        end_column = int(node.end_col_offset or node.col_offset)
        try:
            start = character_offset(start_line, start_column)
            end = character_offset(end_line, end_column)
        except (UnicodeDecodeError, ValueError):
            continue
        if start < end:
            ranges.append((start, end, readable_names[0]))
    return tuple(sorted(ranges))


def _reference_search_symbol_at(
    ranges: tuple[tuple[int, int, str], ...],
    *,
    symbol_starts: list[int],
    start: int,
    end: int,
) -> str | None:
    if not ranges:
        return None
    index = bisect_right(symbol_starts, start) - 1
    if index < 0:
        return None
    range_start, range_end, symbol = ranges[index]
    return symbol if range_start <= start and end <= range_end else None


def _validated_reference_root(reference_root: str | Path) -> Path:
    raw = Path(reference_root).expanduser()
    probe = raw.absolute()
    while True:
        if probe.is_symlink():
            raise PathSafetyError("reference root must not contain a symlink")
        parent = probe.parent
        if parent == probe:
            break
        probe = parent
    try:
        root = raw.resolve(strict=True)
    except FileNotFoundError as exc:
        raise FileNotFoundError("reference root does not exist") from exc
    except OSError as exc:
        raise RuntimeError("reference root is unavailable") from exc
    if not root.is_dir():
        raise NotADirectoryError("reference root is not a directory")
    return root


def _reference_relative_path(
    value: object,
    *,
    allow_empty: bool,
    label: str,
) -> Path:
    text = str(value or "").strip()
    if not text:
        if allow_empty:
            return Path()
        raise ValueError(f"reference {label} is required")
    relative = Path(text)
    if relative.is_absolute():
        raise ValueError(f"reference {label} must be relative")
    if ".." in relative.parts:
        raise ValueError(f"reference {label} must not contain '..'")
    if any(part in {"", "."} for part in relative.parts):
        raise ValueError(f"reference {label} must be normalized")
    return relative


def _reference_target(root: Path, relative: Path, *, label: str) -> Path:
    walked = root
    for part in relative.parts:
        walked = walked / part
        if walked.is_symlink():
            raise PathSafetyError(f"reference {label} contains a symlink")
    try:
        target = resolve_under(root, relative, label=f"reference {label}")
    except PathSafetyError as exc:
        raise PathSafetyError(f"reference {label} escapes the verified tree") from exc
    if target.is_symlink():
        raise PathSafetyError(f"reference {label} contains a symlink")
    return target


def _bounded_int(
    value: Any,
    *,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    parsed = default if value is None else int(value)
    if isinstance(value, bool) or parsed < minimum or parsed > maximum:
        raise ValueError(f"value must be an integer in [{minimum}, {maximum}]")
    return parsed


def _reference_workflow(
    root: Path,
    snapshot: Mapping[str, object],
) -> dict[str, object]:
    paths = _model_visible_snapshot_paths(snapshot)
    entrypoints = [
        dict(item)
        for item in _REFERENCE_ENTRYPOINTS
        if str(item["path"]) in paths and (root / str(item["path"])).is_file()
    ]
    return {
        "profile": REFERENCE_PROFILE,
        "strategy": "progressive",
        "instruction": (
            "The current prompt and tool schemas are already injected, and the generation guide is available by topic; do not reread their "
            "source here. docs/script-runtime.md is the concise current runtime contract. Broad requirements and design plans are last-resort "
            "references, not entrypoints. The only fixed package interfaces are "
            "router.py:route and lifecycle.py:prepare/trial. For a concrete unresolved implementation gap, search one exact symbol or distinctive "
            "literal, then read only the returned top-level Python symbol; use a bounded range only when no symbol exists. The complete clean-room "
            "production source snapshot is read-only; write the isolated package only through draft-relative MCP tools."
        ),
        "entrypoints": entrypoints,
        "source_snapshot_available": True,
        "literal_search_available": True,
    }


def _reference_readme(source_files: Iterable[_SourceFile]) -> str:
    paths = {item.path for item in source_files}
    rows = [
        "# Clean-room production source snapshot\n",
        f"{_PROFILE_MARKER}\n",
        (
            "This run-scoped tree contains the fresh Site-AI production implementation, "
            "authoring"
        ),
        (
            "contract, and repository import layout. It is a read-only reference, not "
            "the package draft."
        ),
        (
            "Relative paths and content hashes are recorded in "
            f"`{REFERENCE_MANIFEST_FILE}`."
        ),
        (
            "That snapshot integrity index is not a package manifest and must not be "
            "copied into a draft."
        ),
        (
            "Evaluation harnesses, tests, prior artifacts, generated site packages, "
            "local configuration,"
        ),
        (
            "credentials, sessions, and project instruction files are outside this "
            "snapshot.\n"
        ),
        "## Progressive entrypoints\n",
        (
            "The current prompt and tool schemas are already injected, and the generation guide is available by topic; do not reread their source. "
            "Start contract questions at `docs/script-runtime.md`; broad requirements and design plans are not entrypoints. "
            "When a concrete implementation gap remains, search one exact symbol or "
            "distinctive literal and read only the returned top-level Python symbol; use a bounded range only when no symbol exists."
        ),
    ]
    for item in _REFERENCE_ENTRYPOINTS:
        if str(item["path"]) not in paths:
            continue
        symbols = ", ".join(f"`{symbol}`" for symbol in item["symbols"])
        suffix = f"; suggested symbols: {symbols}" if symbols else ""
        rows.append(f"- `{item['path']}` ({item['role']}): {item['purpose']}{suffix}")
    return "\n".join(rows) + "\n"


__all__ = [
    "REFERENCE_MANIFEST_FILE",
    "REFERENCE_MANIFEST_VERSION",
    "REFERENCE_PROFILE",
    "build_agent_reference_tree",
    "list_reference_files",
    "read_reference_file",
    "search_reference_files",
    "validate_agent_reference_tree",
]
