from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


# A direct ``python3 scripts/...`` launch must use this checkout even when an
# editable install or PYTHONPATH points at another webarchiver tree.
REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = REPO_ROOT / "src"
_IMPORT_ROOTS = (str(SOURCE_ROOT), str(REPO_ROOT))
for _import_root in _IMPORT_ROOTS:
    while _import_root in sys.path:
        sys.path.remove(_import_root)
sys.path[:0] = list(_IMPORT_ROOTS)


PROFILE = "webarchiver-site-ai-fresh-contract-benchmark-v1"
REPORT_VERSION = 1
DEFAULT_PACKAGE_DIR = REPO_ROOT / "scripts/site_packages/0"
DEFAULT_OUTPUT = Path(".artifacts/site-ai-fresh-contract-benchmark.json")
DEFAULT_MAX_CANDIDATE_FILES = 128
DEFAULT_MAX_CANDIDATE_BYTES = 4 * 1024 * 1024


def canonical_json(value: object, *, pretty: bool = False) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        indent=2 if pretty else None,
        separators=None if pretty else (",", ":"),
    )


def canonical_sha256(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def source_import_probe(repo_root: str | Path = REPO_ROOT) -> dict[str, object]:
    """Prove imports resolve to this checkout and content-address its source."""

    import webarchiver

    repo = Path(repo_root).expanduser().resolve(strict=True)
    source = (repo / "src").resolve(strict=True)
    imported = Path(str(webarchiver.__file__ or "")).resolve(strict=True)
    try:
        relative = imported.relative_to(source)
    except ValueError as exc:
        raise RuntimeError(
            f"webarchiver imported outside the current repository source: {imported}"
        ) from exc
    if sys.path.index(str(source)) >= sys.path.index(str(repo)):
        raise RuntimeError("the current repository src root is not first")
    return {
        "status": "ok",
        "source_root": "src",
        "module": (Path("src") / relative).as_posix(),
        "source_identity": source_tree_identity(source),
    }


def source_tree_identity(source_root: str | Path) -> dict[str, object]:
    """Hash relative path, mode, and bytes; exclude runtime bytecode only."""

    source = Path(source_root).resolve(strict=True)
    digest = hashlib.sha256()
    file_count = 0
    total_bytes = 0
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        if "__pycache__" in relative.parts:
            continue
        if path.is_symlink():
            raise RuntimeError(
                f"source identity refuses symlinks: {relative.as_posix()}"
            )
        if path.is_dir():
            continue
        metadata = path.stat()
        if not stat.S_ISREG(metadata.st_mode):
            raise RuntimeError(
                f"source identity refuses special files: {relative.as_posix()}"
            )
        payload = path.read_bytes()
        relative_bytes = relative.as_posix().encode("utf-8")
        digest.update(len(relative_bytes).to_bytes(4, "big"))
        digest.update(relative_bytes)
        digest.update(stat.S_IMODE(metadata.st_mode).to_bytes(4, "big"))
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)
        file_count += 1
        total_bytes += len(payload)
    return {
        "algorithm": "sha256-path-mode-bytes-v1",
        "sha256": digest.hexdigest(),
        "file_count": file_count,
        "bytes": total_bytes,
    }


