#!/usr/bin/env python3
"""Prepare frozen Pixiv inputs, then drive one round over Operator HTTP.

Reset and seed capture are separate CLI operations. Start the experimental
server with the prepared configuration before running this HTTP driver.
"""

from __future__ import annotations

import argparse
import base64
import dataclasses
import filecmp
import json
import math
import os
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time
import tomllib
import sys
import traceback
from collections import Counter
from contextlib import ExitStack
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, urlencode


REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from aichiver.cli.http_client import OperatorHttpClient, OperatorHttpError
from aichiver.db.enums import LlmState
from aichiver.integer_limits import SIGNED_INT32_MIN, SIGNED_INT32_MAX
from local_experiments.site_ai.codex_home import prepare_codex_home
from local_experiments.site_ai.claude_home import prepare_claude_home
from local_experiments.site_ai.wait_for_result import TurnResults


PROFILE_PATH = Path(__file__).resolve().with_name("topic-profile.json")
ROUNDS_ROOT = Path(__file__).resolve().with_name("rounds")
DEFAULT_EXTERNAL_ROOT = REPO_ROOT.parent / ".aichiver-site-ai-experiments" / "pixiv"
DEFAULT_TURN_TIMEOUT_SECONDS = 18000.0
DEFAULT_POLL_SECONDS = 3000.0
SEED_URLS = (
    "https://www.pixiv.net/tags/マリア様がみてる/novels",
    "https://www.pixiv.net/tags/マリア様がみてる/manga",
    "https://www.pixiv.net/tags/マリア様がみてる/illustrations",
)
SUBJECT_TERM = "マリア様がみてる"
APEX_HOSTNAME = "pixiv.net"

# Formal-input comparison deliberately uses exact host-side file copies rather
# than a content digest.  The copies stay under the experiment report root,
# which is not mounted into the model workspace, and are never included in the
# prompt or benchmark summary.
FORMAL_INPUT_BASELINE_DIRNAME = "formal-input-baseline"
_JOB_STATES = frozenset(state.value for state in LlmState)
_ROUND_STOP_STATES = frozenset({"awaiting_review", "succeeded", "failed", "cancelled", "rejected"})


def positive_seconds(value: str | float) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("seconds must be positive and finite")
    return seconds


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--round-id", required=True)
    parser.add_argument("--prepare", action="store_true", help="freeze initial inputs after seed capture, with the server stopped")
    parser.add_argument("--adapter", choices=("codex", "claude"), default="claude")
    parser.add_argument("--model", default="claude-haiku-5-5")
    parser.add_argument("--effort", choices=("xhigh", "max"), default="max")
    parser.add_argument("--proxy-url", default="http://127.0.0.1:20171")
    parser.add_argument("--proxy-route", default="capture-proxy")
    parser.add_argument("--external-root", type=Path, default=DEFAULT_EXTERNAL_ROOT)
    parser.add_argument(
        "--turn-timeout-seconds", type=positive_seconds,
        default=DEFAULT_TURN_TIMEOUT_SECONDS,
        help="per-CLI-turn timeout, frozen by --prepare (default: 18000)",
    )
    parser.add_argument(
        "--poll-seconds", type=positive_seconds, default=DEFAULT_POLL_SECONDS,
        help="interval between job status observations; no cumulative generation timeout (default: 3000)",
    )
    parser.add_argument("--skip-provider-probe", action="store_true")
    return parser.parse_args()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _jsonable(value: Any) -> Any:
    if dataclasses.is_dataclass(value):
        return _jsonable(dataclasses.asdict(value))
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(item) for item in value]
    return value


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(_jsonable(value), ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )


_REPORT_HASH_KEY_MARKERS = ("sha", "hash", "digest", "fingerprint")


def _without_report_hash_fields(value: Any) -> Any:
    """Drop legacy decorative hash fields before writing a round report.

    Git commit OIDs and existing database identity values are intentionally
    preserved.  This narrow scrub only protects the report boundary from old
    proposal/config/checkpoint payloads that used to carry convenience
    digests; it does not alter source data or production workflow state.
    """

    if isinstance(value, dict):
        return {
            str(key): _without_report_hash_fields(item)
            for key, item in value.items()
            if not any(
                marker in str(key).casefold()
                for marker in _REPORT_HASH_KEY_MARKERS
            )
        }
    if isinstance(value, list):
        return [_without_report_hash_fields(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_without_report_hash_fields(item) for item in value)
    return value


def _append_progress(path: Path, event: str, **fields: Any) -> None:
    payload = {"at": _now(), "event": event, **_jsonable(fields)}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _configure_environment(
    args: argparse.Namespace,
    external_round: Path,
    *,
    model_proxy_url: str | None = None,
) -> dict[str, str]:
    required = (
        "AICHIVER_APPLICATION_DEPLOYMENT_REVISION",
        "AICHIVER_DATABASE_URL",
        "AICHIVER_DATABASE_OWNER_ROLE",
    )
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise RuntimeError(
            "source .env.local before running the experiment; missing "
            + ", ".join(missing)
        )
    route = {
        "routes": [] if model_proxy_url is None else [{"name": args.proxy_route, "url": model_proxy_url}],
    }
    encoded_route = json.dumps(
        route,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    if args.proxy_url in encoded_route:
        raise RuntimeError("raw upstream proxy endpoint entered the model route pool")
    updates = {
        "AICHIVER_TOPIC_PROFILE_PATH": str(PROFILE_PATH),
        "AICHIVER_BACKGROUND_CRAWL_ENABLED": "false",
        "AICHIVER_SITE_AI_AUTHORING_RUN_ROOT": str(external_round / "agent-runs"),
        "AICHIVER_SITE_AI_AUTHORING_PROXY_POOL_JSON": encoded_route,
        "AICHIVER_SITE_AI_LLM_ADAPTER": args.adapter,
        "AICHIVER_SITE_AI_LLM_MODEL": args.model,
        "AICHIVER_SITE_AI_LLM_EFFORT": args.effort,
        "AICHIVER_SITE_AI_TURN_TIMEOUT_SECONDS": f"{positive_seconds(args.turn_timeout_seconds):g}",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(REPO_ROOT / "src"),
    }
    os.environ.update(updates)
    return {
        name: value for name, value in os.environ.items()
        if name.startswith("AICHIVER_") or name in {"PYTHONDONTWRITEBYTECODE", "PYTHONPATH"}
    }


def _topic_profile_contract() -> dict[str, Any]:
    """Verify the host-only experiment profile agrees with code-owned inputs."""

    try:
        value = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("experiment topic profile is unavailable") from exc
    if not isinstance(value, dict) or value.get("canonical_name") != SUBJECT_TERM:
        raise RuntimeError("experiment subject term diverged from code")
    raw_seeds = value.get("seed_urls")
    if not isinstance(raw_seeds, list) or any(
        not isinstance(item, dict) for item in raw_seeds
    ):
        raise RuntimeError("experiment initial observations are malformed")
    observed_urls = tuple(str(item.get("url") or "") for item in raw_seeds)
    observed_sources = tuple(str(item.get("source") or "") for item in raw_seeds)
    if observed_urls != SEED_URLS or any(
        source != "initial-observation" for source in observed_sources
    ):
        raise RuntimeError("experiment initial observations diverged from code")
    return {
        "path": str(PROFILE_PATH),
        "subject_source": "run_round.SUBJECT_TERM",
        "initial_observation_count": len(SEED_URLS),
        "initial_url_semantics": "ordinary_observation_not_scope_or_entry_family",
    }


def _codex_config_snapshot() -> dict[str, Any]:
    home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
    path = home.expanduser().resolve() / "config.toml"
    payload = path.read_bytes()
    config = tomllib.loads(payload.decode("utf-8"))
    selected = config.get("model_provider")
    providers = config.get("model_providers")
    provider = (
        providers.get(selected)
        if isinstance(selected, str) and isinstance(providers, dict)
        else None
    )
    provider_keys = sorted(provider) if isinstance(provider, dict) else []
    metadata = path.stat()
    return {
        "bytes": len(payload),
        "mtime_ns": metadata.st_mtime_ns,
        "ctime_ns": metadata.st_ctime_ns,
        "selected_provider": selected if isinstance(selected, str) else None,
        "selected_provider_keys": provider_keys,
        "managed_auth": (
            isinstance(provider, dict)
            and provider.get("requires_openai_auth") is True
        ),
        "explicit_base_url": (
            isinstance(provider, dict)
            and isinstance(provider.get("base_url"), str)
        ),
        "explicit_env_key": (
            isinstance(provider, dict)
            and isinstance(provider.get("env_key"), str)
        ),
    }


def _codex_transport_snapshot() -> dict[str, Any]:
    """Record selected provider transport shape without copying its values."""

    home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
    path = home.expanduser().resolve() / ".env"
    if not path.exists():
        return {"present": False}
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("source Codex transport file is invalid")
    metadata = path.stat()
    # Never include endpoint, certificate, credential, or wrapper values.
    return {
        "present": True,
        "bytes": metadata.st_size,
        "mtime_ns": metadata.st_mtime_ns,
        "ctime_ns": metadata.st_ctime_ns,
    }


_AUTH_IDENTITIES: list[object] = []


def _codex_auth_identity_label(path: Path) -> str | None:
    """Compare stable principals in this driver; persist no identity/credential value.

    OAuth access/refresh tokens and last_refresh normally rotate during long runs.
    The label is process-local and must not be compared between separate drivers.
    Unrecognized auth shapes retain the conservative file-metadata comparison.
    """
    try:
        data = json.loads(path.read_text())
        mode = data.get("auth_mode")
        tokens = data.get("tokens") or {}
        if mode == "chatgpt" and tokens.get("account_id") and tokens.get("id_token"):
            segment = tokens["id_token"].split(".")[1]
            claims = json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
            if not claims.get("sub") or not claims.get("iss"):
                return None
            identity = (mode, tokens["account_id"], claims["sub"], claims["iss"], claims.get("aud"))
        elif data.get("OPENAI_API_KEY"):
            identity = (mode, data["OPENAI_API_KEY"])
        else:
            return None
    except (ValueError, TypeError, IndexError, AttributeError):
        return None
    if identity not in _AUTH_IDENTITIES:
        _AUTH_IDENTITIES.append(identity)
    return f"{os.getpid()}:{_AUTH_IDENTITIES.index(identity)}"


def _codex_auth_snapshot() -> dict[str, Any]:
    """Record metadata and an opaque process-local principal comparison label."""

    home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
    path = home.expanduser().resolve() / "auth.json"
    if not path.exists():
        return {"present": False}
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("source Codex auth file is invalid")
    metadata = path.stat()
    result = {
        "present": True,
        "bytes": metadata.st_size,
        "mtime_ns": metadata.st_mtime_ns,
        "ctime_ns": metadata.st_ctime_ns,
    }
    label = _codex_auth_identity_label(path)
    if label is not None:
        result["identity_label"] = label
    return result


def _codex_source_state_snapshot() -> dict[str, Any]:
    """Return host-only config/transport/auth stability observations."""

    if os.environ.get("AICHIVER_SITE_AI_LLM_ADAPTER") == "claude":
        return {}  # Unrelated local Codex changes cannot affect a Claude round.
    return {
        "config": _codex_config_snapshot(),
        "transport": _codex_transport_snapshot(),
        "auth": _codex_auth_snapshot(),
    }


_CODEX_SOURCE_STATE_COMPONENTS = ("config", "transport", "auth")


def _codex_source_state_changed_components(
    before: object,
    after: object,
) -> tuple[str, ...]:
    """Return changed provider-input components without exposing their values.

    The round report only needs to say which host-owned input category moved;
    comparing the three bounded shape snapshots here keeps credential and
    endpoint values out of diagnostics while making the stability decision
    explicit and testable.
    """

    if not isinstance(before, dict) or not isinstance(after, dict):
        return ()
    missing = object()
    left_auth, right_auth = before.get("auth"), after.get("auth")
    local_labels = (
        isinstance(left_auth, dict) and isinstance(right_auth, dict)
        and left_auth.get("identity_label") and right_auth.get("identity_label")
        and left_auth["identity_label"].split(":")[0] == right_auth["identity_label"].split(":")[0]
    )

    def comparable(component: str, state: dict) -> object:
        value = state.get(component, missing)
        if component == "auth" and isinstance(value, dict):
            if local_labels:
                return {"present": value["present"], "identity_label": value["identity_label"]}
            return {k: v for k, v in value.items() if k != "identity_label"}
        return value

    return tuple(
        component
        for component in _CODEX_SOURCE_STATE_COMPONENTS
        if comparable(component, before) != comparable(component, after)
    )


def _provider_readiness() -> dict[str, Any]:
    if os.environ.get("AICHIVER_SITE_AI_LLM_ADAPTER") == "claude":
        return {"status": "deferred", "reason": "native_cli_auth_and_provider", "valid_model_request_sent": False}
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "codex_provider_probe.py"
    spec = importlib.util.spec_from_file_location(
        "aichiver_local_codex_provider_probe",
        path,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("Codex provider probe could not be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.probe_selected_codex_provider(timeout_seconds=10.0)


def _formal_authoring_input_roots() -> tuple[Path, ...]:
    """Return the exact host paths mounted as current formal inputs.

    Keep this list derived from the production capability constants so that the
    audit cannot silently drift from what the model can read.  The experiment
    topic profile is included explicitly: it is host configuration consumed by
    composition and therefore must be stable even though it is intentionally
    not mounted into the model's source paths.
    """

    from aichiver.authoring.generation.capabilities import (
        _CURRENT_AUTHORING_DOCUMENTS,
        _PACKAGE_ZERO_SOURCE_FILES,
    )

    return (
        REPO_ROOT / "src",
        *(REPO_ROOT / "docs" / name for name in _CURRENT_AUTHORING_DOCUMENTS),
        *(
            REPO_ROOT / "scripts" / "site_packages" / "0" / name
            for name in _PACKAGE_ZERO_SOURCE_FILES
        ),
        REPO_ROOT / "scripts" / "site_ai_authoring_proxy_pool.py",
        REPO_ROOT / "scripts" / "site_ai_authoring_candidate_tool.py",
        REPO_ROOT / "scripts" / "site_ai_authoring_evidence_tool.py",
        REPO_ROOT / "README.md",
        REPO_ROOT / "pyproject.toml",
        REPO_ROOT / "scripts" / "site_packages" / "knowledge",
        PROFILE_PATH,
    )


def _formal_authoring_input_files() -> dict[str, Path]:
    """Enumerate regular, non-bytecode formal input files by repo-relative path."""

    files: dict[str, Path] = {}
    for root in _formal_authoring_input_roots():
        candidates = root.rglob("*") if root.is_dir() else (root,)
        for path in candidates:
            if not path.is_file() or path.is_symlink():
                continue
            relative = path.relative_to(REPO_ROOT).as_posix()
            if "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
                continue
            files[relative] = path
    return files


def _formal_input_metadata(path: Path, *, relative: str) -> tuple[dict[str, Any], bytes]:
    """Read one input while detecting a concurrent replacement or rewrite."""

    before = path.stat()
    payload = path.read_bytes()
    after = path.stat()
    # ``st_atime_ns`` is intentionally omitted: reading a file may update it.
    stable_fields = (
        "st_dev",
        "st_ino",
        "st_size",
        "st_mtime_ns",
        "st_ctime_ns",
        "st_mode",
    )
    if len(payload) != before.st_size or any(
        getattr(before, field) != getattr(after, field)
        for field in stable_fields
    ):
        raise RuntimeError(f"formal input changed while read: {relative}")
    return (
        {
            "path": relative,
            "bytes": len(payload),
            "mtime_ns": before.st_mtime_ns,
            "ctime_ns": before.st_ctime_ns,
            "mode": before.st_mode,
        },
        payload,
    )


def _formal_authoring_input_snapshot(
    *,
    copy_root: Path | None = None,
) -> dict[str, Any]:
    """Snapshot formal-input metadata and optionally make an exact copy.

    The JSON snapshot intentionally contains no digest/content summary.  When
    ``copy_root`` is supplied, exact bytes are retained host-side so the final
    audit can detect same-size/same-mtime rewrites without adding a hash channel
    to the report.
    """

    files = _formal_authoring_input_files()
    destination: Path | None = None
    if copy_root is not None:
        destination = copy_root.expanduser().resolve(strict=False)
        if destination.is_symlink():
            raise RuntimeError("formal input copy root must not be a symlink")
        destination.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not destination.is_dir():
            raise RuntimeError("formal input copy root is not a directory")
        if any(destination.iterdir()):
            raise RuntimeError("formal input copy root must be empty")
        destination.chmod(0o700)

    total_bytes = 0
    inventory: list[dict[str, Any]] = []
    for relative, path in sorted(files.items()):
        metadata, payload = _formal_input_metadata(path, relative=relative)
        total_bytes += len(payload)
        inventory.append(metadata)
        if destination is not None:
            target = destination / relative
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if target.is_symlink() or (target.exists() and not target.is_file()):
                raise RuntimeError("formal input copy target is unsafe")
            target.write_bytes(payload)
            target.chmod(0o400)
    if destination is not None:
        # Keep the baseline host-owned while leaving its parent directories
        # writable for the next explicit round reset.  The model cannot reach
        # this tree because local_experiments is excluded from its read paths.
        for directory in sorted(
            (path for path in destination.rglob("*") if path.is_dir()),
            key=lambda path: len(path.parts),
            reverse=True,
        ):
            directory.chmod(0o700)
        destination.chmod(0o700)

    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    ).stdout.strip()
    return {
        "profile": "aichiver-site-ai-formal-input-snapshot-v1",
        "git_head": head or None,
        "file_count": len(inventory),
        "total_bytes": total_bytes,
        "files": inventory,
    }


def _formal_authoring_input_content_changes(copy_root: Path) -> list[str]:
    """Compare current exact bytes with the host-only baseline copy."""

    baseline = copy_root.expanduser().resolve(strict=False)
    if baseline.is_symlink() or not baseline.is_dir():
        return ["<formal-input-baseline>"]
    baseline_files: dict[str, Path] = {}
    for path in baseline.rglob("*"):
        if path.is_symlink():
            return ["<formal-input-baseline>"]
        if path.is_dir():
            continue
        if not path.is_file():
            return ["<formal-input-baseline>"]
        baseline_files[path.relative_to(baseline).as_posix()] = path
    current_files = _formal_authoring_input_files()
    changed: list[str] = []
    for relative in sorted(set(baseline_files) | set(current_files)):
        baseline_path = baseline_files.get(relative)
        current_path = current_files.get(relative)
        if baseline_path is None or current_path is None:
            changed.append(relative)
            continue
        try:
            if not filecmp.cmp(baseline_path, current_path, shallow=False):
                changed.append(relative)
        except OSError:
            changed.append(relative)
    return changed


def _formal_authoring_input_summary(snapshot: dict[str, Any]) -> dict[str, Any]:
    return {
        "profile": snapshot.get("profile"),
        "git_head": snapshot.get("git_head"),
        "file_count": snapshot.get("file_count"),
        "total_bytes": snapshot.get("total_bytes"),
    }


def _formal_authoring_input_changes(
    before: dict[str, Any],
    after: dict[str, Any],
) -> list[str]:
    changed: list[str] = []
    if before.get("git_head") != after.get("git_head"):
        changed.append("<git-head>")
    before_files = {
        str(item.get("path")): item
        for item in before.get("files", [])
        if isinstance(item, dict) and isinstance(item.get("path"), str)
    }
    after_files = {
        str(item.get("path")): item
        for item in after.get("files", [])
        if isinstance(item, dict) and isinstance(item.get("path"), str)
    }
    changed.extend(
        path
        for path in sorted(set(before_files) | set(after_files))
        if before_files.get(path) != after_files.get(path)
    )
    return changed


def _schema_snapshot() -> dict[str, Any]:
    from sqlalchemy import text

    from aichiver.db.session import SessionLocal

    with SessionLocal() as db:
        rows = db.execute(
            text(
                "SELECT table_name, column_name, data_type, is_nullable "
                "FROM information_schema.columns "
                "WHERE table_schema = current_schema() "
                "ORDER BY table_name, ordinal_position"
            )
        ).all()
    tables: dict[str, list[dict[str, str]]] = {}
    for table_name, column_name, data_type, is_nullable in rows:
        tables.setdefault(str(table_name), []).append(
            {
                "name": str(column_name),
                "type": str(data_type),
                "nullable": str(is_nullable),
            }
        )
    return {"captured_at": _now(), "tables": tables}


def _initial_data_snapshot(packfile_source: Path, packfile_copy: Path) -> dict[str, Any]:
    """Capture complete initial rows and packfiles while the server is stopped."""

    from sqlalchemy import text

    from aichiver.db.session import SessionLocal
    from local_experiments.site_ai.round_inputs import _copy_input_tree, _make_read_only

    with SessionLocal() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        tables = db.execute(text(
            "SELECT schemaname, tablename FROM pg_tables "
            "WHERE schemaname <> 'information_schema' AND schemaname NOT LIKE 'pg_%' "
            "ORDER BY schemaname, tablename"
        )).all()
        rows: dict[str, list[dict[str, Any]]] = {}
        for schema, table in tables:
            quoted = '.'.join('"' + part.replace('"', '""') + '"' for part in (schema, table))
            values = list(db.execute(text(f"SELECT row_to_json(t) FROM {quoted} AS t")).scalars())
            rows[f"{schema}.{table}"] = sorted(values, key=lambda value: json.dumps(value, sort_keys=True))
        if packfile_source.is_dir():
            _copy_input_tree(packfile_source, packfile_copy)
        else:
            packfile_copy.mkdir(parents=True)
        _make_read_only(packfile_copy)
    return {"captured_at": _now(), "tables": rows, "seed_urls": list(SEED_URLS)}


def _copy_agent_audit(run_root: Path, destination: Path) -> list[str]:
    copied: list[str] = []
    if not run_root.is_dir():
        return copied
    for run in sorted(path for path in run_root.iterdir() if path.is_dir()):
        target = destination / run.name
        for source in sorted(run.iterdir()):
            if source.is_symlink() or not source.is_file():
                continue
            if source.name not in {"events.jsonl", "result.json"} and not source.match("prompt-*.md"):
                continue
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target / source.name)
        if target.is_dir():
            copied.append(run.name)
    return copied


def _tree_inventory(root: Path) -> list[dict[str, Any]]:
    inventory: list[dict[str, Any]] = []
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        # Keep the round report to directly observable structure.  A freshly
        # computed content digest is not needed for review (the Git commit OID
        # is the existing identity for the exported candidate) and would turn
        # the report into an additional hash channel.
        metadata = path.stat()
        inventory.append(
            {
                "path": path.relative_to(root).as_posix(),
                "bytes": metadata.st_size,
            }
        )
    return inventory


def _files_contain_marker(paths: list[Path], marker: bytes) -> bool:
    if not marker:
        return False
    overlap = max(0, len(marker) - 1)
    for path in paths:
        tail = b""
        with path.open("rb") as handle:
            while chunk := handle.read(64 * 1024):
                candidate = tail + chunk
                if marker in candidate:
                    return True
                tail = candidate[-overlap:] if overlap else b""
    return False


def _prompt_exposure_audit(audit_root: Path, args: argparse.Namespace) -> dict[str, Any]:
    # Discovery is a first-class model turn now; audit every persisted prompt
    # filename instead of assuming the authoring suffix.  Older runs may have
    # no discovery prompt because that turn was not yet persisted.
    prompts = sorted(
        path
        for path in audit_root.rglob("prompt-*.md")
        if path.is_file() and not path.is_symlink()
    )
    text = "\n".join(path.read_text(encoding="utf-8") for path in prompts)
    discovery_prompts = [
        str(path.relative_to(audit_root))
        for path in prompts
        if path.name.endswith("-discovery.md")
    ]
    event_files = sorted(
        path
        for path in audit_root.rglob("events.jsonl")
        if path.is_file() and not path.is_symlink()
    )
    raw_proxy_in_prompt = args.proxy_url in text
    raw_proxy_in_events = _files_contain_marker(
        event_files,
        args.proxy_url.encode("utf-8"),
    )
    return {
        "prompt_files": [str(path.relative_to(audit_root)) for path in prompts],
        "discovery_prompt_files": discovery_prompts,
        "seed_url_exposed_directly": any(url in text for url in SEED_URLS),
        "raw_proxy_endpoint_exposed_directly": raw_proxy_in_prompt,
        "raw_proxy_endpoint_exposed_in_provider_events": raw_proxy_in_events,
        "raw_proxy_endpoint_hidden_from_model_inputs": not raw_proxy_in_prompt
        and not raw_proxy_in_events,
        "subject_term_present": SUBJECT_TERM in text,
        "apex_present": APEX_HOSTNAME in text,
        "local_experiment_path_exposed": "local_experiments/" in text,
    }


def _provider_event_summary(audit_root: Path) -> dict[str, Any]:
    """Summarize Codex JSONL without copying model text or command arguments."""

    files = sorted(audit_root.rglob("events.jsonl"))
    event_types: Counter[str] = Counter()
    item_types: Counter[str] = Counter()
    event_count = 0
    malformed_count = 0
    total_bytes = 0
    first_event_type: str | None = None
    last_event_type: str | None = None
    failed_events = 0
    for path in files:
        with path.open("rb") as handle:
            for raw_line in handle:
                total_bytes += len(raw_line)
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    value = json.loads(line)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    malformed_count += 1
                    continue
                if not isinstance(value, dict):
                    malformed_count += 1
                    continue
                event_count += 1
                raw_type = value.get("type", value.get("event"))
                event_type = raw_type if isinstance(raw_type, str) else "<missing>"
                event_types[event_type] += 1
                first_event_type = first_event_type or event_type
                last_event_type = event_type
                item = value.get("item")
                failed = event_type == "turn_failed" or event_type.endswith((".failed", ".error"))
                if isinstance(item, dict):
                    raw_item_type = item.get("type")
                    if isinstance(raw_item_type, str):
                        item_types[raw_item_type] += 1
                    if item.get("status") in {"failed", "error"}:
                        failed = True
                # A single JSONL record can carry both a failure event type
                # and a failed item status.  Count the record once: this
                # summary is a count of failed records, not a sum of failure
                # signals embedded in one record.
                if failed:
                    failed_events += 1
    return {
        "event_files": [str(path.relative_to(audit_root)) for path in files],
        "event_count": event_count,
        "malformed_event_count": malformed_count,
        "event_bytes": total_bytes,
        "event_type_counts": dict(sorted(event_types.items())),
        "item_type_counts": dict(sorted(item_types.items())),
        "failed_event_count": failed_events,
        "first_event_type": first_event_type,
        "last_event_type": last_event_type,
    }


def _checkpoint_report(output_root: Path, report: dict[str, Any]) -> None:
    report["checkpointed_at"] = _now()
    _write_json(output_root / "round-report.partial.json", report)


def _checkpoint_audit_metrics(
    output_root: Path,
    report: dict[str, Any],
    run_root: Path,
) -> None:
    """Read persistent, provider-neutral turn metrics from the server audit."""

    job_id = report.get("final_job", {}).get("job_id")
    for phase, key in (("authoring", "generation_metrics"), ("discovery", "discovery_metrics")):
        turns: list[dict[str, Any]] = []
        paths = sorted(run_root.glob(f"job-{job_id}-{phase}-*/result.json")) if job_id is not None else []
        for path in paths:
            try:
                value = _load_object(path)
            except json.JSONDecodeError:
                if report.get("final_job", {}).get("state") in _ROUND_STOP_STATES:
                    raise
                report.setdefault("in_progress_audits", []).append(path.parent.name)
                continue
            measurements = value.get("turns")
            if not isinstance(measurements, list) or any(not isinstance(turn, dict) for turn in measurements):
                raise ValueError(f"invalid turn metrics in {path}")
            turns.extend(measurements)
        report[key] = {
            "turns": len(turns),
            **{
                key: sum(turn.get(key, 0) for turn in turns)
                for key in (
                    "elapsed_seconds", "input_tokens", "cached_input_tokens",
                    "output_tokens", "reasoning_output_tokens", "tool_call_count",
                )
            },
            "timed_out": any(turn.get("timed_out") is True for turn in turns),
            "total_tokens": sum(turn.get("input_tokens", 0) + turn.get("output_tokens", 0) for turn in turns),
            "failure_categories": sorted({turn["failure_category"] for turn in turns if turn.get("failure_category")}),
            "measurements": turns,
        }
        if "failure" not in report:
            interrupted = next((turn for turn in reversed(turns) if turn.get("timed_out") or turn.get("failure_category")), None)
            if interrupted is not None:
                report["failure"] = {
                    "kind": "LLMError", "adapter": interrupted.get("adapter"),
                    "timed_out": interrupted.get("timed_out", False),
                    "provider_failure_category": interrupted.get("failure_category"),
                }
    _checkpoint_report(output_root, report)


def _exception_summary(exc: BaseException) -> dict[str, Any]:
    from aichiver.authoring.llm import LLMError

    chain: list[str] = []
    adapter: str | None = None
    provider_failure_category: str | None = None
    inconclusive = False
    timed_out = False
    current: BaseException | None = exc
    while current is not None and len(chain) < 12:
        chain.append(type(current).__name__)
        if isinstance(current, LLMError) and current.metrics is not None:
            metrics = current.metrics
            adapter = adapter or metrics.adapter
            provider_failure_category = provider_failure_category or metrics.failure_category
            timed_out = timed_out or metrics.timed_out
            inconclusive = inconclusive or metrics.timed_out or metrics.failure_category in {
                "usage_limit", "rate_limit", "provider_unavailable",
            }
        current = current.__cause__ or current.__context__
    summary: dict[str, Any] = {
        "kind": type(exc).__name__,
        "exception_chain": chain,
    }
    if adapter is not None:
        summary["adapter"] = adapter
    if provider_failure_category is not None:
        summary["provider_failure_category"] = provider_failure_category
    if inconclusive:
        summary["inconclusive"] = True
    if timed_out:
        summary["timed_out"] = True
    return summary


def _mark_inconclusive(report: dict[str, Any], *, reason: str) -> None:
    """Mark a round as non-comparable while retaining its diagnostics.

    A formal-input edit or Codex provider-input rewrite invalidates
    model-quality attribution, but it is not itself a generator/host failure.
    Keep the first reason when a second inconclusive condition (for example, a
    HTTP wait timeout) is observed; the dedicated stability fields still
    preserve the exact evidence for the audit.
    """

    report["status"] = "inconclusive"
    if not isinstance(report.get("inconclusive_reason"), str) or not report.get(
        "inconclusive_reason"
    ):
        report["inconclusive_reason"] = reason


def _codex_timeout_reason(report: dict[str, Any]) -> str | None:
    """Classify structured LLM timeouts, excluding host command timeouts."""

    failure = report.get("failure")
    if not isinstance(failure, dict):
        return None
    if failure.get("adapter") == "codex" and failure.get("timed_out") is True:
        return "codex_turn_timeout"
    return None


def _codex_provider_interruption_reason(report: dict[str, Any]) -> str | None:
    failure = report.get("failure")
    if not isinstance(failure, dict):
        return None
    category = failure.get("provider_failure_category")
    return {
        "usage_limit": "codex_provider_usage_limit",
        "rate_limit": "codex_provider_rate_limit",
        "provider_unavailable": "codex_provider_unavailable",
        "invalid_encrypted_content": "provider_invalid_encrypted_content",
    }.get(category if isinstance(category, str) else "")


def _classify_exception_status(report: dict[str, Any]) -> str:
    """Choose the report status after an exception without masking evidence.

    ``main`` catches exceptions so it can finalize the host-only audit.  The
    previous implementation unconditionally replaced every partial status by
    ``failed``; that turned a formal-input edit into an apparent model/host
    failure.  Explicit inconclusive evidence takes precedence, while ordinary
    exceptions remain ``failed``.
    """

    if report.get("formal_inputs_changed_before_model") is True:
        _mark_inconclusive(
            report,
            reason="formal_input_changed_before_model",
        )
    elif report.get("formal_inputs_changed_during_round") is True:
        _mark_inconclusive(
            report,
            reason="formal_input_changed_during_round",
        )
    elif report.get("codex_source_state_changed_before_model") is True:
        _mark_inconclusive(
            report,
            reason="codex_source_state_changed_before_model",
        )
    elif report.get("codex_source_state_changed_during_round") is True:
        _mark_inconclusive(
            report,
            reason="codex_source_state_changed_during_round",
        )
    elif (
        provider_reason := _codex_provider_interruption_reason(report)
    ) is not None:
        _mark_inconclusive(report, reason=provider_reason)
    elif (timeout_reason := _codex_timeout_reason(report)) is not None:
        # A Codex turn can have made real progress before its wall/stream
        # timeout.  It is therefore unsuitable for quality ranking, but the
        # underlying failure remains useful evidence for the round audit.
        _mark_inconclusive(report, reason=timeout_reason)
    elif report.get("status") != "inconclusive":
        report["status"] = "failed"
    return str(report.get("status") or "failed")


def _load_partial_report(output_root: Path) -> dict[str, Any]:
    path = output_root / "round-report.partial.json"
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _finalize_report_artifacts(
    *,
    args: argparse.Namespace,
    output_root: Path,
    external_round: Path,
    report: dict[str, Any],
) -> None:
    changed_paths: list[str] = []
    try:
        before_snapshot = json.loads(
            (output_root / "formal-inputs-before.json").read_text(
                encoding="utf-8"
            )
        )
        if not isinstance(before_snapshot, dict):
            raise RuntimeError("formal input baseline is malformed")
        after_snapshot = _formal_authoring_input_snapshot()
        _write_json(output_root / "formal-inputs-after.json", after_snapshot)
        changed_paths = _formal_authoring_input_changes(
            before_snapshot,
            after_snapshot,
        )
        changed_paths.extend(
            _formal_authoring_input_content_changes(
                output_root / FORMAL_INPUT_BASELINE_DIRNAME
            )
        )
        changed_paths = sorted(set(changed_paths))
        report["formal_inputs_after"] = _formal_authoring_input_summary(
            after_snapshot
        )
        report["formal_inputs_changed_during_round"] = bool(changed_paths)
        report["formal_inputs_changed_paths"] = changed_paths
        if changed_paths:
            _mark_inconclusive(
                report,
                reason="formal_input_changed_during_round",
            )
    except BaseException as exc:
        report["formal_inputs_after_error"] = type(exc).__name__
        # A concurrent rewrite can be detected while taking the final
        # snapshot itself.  Preserve that evidence as an inconclusive round;
        # an ordinary snapshot/permission error remains a real failure.
        if "formal input changed" in str(exc).casefold():
            report["formal_inputs_changed_during_round"] = True
            report["formal_inputs_changed_paths"] = ["<formal-input-read>"]
            _mark_inconclusive(
                report,
                reason="formal_input_changed_during_round",
            )
    try:
        codex_before = report.get("codex_source_state_run_before", report.get("codex_source_state_before"))
        codex_after = _codex_source_state_snapshot()
        report["codex_source_state_after"] = codex_after
        changed_components = _codex_source_state_changed_components(
            codex_before,
            codex_after,
        )
        report["codex_source_state_changed_during_round"] = bool(
            changed_components
        )
        report["codex_source_state_changed_components"] = list(changed_components)
        if changed_components:
            _mark_inconclusive(
                report,
                reason="codex_source_state_changed_during_round",
            )
    except BaseException as exc:
        report["codex_source_state_after_error"] = type(exc).__name__
    try:
        report["schema_after_generation"] = _schema_snapshot()
    except BaseException as exc:
        report["schema_after_generation_error"] = type(exc).__name__
    before = report.get("schema_before_generation")
    after = report.get("schema_after_generation")
    before_tables = (
        set(before.get("tables", {})) if isinstance(before, dict) else set()
    )
    after_tables = set(after.get("tables", {})) if isinstance(after, dict) else set()
    if before_tables or after_tables:
        report["new_tables_during_authoring"] = sorted(
            after_tables - before_tables
        )
    audit_root = output_root / "agent-audit"
    report["agent_run_ids"] = _copy_agent_audit(
        external_round / "agent-runs",
        audit_root,
    )
    report["prompt_exposure_audit"] = _prompt_exposure_audit(audit_root, args)
    report["provider_event_summary"] = _provider_event_summary(audit_root)
    report["completed_at"] = _now()
    report.pop("checkpointed_at", None)
    # Do not let legacy partial reports reintroduce decorative digest fields
    # into the current report format.
    _write_json(
        output_root / "round-report.json",
        _without_report_hash_fields(report),
    )
    (output_root / "round-report.partial.json").unlink(missing_ok=True)


def _load_object(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected a JSON object: {path}")
    return value


def _round_paths(args: argparse.Namespace) -> tuple[Path, Path]:
    round_id = args.round_id
    if not round_id or round_id in {".", ".."} or any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for char in round_id):
        raise ValueError("round-id must contain only letters, digits, underscores or hyphens")
    return ROUNDS_ROOT / round_id, args.external_root.expanduser().resolve() / round_id


def _require_job(value: object, *, job_id: int | None = None) -> dict[str, Any]:
    if (
        not isinstance(value, dict)
        or type(value.get("job_id")) is not int
        or not SIGNED_INT32_MIN <= value["job_id"] <= SIGNED_INT32_MAX
        or (job_id is not None and value["job_id"] != job_id)
        or not isinstance(value.get("state"), str)
        or value["state"] not in _JOB_STATES
    ):
        raise RuntimeError("server returned an invalid Site-AI job response")
    return value


def _wait_for_authoring(
    client: OperatorHttpClient,
    *,
    args: argparse.Namespace,
    report: dict[str, Any],
    output_root: Path,
) -> dict[str, Any]:
    """Submit once and observe autonomous work until review or termination.

    Each CLI turn has its own server-side timeout. This observer imposes no
    cumulative generation timeout and never requests a revision or repair.
    A lost POST response is never resubmitted.
    """

    interval = positive_seconds(args.poll_seconds)
    report["authoring_observation"] = {
        "poll_interval_seconds": interval, "overall_timeout_seconds": None,
    }
    receipt = report.get("start_receipt")
    if receipt is None:
        if report.get("submission_started"):
            raise RuntimeError("job submission outcome is unknown; inspect server state before resubmitting")
        report["submission_started"] = True
        _checkpoint_report(output_root, report)
        receipt = _require_job(client.request(
            "POST", "/api/site-ai/jobs",
            payload={
                "apex_domain_id": report["apex_domain_id"], "operation": "select",
                "target_package_id": None, "instruction": None,
            },
        ))
        report["start_receipt"] = receipt
    final = _require_job(receipt)
    job_id = final["job_id"]
    report["final_job"] = final
    _checkpoint_report(output_root, report)
    timeline = report.setdefault("timeline", [])
    with ExitStack() as stack:
        runs = Path(report["external_state"]) / "agent-runs" if report.get("external_state") else None
        watcher = stack.enter_context(TurnResults(runs)) if runs and runs.is_dir() else None
        while True:
            final = _require_job(client.request(
                "GET", f"/api/site-ai/jobs/{job_id}", operation_seconds=30.0,
            ), job_id=job_id)
            if not timeline or timeline[-1]["job"] != final:
                timeline.append({"at": _now(), "job": final})
            _append_progress(
                output_root / "progress.jsonl", "authoring_observed",
                job_id=job_id, state=final["state"], claim_epoch=final.get("claim_epoch"),
            )
            report["final_job"] = final
            _checkpoint_report(output_root, report)
            if final["state"] in _ROUND_STOP_STATES:
                break
            if watcher is None:
                time.sleep(interval)
            elif final["state"] == "validating":
                # The CLI has exited; wait only for host validation to settle.
                time.sleep(min(interval, 1.0))
            elif watcher.wait(interval):
                time.sleep(min(interval, 1.0))
    return final


def _candidate_pages(client: OperatorHttpClient, path: str, *, commit: str, limit: int):
    offset = 0
    while True:
        value = client.request("GET", path + "?" + urlencode({
            "candidate_commit_oid": commit, "offset": offset, "limit": limit,
        }))
        if not isinstance(value, dict) or value.get("candidate_commit_oid") != commit or value.get("offset") != offset:
            raise RuntimeError("server returned an inconsistent candidate page")
        yield value
        next_offset = value.get("next_offset")
        if not value.get("has_more"):
            if next_offset is not None:
                raise RuntimeError("server returned an inconsistent candidate page boundary")
            return
        if type(next_offset) is not int or next_offset <= offset:
            raise RuntimeError("server returned a non-advancing candidate page")
        offset = next_offset


def _collect_candidate(
    *,
    client: OperatorHttpClient,
    snapshot: dict[str, Any],
    output_root: Path,
) -> dict[str, Any]:
    commit = snapshot.get("candidate_commit_oid")
    if not isinstance(commit, str) or not commit:
        raise RuntimeError("awaiting-review job has no candidate commit")
    candidate_root = output_root / "candidate"
    if candidate_root.exists():
        raise FileExistsError("candidate was already exported")
    output_root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="candidate-export-", dir=output_root) as temporary:
        staging = Path(temporary) / "source"
        staging.mkdir()
        _download_candidate(client, snapshot=snapshot, commit=commit, candidate_root=staging)
        staging.rename(candidate_root)
    notes = output_root / "notes" / "global-notes.md"
    return {
        "commit_oid": commit, "candidate_root": str(candidate_root),
        "tree": _tree_inventory(candidate_root),
        "global_notes_path": str(notes) if notes.is_file() else None,
        "global_notes_scope": "round_local_only",
    }


def _download_candidate(
    client: OperatorHttpClient,
    *,
    snapshot: dict[str, Any],
    commit: str,
    candidate_root: Path,
) -> None:
    path = f"/api/site-ai/jobs/{snapshot['job_id']}/candidate/files"
    entries: list[dict[str, Any]] = []
    for page in _candidate_pages(client, path, commit=commit, limit=100):
        items = page.get("items")
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise RuntimeError("server returned an invalid candidate file list")
        entries.extend(items)
    for entry in entries:
        relative = entry.get("path")
        if not isinstance(relative, str) or not relative or "\\" in relative or "\x00" in relative:
            raise RuntimeError("server returned an unsafe candidate path")
        relative_path = PurePosixPath(relative)
        if relative_path.is_absolute() or relative_path.as_posix() != relative or any(part in {".", ".."} for part in relative_path.parts):
            raise RuntimeError("server returned an unsafe candidate path")
        destination = candidate_root / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        size = 0
        with destination.open("xb") as stream:
            for page in _candidate_pages(client, path + "/" + quote(relative, safe="/"), commit=commit, limit=65536):
                if page.get("path") != relative or page.get("size") != entry.get("size") or page.get("offset") != size:
                    raise RuntimeError("server returned a different candidate file")
                if page.get("encoding") == "utf-8":
                    data = page["content"].encode("utf-8")
                elif page.get("encoding") == "base64":
                    data = base64.b64decode(page["content"], validate=True)
                else:
                    raise RuntimeError("server returned an unsupported candidate encoding")
                if len(data) != page.get("content_bytes"):
                    raise RuntimeError("server returned incomplete candidate bytes")
                stream.write(data)
                size += len(data)
        if size != entry.get("size"):
            raise RuntimeError("server returned incomplete candidate contents")
        destination.chmod(0o755 if entry.get("executable") else 0o644)


def _prepare(args: argparse.Namespace) -> dict[str, Any]:
    output_root, external_round = _round_paths(args)
    if output_root.exists() or external_round.exists():
        raise FileExistsError("round directories already exist; choose a new round-id")
    output_root.mkdir(parents=True)
    external_round.mkdir(parents=True, mode=0o700)
    environment = _configure_environment(args, external_round)
    from sqlalchemy import select

    from aichiver.db.models.site_ai import ApexDomain
    from aichiver.db.session import SessionLocal
    from aichiver.config import Settings
    from aichiver.authoring.generation.prompts import AUTONOMOUS_BUILD_PROMPT, VALIDATION_REVISION_PROMPT

    settings = Settings()
    # These paths must remain the paths used by reset and initial seed capture.
    environment["AICHIVER_LOCAL_ARTIFACT_ROOT"] = str(Path(settings.local_artifact_root).resolve())
    environment["AICHIVER_SITE_AI_PACKAGE_STORE_ROOT"] = str(Path(settings.site_ai_package_store_root).resolve())
    environment.pop("AICHIVER_SITE_AI_ROUND_CONFIG", None)
    topic = _topic_profile_contract()
    config = settings.site_ai_llm
    with SessionLocal() as db:
        apex_id = db.scalar(select(ApexDomain.id).where(ApexDomain.apex_hostname == APEX_HOSTNAME))
    if apex_id is None:
        raise RuntimeError(f"capture the initial seed URLs before preparing the round: {APEX_HOSTNAME}")
    baseline = output_root / FORMAL_INPUT_BASELINE_DIRNAME
    snapshot = _formal_authoring_input_snapshot(copy_root=baseline)
    _write_json(output_root / "formal-inputs-before.json", snapshot)
    initial_packfiles = external_round / "initial-packfiles"
    initial_data = _initial_data_snapshot(Path(settings.local_artifact_root) / "packfiles", initial_packfiles)
    initial_data_path = external_round / "initial-data.json"
    _write_json(initial_data_path, initial_data)
    initial_data_path.chmod(0o400)
    codex_environment = prepare_codex_home(external_round / "codex-home") if config.adapter == "codex" else {}
    claude_environment = prepare_claude_home(external_round / "claude-home") if config.adapter == "claude" else {}
    # Probe and audit the same frozen provider inputs that the server will use.
    os.environ.update(codex_environment)
    descriptor = {
        "environment": environment, "llm": dataclasses.asdict(config),
        "codex_environment": codex_environment,
        "claude_environment": claude_environment,
        "build_prompt": AUTONOMOUS_BUILD_PROMPT, "repair_prompt": VALIDATION_REVISION_PROMPT,
        "round_output": str(output_root), "repo_root": str(REPO_ROOT),
        "source_baseline": str(baseline), "inputs_root": str(external_round / "frozen-inputs"),
        "initial_data_path": str(initial_data_path), "initial_packfile_root": str(initial_packfiles),
        "proxy_url": args.proxy_url, "proxy_route": args.proxy_route,
    }
    descriptor_path = external_round / "round-config.json"
    with open(descriptor_path, "x", encoding="utf-8", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
        stream.write(json.dumps(descriptor, ensure_ascii=False, allow_nan=False, indent=2) + "\n")
    report = {
        "profile": "aichiver-site-ai-real-authoring-round-v3", "status": "prepared",
        "round_id": args.round_id, "prepared_at": _now(),
        "adapter": config.adapter, "model": config.model, "reasoning_effort": config.effort,
        "codex_turn_timeout_seconds": settings.site_ai_turn_timeout_seconds,
        "apex_hostname": APEX_HOSTNAME,
        "apex_domain_id": int(apex_id), "subject_term": SUBJECT_TERM,
        "topic_contract": topic, "topic_profile": str(PROFILE_PATH),
        "round_output": str(output_root), "external_state": str(external_round),
        "round_config": str(descriptor_path), "formal_inputs_before": _formal_authoring_input_summary(snapshot),
        "initial_data": {"path": str(initial_data_path), "table_count": len(initial_data["tables"])},
        "schema_before_generation": _schema_snapshot(),
        "codex_source_state_before": _codex_source_state_snapshot(),
        "proxy_route_name": args.proxy_route, "proxy_route_transport": "ephemeral_host_tcp_relay",
        "raw_proxy_endpoint_model_environment": False,
    }
    _checkpoint_report(output_root, report)
    _append_progress(output_root / "progress.jsonl", "round_prepared", round_id=args.round_id)
    return report


def _check_pre_model_inputs(output_root: Path, report: dict[str, Any]) -> None:
    before = _load_object(output_root / "formal-inputs-before.json")
    current = _formal_authoring_input_snapshot()
    paths = sorted(set(_formal_authoring_input_changes(before, current) + _formal_authoring_input_content_changes(output_root / FORMAL_INPUT_BASELINE_DIRNAME)))
    report["formal_inputs_changed_before_model"] = bool(paths)
    report["formal_inputs_changed_before_model_paths"] = paths
    run_before = _codex_source_state_snapshot()
    components = _codex_source_state_changed_components(report["codex_source_state_before"], run_before)
    report["codex_source_state_changed_before_model"] = bool(components)
    report["codex_source_state_changed_before_model_components"] = list(components)
    report["codex_source_state_run_before"] = run_before
    _checkpoint_report(output_root, report)
    if paths or components:
        _classify_exception_status(report)
        raise RuntimeError("prepared inputs changed before submission; prepare a new round")


def _run(args: argparse.Namespace) -> dict[str, Any]:
    positive_seconds(args.poll_seconds)
    output_root, external_round = _round_paths(args)
    report_path = output_root / "round-report.partial.json"
    if not report_path.is_file():
        report_path = output_root / "round-report.json"
    report = _load_object(report_path)
    if report.get("external_state") != str(external_round):
        raise RuntimeError("prepared round does not match --external-root")
    if report.get("candidate") is not None:
        raise RuntimeError("this round already has a candidate; use evaluate_round or activate_round")
    configuration = _load_object(Path(report["round_config"]))
    os.environ.update(configuration["environment"])
    os.environ.update(configuration.get("codex_environment", {}))
    args.proxy_url = configuration["proxy_url"]
    startup = _load_object(output_root / "server-inputs.json")
    report.update(startup)
    if previous_failure := report.pop("failure", None):
        report.setdefault("driver_failures", []).append(previous_failure)
    report.pop("completed_at", None)
    report["status"] = "inconclusive" if report.get("inconclusive_reason") else "running"
    report.setdefault("started_at", _now())
    if report.get("start_receipt") is None:
        _check_pre_model_inputs(output_root, report)
        report["provider_readiness"] = (
            {"status": "skipped", "reason": "operator_requested", "valid_model_request_sent": False}
            if args.skip_provider_probe else _provider_readiness()
        )
        _checkpoint_report(output_root, report)
        if report["provider_readiness"].get("status") == "not_ready":
            raise RuntimeError("selected Codex provider is not ready")
    with OperatorHttpClient.from_environment() as client:
        report["app_origin"] = client.origin
        final = _wait_for_authoring(client, args=args, report=report, output_root=output_root)
        if final["state"] == "awaiting_review":
            report["candidate"] = _collect_candidate(client=client, snapshot=final, output_root=output_root)
        else:
            report["candidate"] = None
    _checkpoint_audit_metrics(output_root, report, external_round / "agent-runs")
    if report.get("status") == "running":
        report["status"] = "completed" if final["state"] in {"awaiting_review", "succeeded"} else "failed"
    if report.get("failure"):
        _classify_exception_status(report)
    _finalize_report_artifacts(args=args, output_root=output_root, external_round=external_round, report=report)
    _append_progress(output_root / "progress.jsonl", "round_finished", status=report["status"], final_state=final["state"])
    return report


def main() -> int:
    args = _arguments()
    output_root, external_round = _round_paths(args)
    try:
        report = _prepare(args) if args.prepare else _run(args)
    except Exception as exc:
        if args.prepare:
            print(json.dumps({"status": "failed", "failure": _exception_summary(exc)}, ensure_ascii=False))
            return 1
        output_root.mkdir(parents=True, exist_ok=True)
        output_root.joinpath("failure.txt").write_text(traceback.format_exc(), encoding="utf-8")
        report = _load_partial_report(output_root)
        report.update({"round_id": args.round_id, "failure": _exception_summary(exc)})
        if isinstance(exc, OperatorHttpError):
            report["failure"]["operator_error"] = exc.payload
        _classify_exception_status(report)
        try:
            _checkpoint_audit_metrics(output_root, report, external_round / "agent-runs")
            _finalize_report_artifacts(args=args, output_root=output_root, external_round=external_round, report=report)
        except Exception as error:
            report["finalization_error"] = type(error).__name__
            _write_json(output_root / "round-report.json", report)
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
        return exc.exit_code if isinstance(exc, OperatorHttpError) else 1
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["status"] in {"prepared", "completed"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