def prompt_contract_fingerprint() -> dict[str, object]:
    """Fingerprint the complete current authoring prompt and terminal wire."""

    from webarchiver.site_ai.agent_lease import control_envelope_schema
    from webarchiver.site_ai.agent_prompts import (
        AUTONOMOUS_BUILD_PROMPT,
        PROMPT_PROFILE,
    )
    from webarchiver.site_ai.generation_guide import (
        GENERATION_GUIDE_VERSION,
        read_generation_guide,
    )

    topic_index = read_generation_guide("__benchmark_topic_index__")
    topics = topic_index.get("topics")
    if not isinstance(topics, list) or not all(
        isinstance(topic, str) for topic in topics
    ):
        raise RuntimeError("generation guide does not expose a stable topic index")
    guide: dict[str, str] = {}
    for topic in sorted(topics):
        result = read_generation_guide(topic)
        content = result.get("content")
        if result.get("status") != "ok" or not isinstance(content, str):
            raise RuntimeError(f"generation guide topic is unavailable: {topic}")
        guide[topic] = content

    schema = control_envelope_schema()
    properties = schema.get("properties")
    action = properties.get("action") if isinstance(properties, Mapping) else None
    payload = (
        properties.get("payload_json")
        if isinstance(properties, Mapping)
        else None
    )
    if not isinstance(action, Mapping) or action.get("enum") != ["finish", "refuse"]:
        raise RuntimeError("authoring control schema action wire changed")
    if not isinstance(payload, Mapping) or payload.get("enum") != ["{}"]:
        raise RuntimeError("authoring control schema payload wire changed")

    prompt_bytes = AUTONOMOUS_BUILD_PROMPT.encode("utf-8")
    return {
        "status": "ok",
        "prompt_profile": PROMPT_PROFILE,
        "prompt_bytes": len(prompt_bytes),
        "prompt_sha256": hashlib.sha256(prompt_bytes).hexdigest(),
        "control_schema_sha256": canonical_sha256(schema),
        "control_actions": ["finish", "refuse"],
        "payload_json": "{}",
        "generation_guide_version": GENERATION_GUIDE_VERSION,
        "generation_guide_topics": sorted(guide),
        "generation_guide_sha256": canonical_sha256(guide),
    }


def candidate_tree_budget(
    package_dir: str | Path,
    *,
    max_files: int = DEFAULT_MAX_CANDIDATE_FILES,
    max_bytes: int = DEFAULT_MAX_CANDIDATE_BYTES,
) -> dict[str, int]:
    """Bound work before ``PackageTree.capture`` reads candidate bytes."""

    lexical = Path(package_dir).expanduser()
    if lexical.is_symlink():
        raise RuntimeError("package root must not be a symlink")
    root = lexical.resolve(strict=True)
    if not root.is_dir():
        raise NotADirectoryError("package root is not a directory")
    file_count = 0
    total_bytes = 0
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if path.is_symlink():
            raise RuntimeError(f"package contains a symlink: {relative.as_posix()}")
        if path.is_dir():
            continue
        metadata = path.stat()
        if not stat.S_ISREG(metadata.st_mode):
            raise RuntimeError(
                f"package contains a special file: {relative.as_posix()}"
            )
        file_count += 1
        total_bytes += metadata.st_size
        if file_count > max_files:
            raise RuntimeError("package exceeds the benchmark file budget")
        if total_bytes > max_bytes:
            raise RuntimeError("package exceeds the benchmark byte budget")
    return {"file_count": file_count, "bytes": total_bytes}


def _resolved_static_contract(package_dir: str | Path) -> Any:
    from webarchiver.site_ai.lifecycle_contract import validate_package_contract
    from webarchiver.site_ai.limits import global_lifecycle_limits

    candidate_tree_budget(package_dir)
    return validate_package_contract(
        package_dir,
        global_limits=global_lifecycle_limits(),
    )


def static_contract_probe(package_dir: str | Path) -> dict[str, object]:
    budget = candidate_tree_budget(package_dir)
    resolved = _resolved_static_contract(package_dir)
    return {
        "status": "ok",
        "digest": resolved.digest,
        "tree": budget,
        "python_files": list(resolved.package.python_files),
        "fixed_entries": [
            "router.py:run(ctx, request)",
            "lifecycle.py:prepare(ctx)",
            "lifecycle.py:trial(ctx)",
        ],
        "limit_overrides": resolved.limit_overrides.as_dict(),
        "effective_limits": resolved.effective_limits.as_dict(),
    }


class _RouterContext:
    db: object = None


def router_smoke_probe(
    package_dir: str | Path,
    *,
    package_id: int = 0,
) -> dict[str, object]:
    """Load the real default package and call its fixed router entry in-process."""

    from webarchiver.site_ai.lifecycle_contract import load_package_contract

    if isinstance(package_id, bool) or not isinstance(package_id, int) or package_id < 0:
        raise ValueError("package_id must be a non-negative integer")
    root = Path(package_dir).resolve(strict=True)
    resolved = _resolved_static_contract(root)
    with load_package_contract(resolved.package, root) as loaded:
        value = loaded.run(
            _RouterContext(),
            {"kind": "fresh-contract-benchmark"},
        )
    return {
        "status": "ok",
        "package_id": package_id,
        "entrypoint": "router.py:run(ctx, request)",
        "result_kind": "none" if value is None else type(value).__name__,
        "result_sha256": canonical_sha256(value),
        "boundary": "trusted_in_process_contract_loader",
        "authoritative_runtime": False,
        "limitations": ["no isolation supervisor", "no DB transaction", "no timeout"],
    }


def production_wiring_probe() -> dict[str, object]:
    """Fail closed until concrete production lifecycle boundaries are supplied."""

    return {
        "status": "not_ready",
        "reason": "production_validation_runtime_unavailable",
        "missing": [
            "ValidationSupervisor",
            "RouterSupervisor",
            "DB broker transaction factory",
            "lifecycle context factory",
        ],
        "agent_invoked": False,
        "router_invoked": False,
    }


def _run_section(function: Any, *args: object, **kwargs: object) -> dict[str, object]:
    try:
        result = function(*args, **kwargs)
        if not isinstance(result, dict):
            raise TypeError("benchmark section must return a mapping")
        return result
    except (ImportError, ModuleNotFoundError) as exc:
        return {
            "status": "not_ready",
            "reason": "fresh_api_unavailable",
            "error_kind": type(exc).__name__,
            "message": str(exc)[:300],
        }
    except Exception as exc:
        return {
            "status": "failed",
            "error_kind": type(exc).__name__,
            "message": str(exc)[:500],
        }


def run_benchmark(
    *,
    mode: str = "preflight",
    repo_root: str | Path = REPO_ROOT,
    package_dir: str | Path = DEFAULT_PACKAGE_DIR,
    package_id: int = 0,
) -> dict[str, object]:
    if mode not in {"preflight", "run"}:
        raise ValueError("mode must be preflight or run")
    sections = {
        "source_import": _run_section(source_import_probe, repo_root),
        "authoring_contract": _run_section(prompt_contract_fingerprint),
        "package_contract": _run_section(static_contract_probe, package_dir),
        "production_wiring": production_wiring_probe(),
    }
    if mode == "preflight":
        sections["router_smoke"] = _run_section(
            router_smoke_probe,
            package_dir,
            package_id=package_id,
        )

    evaluated = [
        section
        for name, section in sections.items()
        if name != "production_wiring"
    ]
    if any(section.get("status") == "failed" for section in evaluated):
        status = "failed"
    elif any(section.get("status") == "not_ready" for section in evaluated):
        status = "not_ready"
    elif mode == "run":
        status = "not_ready"
    else:
        status = "ready"

    reproduction = {
        "source": sections["source_import"].get("source_identity"),
        "prompt": {
            key: sections["authoring_contract"].get(key)
            for key in (
                "prompt_profile",
                "prompt_sha256",
                "control_schema_sha256",
                "generation_guide_version",
                "generation_guide_sha256",
            )
        },
        "package": {
            "digest": sections["package_contract"].get("digest"),
            "effective_limits": sections["package_contract"].get(
                "effective_limits"
            ),
        },
    }
    return {
        "profile": PROFILE,
        "report_version": REPORT_VERSION,
        "status": status,
        "mode": mode,
        "model_invoked": False,
        "authoritative_runtime_exercised": False,
        "reproduction_id": canonical_sha256(reproduction),
        "reproduction": reproduction,
        "sections": sections,
    }


def write_json_atomic(path: str | Path, payload: Mapping[str, object]) -> None:
    destination = Path(path).expanduser().resolve(strict=False)
    destination.parent.mkdir(parents=True, exist_ok=True)
    encoded = (canonical_json(payload, pretty=True) + "\n").encode("utf-8")
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
        directory_fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Benchmark the fresh Site-AI package contract without network or a model."
        )
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preflight", action="store_true", help="offline checks (default)")
    mode.add_argument(
        "--run",
        action="store_true",
        help="require production lifecycle wiring; currently fails closed as not ready",
    )
    parser.add_argument("--package-dir", type=Path, default=DEFAULT_PACKAGE_DIR)
    parser.add_argument("--package-id", type=int, default=0)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--compact", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = run_benchmark(
        mode="run" if args.run else "preflight",
        package_dir=args.package_dir,
        package_id=args.package_id,
    )
    write_json_atomic(args.output, report)
    print(canonical_json(report, pretty=not args.compact))
    return 0 if report["status"] == "ready" else 2 if report["status"] == "not_ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
