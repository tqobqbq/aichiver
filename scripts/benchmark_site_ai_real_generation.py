from __future__ import annotations

import argparse
import base64
import gc
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = REPO_ROOT / "src"
for _root in (str(SOURCE_ROOT), str(REPO_ROOT)):
    while _root in sys.path:
        sys.path.remove(_root)
sys.path[:0] = [str(SOURCE_ROOT), str(REPO_ROOT)]

PROFILE = "webarchiver-site-ai-real-generation-v1"
TARGET_APEX = "www.pixiv.net"
TARGET_SUBJECT = "マリア様がみてる"
TARGET_ENTRY_URLS = (
    "https://www.pixiv.net/tags/マリア様がみてる/novels",
    "https://www.pixiv.net/tags/マリア様がみてる/manga",
    "https://www.pixiv.net/tags/マリア様がみてる/illustrations",
)
PROXY_URL = "http://127.0.0.1:20171"
CGROUP_ROOT = Path("/sys/fs/cgroup/webarchiver-site-ai-eval")
ROUND_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}\Z")
_UNIX_SOCKET_SAFE_PATH_BYTES = 104
_ROUND_METRIC_COUNTER_MAX = 10**18
_ROUND_METRIC_KEY_LIMIT = 256
_PREFLIGHT_FETCH_ERROR_CODES = frozenset(
    {
        "fetch_route_unavailable",
        "global_rate_limit_unavailable",
        "invalid_transport",
        "invalid_url",
        "live_exploration_disabled",
        "network_target_blocked",
        "rate_limited",
        "unknown_fetch_route",
    }
)
_PREFLIGHT_FETCH_REASON_CODES = frozenset(
    {
        "cooldown",
        "dead",
        "deleted",
        "disabled",
        "dns_resolution_failed",
        "no_available_endpoints",
        "non_public_target",
        "pool_disabled",
    }
)
_PREFLIGHT_RETRY_REASONS = frozenset(
    {"dns_resolution_failed", "non_public_target"}
)
REVISION_INSTRUCTION = (
    "Perform a bounded human-review repair of the current reviewed candidate, not fresh discovery. Fix validation_summary "
    "first; otherwise inspect the draft. Preserve proven work and validate the tree. Static/frozen validation prove execution, "
    "not business acceptance: trace every release gate. Audit "
    "full requested identity as parser input, sentinel active value plus absent identity, explicit empty-page terminal evidence, and "
    "clamp/repeat against a queried bounded seen-signature set. Changed, conflicting, or malformed identity/type/count/carrier "
    "evidence must clear stale completeness before parse or defer; malformed is never absence. Simulate repeated one-, two-, and "
    "three-fetch invocations: surplus must rotate, every shape must progress beyond probes, probe-only cycles reserve or alternate "
    "later work, and too-small shares checkpoint or wait without refetching discarded prefixes. Shared byte/time exhaustion must stop "
    "every later helper, artifact, and DB call without state writes; two binary crossings cost `2 * 4 * ceil(N / 3)` plus envelopes. "
    "Retry state survives actual commit/rollback: all-fail uses platform state, counters clear only on recovery, attempts never reset, "
    "and helper timeouts use remaining budget. For archive_capture, read the data guide once, use documented stable fields, bind each "
    "archive to an incomplete unit before validation, and prove its artifact non-empty. Prior candidate code is not source evidence; "
    "every new source key needs current evidence. Persist valid primary content independently: malformed, missing, or unsupported "
    "auxiliary metadata leaves only that enrichment incomplete and never discards the entity; inspect every evidence-observed inline "
    "or embedded reader-facing media carrier across payload roots. Distinguish absent, explicit null/empty, and malformed values. Bind "
    "every media URL, response, capture, and artifact to its owning entity and semantic variant; host or MIME alone is insufficient. "
    "Container completion requires signature/readability and exact ordered members: identity/count/order, with no missing, extra, or "
    "duplicate entries. Ordered relations must preserve and validate ordinal/direction/member consistency. The registered "
    "scheduler-shaped router call must itself create and verify representative durable primary/relation/media effects from a "
    "controlled before-state; prior direct calls, pre-existing rows, and probe-only output do not count. Use tools for one "
    "gap; read the minimum, reuse handles, and stop when resolved."
)


def _json(value: object, *, pretty: bool = False) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        indent=2 if pretty else None,
        separators=None if pretty else (",", ":"),
        default=str,
    )


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (_json(value, pretty=True) + "\n").encode("utf-8")
    descriptor, raw = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(raw)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _quote_ident(value: str) -> str:
    if re.fullmatch(r"[a-z][a-z0-9_]{0,62}", value) is None:
        raise ValueError("unsafe PostgreSQL identifier")
    return '"' + value.replace('"', '""') + '"'


def _quote_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _run_psql(sql: str, *, database: str = "postgres") -> None:
    completed = subprocess.run(
        [
            "sudo",
            "-u",
            "postgres",
            "psql",
            "--no-psqlrc",
            "--quiet",
            "--set",
            "ON_ERROR_STOP=1",
            "--dbname",
            database,
        ],
        input=sql,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            "PostgreSQL administrator command failed: "
            + completed.stderr.strip()[:500]
        )


@dataclass(frozen=True, slots=True)
class DatabaseFixture:
    name: str
    owner: str
    app: str
    data: str
    control: str
    app_password: str
    data_password: str
    control_password: str

    @classmethod
    def allocate(cls) -> "DatabaseFixture":
        suffix = secrets.token_hex(6)
        return cls(
            name=f"wa_eval_{suffix}",
            owner=f"wa_owner_{suffix}",
            app=f"wa_app_{suffix}",
            data=f"wa_data_{suffix}",
            control=f"wa_control_{suffix}",
            app_password=secrets.token_hex(24),
            data_password=secrets.token_hex(24),
            control_password=secrets.token_hex(24),
        )

    def url(self, role: str, password: str) -> str:
        return (
            f"postgresql+psycopg://{role}:{password}"
            f"@127.0.0.1:5432/{self.name}"
        )

    @property
    def app_url(self) -> str:
        return self.url(self.app, self.app_password)

    @property
    def data_url(self) -> str:
        return self.url(self.data, self.data_password)

    @property
    def control_url(self) -> str:
        return self.url(self.control, self.control_password)

    def provision(self) -> None:
        owner = _quote_ident(self.owner)
        app = _quote_ident(self.app)
        data = _quote_ident(self.data)
        control = _quote_ident(self.control)
        database = _quote_ident(self.name)
        _run_psql(
            f"CREATE ROLE {owner} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
            "NOREPLICATION NOBYPASSRLS;\n"
            f"CREATE ROLE {app} LOGIN INHERIT PASSWORD {_quote_literal(self.app_password)} "
            "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;\n"
            f"CREATE ROLE {data} LOGIN INHERIT PASSWORD {_quote_literal(self.data_password)} "
            "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;\n"
            f"CREATE ROLE {control} LOGIN INHERIT PASSWORD {_quote_literal(self.control_password)} "
            "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;\n"
            f"GRANT {owner} TO {app}, {data};\n"
            f"GRANT pg_monitor, pg_signal_backend TO {control};\n"
            f"CREATE DATABASE {database} OWNER {owner};\n"
            f"REVOKE ALL ON DATABASE {database} FROM PUBLIC;\n"
            f"GRANT CONNECT ON DATABASE {database} TO {app}, {data}, {control};\n"
        )
        _run_psql(
            f"ALTER SCHEMA public OWNER TO {owner};\n"
            "REVOKE ALL ON SCHEMA public FROM PUBLIC;\n"
            f"GRANT USAGE, CREATE ON SCHEMA public TO {owner};\n"
            f"CREATE SCHEMA webarchiver_control AUTHORIZATION {control};\n"
            "REVOKE ALL ON SCHEMA webarchiver_control FROM PUBLIC;\n"
            f"SET ROLE {control};\n"
            "CREATE TABLE webarchiver_control.execution_gate ("
            "id smallint PRIMARY KEY CHECK (id = 1),"
            "poisoned boolean NOT NULL,"
            "epoch bigint NOT NULL CHECK (epoch > 0));\n"
            "REVOKE ALL ON TABLE webarchiver_control.execution_gate FROM PUBLIC;\n"
            "INSERT INTO webarchiver_control.execution_gate (id, poisoned, epoch) "
            "VALUES (1, false, 1);\n"
            "RESET ROLE;\n",
            database=self.name,
        )

    def cleanup(self) -> None:
        try:
            _run_psql(
                f"DROP DATABASE IF EXISTS {_quote_ident(self.name)} WITH (FORCE);\n"
                f"REVOKE {_quote_ident(self.owner)} FROM {_quote_ident(self.app)}, {_quote_ident(self.data)};\n"
                f"REVOKE pg_monitor, pg_signal_backend FROM {_quote_ident(self.control)};\n"
                f"DROP ROLE IF EXISTS {_quote_ident(self.app)};\n"
                f"DROP ROLE IF EXISTS {_quote_ident(self.data)};\n"
                f"DROP ROLE IF EXISTS {_quote_ident(self.control)};\n"
                f"DROP ROLE IF EXISTS {_quote_ident(self.owner)};\n"
            )
        except Exception:
            pass


@dataclass(frozen=True, slots=True)
class RoundPaths:
    root: Path
    package_store: Path
    agent_runs: Path
    invocation_state: Path
    artifacts: Path
    report_dir: Path

    @classmethod
    def allocate(cls, round_name: str) -> "RoundPaths":
        # The human-readable round belongs in the durable report, not in IPC
        # paths. Linux AF_UNIX paths are short and the invocation adds a UUID
        # plus nested helper/database socket names below this root.
        root = Path(tempfile.mkdtemp(prefix="site-ai-"))
        projected_helper_socket = (
            root
            / "invocations"
            / ("0" * 32)
            / "ipc"
            / "helper"
            / "helper.sock"
        )
        if len(os.fsencode(projected_helper_socket)) >= _UNIX_SOCKET_SAFE_PATH_BYTES:
            shutil.rmtree(root, ignore_errors=True)
            raise RuntimeError("evaluation temporary root is too long for AF_UNIX IPC")
        report_dir = REPO_ROOT / ".artifacts" / "site-ai-real-generation" / round_name
        if report_dir.exists():
            shutil.rmtree(report_dir)
        report_dir.mkdir(parents=True)
        return cls(
            root=root,
            package_store=root / "package-store",
            agent_runs=root / "agent-runs",
            invocation_state=root / "invocations",
            artifacts=root / "artifacts",
            report_dir=report_dir,
        )


def _prepare_cgroup_root() -> dict[str, object]:
    CGROUP_ROOT.mkdir(mode=0o700, exist_ok=True)
    controllers = set(
        (CGROUP_ROOT / "cgroup.controllers").read_text(encoding="ascii").split()
    )
    if not {"memory", "pids"}.issubset(controllers):
        raise RuntimeError("evaluation cgroup lacks memory or pids controller")
    (CGROUP_ROOT / "cgroup.subtree_control").write_text(
        "+memory +pids", encoding="ascii"
    )
    enabled = set(
        (CGROUP_ROOT / "cgroup.subtree_control").read_text(encoding="ascii").split()
    )
    if not {"memory", "pids"}.issubset(enabled):
        raise RuntimeError("evaluation cgroup controllers were not enabled")
    return {"status": "ready", "controllers": sorted(enabled)}


def _configure_environment(
    fixture: DatabaseFixture,
    paths: RoundPaths,
    *,
    model: str,
    effort: str,
    timeout_seconds: int,
    tool_budget: int,
    total_token_budget: int,
    uncached_token_budget: int,
) -> None:
    values = {
        "WEBARCHIVER_DATABASE_URL": fixture.app_url,
        "WEBARCHIVER_DATABASE_OWNER_ROLE": fixture.owner,
        "WEBARCHIVER_SITE_AI_DATA_DATABASE_URL": fixture.data_url,
        "WEBARCHIVER_SITE_AI_BACKEND_CONTROL_DATABASE_URL": fixture.control_url,
        "WEBARCHIVER_SITE_AI_PACKAGE_STORE_ROOT": str(paths.package_store),
        "WEBARCHIVER_SITE_AI_AGENT_RUN_ROOT": str(paths.agent_runs),
        "WEBARCHIVER_SITE_AI_INVOCATION_STATE_ROOT": str(paths.invocation_state),
        "WEBARCHIVER_SITE_AI_DELEGATED_CGROUP_ROOT": str(CGROUP_ROOT),
        "WEBARCHIVER_LOCAL_ARTIFACT_ROOT": str(paths.artifacts),
        "WEBARCHIVER_SCRIPTS_ROOT": str(REPO_ROOT / "scripts"),
        "WEBARCHIVER_PROXY_POOL_ENABLED": "true",
        "WEBARCHIVER_SITE_AI_LIVE_EXPLORE": "1",
        "WEBARCHIVER_LLM_CLI_PROVIDER": "codex",
        "WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER": "none",
        "WEBARCHIVER_SITE_AI_CODEX_MODEL": model,
        "WEBARCHIVER_SITE_AI_CODEX_REASONING_EFFORT": effort,
        "WEBARCHIVER_SITE_AI_AUTONOMOUS_SESSION_TIMEOUT_SECONDS": str(
            timeout_seconds
        ),
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS": str(tool_budget),
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS": str(
            total_token_budget
        ),
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS": str(
            uncached_token_budget
        ),
        "WEBARCHIVER_CRAWL_APEX_RATE_LIMIT_WINDOWS": (
            "[[30.0,300],[3600.0,2000],[86400.0,5000]]"
        ),
        "WEBARCHIVER_SITE_AI_VALIDATION_WALL_SECONDS": "600",
        "WEBARCHIVER_SITE_AI_RUNTIME_WALL_SECONDS": "300",
        "WEBARCHIVER_SITE_AI_VALIDATION_PIDS": "128",
        "WEBARCHIVER_SITE_AI_RUNTIME_PIDS": "96",
        "WEBARCHIVER_SITE_AI_INVOCATION_CLEANUP_SECONDS": "20",
        "WEBARCHIVER_TLDEXTRACT_OFFLINE": "true",
        "WEBARCHIVER_LOCAL_READINESS_MODE": "true",
    }
    os.environ.update(values)


def _run_migrations() -> dict[str, object]:
    completed = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=REPO_ROOT,
        env=os.environ.copy(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError("fresh Alembic migration failed: " + completed.stderr[-500:])
    return {"status": "ready", "revision": "0001_fresh_schema"}


def _reset_candidate_notes() -> dict[str, object]:
    candidate = REPO_ROOT / "scripts" / "site_packages" / "knowledge" / "candidate"
    removed = candidate.exists()
    if candidate.is_symlink():
        raise RuntimeError("candidate knowledge root must not be a symlink")
    if removed:
        shutil.rmtree(candidate)
    return {"status": "ready", "removed_previous_candidate": removed}


def _seed_database(fixture: DatabaseFixture) -> int:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from webarchiver.db.bootstrap import bootstrap_database
    from webarchiver.db.models import ApexDomain, FullDomain, ProxyEndpoint
    from webarchiver.storage.shared import get_or_create_url

    engine = create_engine(fixture.app_url, future=True)
    maker = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    try:
        with maker() as db:
            bootstrap_database(db)
            apex_id: int | None = None
            for url in TARGET_ENTRY_URLS:
                row = get_or_create_url(db, url)
                db.flush()
                full_domain = db.get(FullDomain, row.full_domain_id)
                apex = (
                    db.get(ApexDomain, full_domain.apex_domain_id)
                    if full_domain is not None
                    else None
                )
                if apex is None:
                    raise RuntimeError("seed URL lost its apex")
                apex_id = int(apex.id) if apex_id is None else apex_id
                if int(apex.id) != apex_id:
                    raise RuntimeError("seed URLs resolved to different apex rows")
            assert apex_id is not None
            apex = db.get(ApexDomain, apex_id)
            assert apex is not None
            apex.notes_json = {"site_ai_subject_term": TARGET_SUBJECT}
            db.add(
                ProxyEndpoint(
                    proxy_url=PROXY_URL,
                    label="anonymous-pool-entry",
                    enabled=True,
                    health="unknown",
                )
            )
            db.commit()
            return apex_id
    finally:
        engine.dispose()


def _approved_knowledge_preflight() -> dict[str, object]:
    root = REPO_ROOT / "scripts" / "site_packages" / "knowledge"
    forbidden = (TARGET_APEX, TARGET_SUBJECT, PROXY_URL, "127.0.0.1:20171")
    files = 0
    total = 0
    hits: list[str] = []
    for path in sorted(root.rglob("*.md")) if root.is_dir() else ():
        if "candidate" in path.relative_to(root).parts:
            continue
        payload = path.read_text(encoding="utf-8")
        files += 1
        total += len(payload.encode("utf-8"))
        if any(value.casefold() in payload.casefold() for value in forbidden):
            hits.append(path.relative_to(root).as_posix())
    return {
        "status": "ready" if not hits else "failed",
        "files": files,
        "bytes": total,
        "forbidden_hits": hits,
    }


def _reference_preflight(paths: RoundPaths) -> dict[str, object]:
    from webarchiver.site_ai.agent_reference import (
        build_agent_reference_tree,
        validate_agent_reference_tree,
    )

    root = paths.root / "reference-preflight"
    forbidden = (
        TARGET_APEX,
        TARGET_SUBJECT,
        PROXY_URL,
        "127.0.0.1:20171",
        *TARGET_ENTRY_URLS,
    )
    manifest = build_agent_reference_tree(
        REPO_ROOT,
        root,
        forbidden_literals=forbidden,
    )
    validate_agent_reference_tree(root, forbidden_literals=forbidden)
    return {
        "status": "ready",
        "profile": manifest.get("profile"),
        "file_count": manifest.get("file_count"),
        "bytes": manifest.get("total_bytes"),
        "aggregate_sha256": manifest.get("sha256"),
    }


def _runtime_preflight(runtime: Any, apex_id: int) -> dict[str, object]:
    from webarchiver.route_packages.execution_context import current_execution_scope
    from webarchiver.site_ai.tool_live_fetch import fetch_live_url, list_fetch_routes
    from webarchiver.site_ai.tools import SiteAiToolContext

    with runtime.session_scope() as db:
        context = SiteAiToolContext(
            db=db,
            apex_domain_id=apex_id,
            apex_hostname=TARGET_APEX,
            execution_scope=current_execution_scope(),
            phase="build",
            candidate_knowledge_baseline={},
        )
        routes = list_fetch_routes(context)
        fetch_arguments = {
            "url": TARGET_ENTRY_URLS[0],
            "route_id": "pool:auto",
            "transport": "http",
        }
        fetched = fetch_live_url(context, fetch_arguments)
        attempt_count = 1
        if _retryable_preflight_fetch(fetched):
            # A fresh call reruns every public-target check. This is recovery
            # from a transient resolver observation, never a policy bypass.
            fetched = fetch_live_url(context, fetch_arguments)
            attempt_count = 2
    encoded = _json(routes)
    if PROXY_URL in encoded or "127.0.0.1:20171" in encoded:
        raise RuntimeError("proxy endpoint leaked through the route catalog")
    return {
        "status": "ready"
        if routes.get("status") == "ok" and fetched.get("status") == "ok"
        else "failed",
        "routes": routes,
        "fetch": {
            key: fetched.get(key)
            for key in (
                "status",
                "transport",
                "route_id",
                "http_status",
                "content_type",
                "fetched_at",
                "body_bytes",
            )
        }
        | _preflight_fetch_diagnostics(fetched)
        | {"attempt_count": attempt_count},
    }


def _retryable_preflight_fetch(fetched: object) -> bool:
    return bool(
        isinstance(fetched, dict)
        and fetched.get("status") == "error"
        and fetched.get("error") == "network_target_blocked"
        and fetched.get("reason") in _PREFLIGHT_RETRY_REASONS
    )


def _preflight_fetch_diagnostics(fetched: object) -> dict[str, str]:
    if not isinstance(fetched, dict):
        return {}
    diagnostics: dict[str, str] = {}
    error = fetched.get("error")
    if isinstance(error, str) and error in _PREFLIGHT_FETCH_ERROR_CODES:
        diagnostics["error"] = error
    reason = fetched.get("reason")
    if isinstance(reason, str) and reason in _PREFLIGHT_FETCH_REASON_CODES:
        diagnostics["reason"] = reason
    return diagnostics


def _table_snapshot(runtime: Any, *, samples: set[str] | None = None) -> dict[str, object]:
    from sqlalchemy import text

    sample_tables = samples or set()
    with runtime.session_scope() as db:
        names = list(
            db.execute(
                text(
                    "SELECT tablename FROM pg_catalog.pg_tables "
                    "WHERE schemaname = 'public' ORDER BY tablename"
                )
            ).scalars()
        )
        counts: dict[str, int] = {}
        sampled: dict[str, object] = {}
        for raw_name in names:
            name = str(raw_name)
            quoted = '"' + name.replace('"', '""') + '"'
            counts[name] = int(
                db.execute(text(f"SELECT count(*) FROM {quoted}")).scalar_one()
            )
            if name not in sample_tables:
                continue
            result = db.execute(text(f"SELECT * FROM {quoted} LIMIT 5"))
            rows = []
            for row in result.mappings():
                rows.append(
                    {
                        str(key): _bounded_value(value)
                        for key, value in row.items()
                    }
                )
            sampled[name] = rows
        return {"tables": counts, "samples": sampled}


def _bounded_value(value: object) -> object:
    if isinstance(value, bytes):
        return {
            "kind": "bytes",
            "bytes": len(value),
            "head_base64": base64.b64encode(value[:64]).decode("ascii"),
        }
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value if not isinstance(value, str) else value[:1000]
    return str(value)[:1000]


def _failure_type_names(error: BaseException) -> list[str]:
    try:
        reported = getattr(error, "failure_types", ())
    except BaseException:
        reported = ()
    if type(reported) not in (list, tuple):
        reported = ()
    names: list[str] = []
    for value in (type(error).__name__, *reported):
        if type(value) is str and value.isidentifier() and value not in names:
            names.append(value)
    return names[:16]


def _failure_diagnostics(error: BaseException) -> list[dict[str, str]]:
    from webarchiver.site_ai.tools import model_safe_error_message

    pending = [error]
    seen: set[int] = set()
    diagnostics: list[dict[str, str]] = []
    seen_limit = 64
    while pending and len(seen) < seen_limit and len(diagnostics) < 16:
        current = pending.pop()
        identity = id(current)
        if identity in seen:
            continue
        seen.add(identity)
        try:
            type_name = type(current).__name__
        except BaseException:
            type_name = "BaseException"
        try:
            message = model_safe_error_message(current, max_chars=300)
        except BaseException:
            message = ""
        diagnostics.append(
            {
                "type": type_name if type(type_name) is str else "BaseException",
                "message": message if type(message) is str else "",
            }
        )
        remaining = max(0, seen_limit - len(seen) - len(pending))
        if remaining:
            pending.extend(_round_budget_exception_children(current, remaining))
    return diagnostics


def _failure_invocation_trace(error: BaseException) -> list[dict[str, object]]:
    """Return the bounded host-only helper trace, never model feedback."""

    from webarchiver.site_ai.lifecycle_executor import (
        invocation_trace_from_failure,
    )

    return [dict(row) for row in invocation_trace_from_failure(error)]


def _successful_tool_result(payload: dict[str, object]) -> dict[str, object] | None:
    result = payload.get("result")
    if not isinstance(result, dict):
        return None
    ok = result.get("Ok")
    if not isinstance(ok, dict):
        return None
    content = ok.get("content")
    if not isinstance(content, list):
        return None
    for item in content:
        if not isinstance(item, dict) or item.get("type") != "text":
            continue
        text = item.get("text")
        if not isinstance(text, str):
            continue
        try:
            decoded = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(decoded, dict) and decoded.get("status") == "ok":
            return decoded
    return None


def _reconstruct_rollout_candidate(path: Path, *, base_tree: object | None = None):
    """Replay successful draft mutations from one host-only Codex rollout."""

    from webarchiver.site_ai.package_tree import (
        REGULAR_FILE_MODE,
        PackageTree,
        PackageTreeEntry,
        normalize_tree_path,
    )

    if base_tree is not None and not isinstance(base_tree, PackageTree):
        raise TypeError("base_tree must be a PackageTree or None")
    files: dict[str, bytes] = {
        entry.path: entry.data for entry in base_tree.entries
    } if base_tree is not None else {}
    modes: dict[str, int] = {
        entry.path: entry.mode for entry in base_tree.entries
    } if base_tree is not None else {}
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            try:
                event = json.loads(line)
            except json.JSONDecodeError as exc:
                raise RuntimeError(
                    f"rollout line {line_number} is not valid JSON"
                ) from exc
            payload = event.get("payload")
            if not isinstance(payload, dict) or payload.get("type") != "mcp_tool_call_end":
                continue
            invocation = payload.get("invocation")
            if not isinstance(invocation, dict):
                continue
            if invocation.get("server") != "webarchiver":
                continue
            tool = invocation.get("tool")
            if tool not in {
                "write_draft_files",
                "patch_draft_files",
                "delete_draft_files",
            }:
                continue
            response = _successful_tool_result(payload)
            if response is None:
                continue
            arguments = invocation.get("arguments")
            if not isinstance(arguments, dict):
                raise RuntimeError("successful draft mutation lacks arguments")
            if tool == "delete_draft_files":
                raw_files = arguments.get("files")
                if raw_files is None:
                    raw_files = arguments.get("paths")
                if not isinstance(raw_files, list):
                    raise RuntimeError("successful draft deletion lacks files")
                for raw_file in raw_files:
                    if isinstance(raw_file, str):
                        raw_path = raw_file
                        expected = None
                    elif isinstance(raw_file, dict):
                        raw_path = raw_file.get("path")
                        expected = raw_file.get("expected_sha256")
                    else:
                        raise RuntimeError("draft deletion file entry is invalid")
                    normalized = normalize_tree_path(raw_path)
                    previous = files.get(normalized)
                    if previous is None:
                        raise RuntimeError("rollout draft deletion target is absent")
                    if expected not in (None, ""):
                        if not isinstance(expected, str):
                            raise RuntimeError("draft deletion CAS digest is invalid")
                        if hashlib.sha256(previous).hexdigest() != expected:
                            raise RuntimeError("rollout draft deletion CAS chain is inconsistent")
                    files.pop(normalized, None)
                    modes.pop(normalized, None)
                continue

            raw_files = arguments.get("files")
            response_items = response.get("items")
            if not isinstance(raw_files, list) or not isinstance(response_items, list):
                raise RuntimeError("successful draft mutation lacks file results")
            results = {
                item.get("path"): item
                for item in response_items
                if isinstance(item, dict) and isinstance(item.get("path"), str)
            }
            for raw_file in raw_files:
                if not isinstance(raw_file, dict):
                    raise RuntimeError("draft mutation file entry is invalid")
                normalized = normalize_tree_path(raw_file.get("path"))
                expected = raw_file.get("expected_sha256")
                if tool == "patch_draft_files":
                    previous = files.get(normalized)
                    if previous is None:
                        raise RuntimeError("rollout draft patch target is absent")
                    if not isinstance(expected, str):
                        raise RuntimeError("rollout draft patch CAS digest is invalid")
                    if hashlib.sha256(previous).hexdigest() != expected:
                        raise RuntimeError(
                            "rollout draft patch CAS chain is inconsistent"
                        )
                    try:
                        content = previous.decode("utf-8")
                    except UnicodeDecodeError as exc:
                        raise RuntimeError(
                            "rollout draft patch target is not UTF-8"
                        ) from exc
                    replacements = raw_file.get("replacements")
                    if not isinstance(replacements, list) or not replacements:
                        raise RuntimeError(
                            "successful draft patch lacks replacements"
                        )
                    for replacement in replacements:
                        if not isinstance(replacement, dict):
                            raise RuntimeError(
                                "draft patch replacement is invalid"
                            )
                        old = replacement.get("old")
                        new = replacement.get("new")
                        if not isinstance(old, str) or not isinstance(new, str):
                            raise RuntimeError(
                                "draft patch replacement is not text"
                            )
                        if content.count(old) != 1:
                            raise RuntimeError(
                                "rollout draft patch replacement is not unique"
                            )
                        content = content.replace(old, new, 1)
                else:
                    content = raw_file.get("content")
                    if not isinstance(content, str):
                        raise RuntimeError("draft write content is not text")
                    if expected is None:
                        if normalized in files:
                            raise RuntimeError(
                                "rollout draft create target already exists"
                            )
                    else:
                        previous = files.get(normalized)
                        if (
                            previous is None
                            or hashlib.sha256(previous).hexdigest() != expected
                        ):
                            raise RuntimeError(
                                "rollout draft CAS chain is inconsistent"
                            )
                encoded = content.encode("utf-8")
                result = results.get(normalized)
                if (
                    not isinstance(result, dict)
                    or result.get("bytes") != len(encoded)
                    or result.get("sha256") != hashlib.sha256(encoded).hexdigest()
                ):
                    raise RuntimeError(
                        "rollout draft mutation result is inconsistent"
                    )
                files[normalized] = encoded
                modes.setdefault(normalized, REGULAR_FILE_MODE)
    if not files:
        raise RuntimeError("rollout contains no successful draft candidate")
    return PackageTree.from_entries(
        PackageTreeEntry(path=name, mode=modes[name], data=data)
        for name, data in files.items()
    )


def _load_replay_candidate(
    *,
    replay_rollout: Path | None,
    replay_base_rollout: Path | None,
    replay_candidate: Path | None,
    replay_candidate_digest: str | None,
    replay_delta_rollouts: Sequence[Path] | None = None,
) -> tuple[object, dict[str, object]]:
    """Load a replay baseline and apply ordered successful draft deltas.

    The baseline candidate digest is checked before any delta is applied. Each
    subsequent rollout is then reconstructed against the preceding tree, so
    ``expected_sha256`` remains a real CAS chain rather than an advisory list
    of independent patches.
    """

    from webarchiver.site_ai.package_tree import PackageTree

    delta_rollouts = () if replay_delta_rollouts is None else replay_delta_rollouts
    if isinstance(delta_rollouts, (str, bytes, Path)):
        raise TypeError("replay_delta_rollouts must be a sequence of paths")
    if replay_base_rollout is not None and replay_rollout is None:
        raise ValueError("replay_base_rollout requires replay_rollout")
    if replay_rollout is not None and replay_candidate is not None:
        raise ValueError("replay_rollout and replay_candidate are mutually exclusive")

    if replay_candidate is not None:
        tree = PackageTree.capture(replay_candidate)
        if replay_candidate_digest is None:
            raise ValueError("replay_candidate requires replay_candidate_digest")
        tree.require_digest(str(replay_candidate_digest))
        source = str(replay_candidate)
        base_source = None
        ordered_sources: list[dict[str, str]] = [
            {"kind": "candidate", "source": source}
        ]
    else:
        if replay_rollout is None:
            raise ValueError("a replay baseline is required before applying deltas")
        if replay_candidate_digest is not None:
            raise ValueError("replay_candidate_digest requires replay_candidate")
        if replay_base_rollout is not None:
            tree = _reconstruct_rollout_candidate(replay_base_rollout)
            base_source = str(replay_base_rollout)
            ordered_sources = [
                {"kind": "base_rollout", "source": base_source}
            ]
            tree = _reconstruct_rollout_candidate(replay_rollout, base_tree=tree)
        else:
            tree = _reconstruct_rollout_candidate(replay_rollout)
            base_source = None
            ordered_sources = []
        source = str(replay_rollout)
        ordered_sources.append({"kind": "rollout", "source": source})

    delta_sources: list[str] = []
    for delta in delta_rollouts:
        delta_path = Path(delta)
        tree = _reconstruct_rollout_candidate(delta_path, base_tree=tree)
        delta_source = str(delta_path)
        delta_sources.append(delta_source)
        ordered_sources.append({"kind": "delta_rollout", "source": delta_source})

    return tree, {
        "source": source,
        "base_source": base_source,
        "delta_sources": delta_sources,
        "ordered_sources": ordered_sources,
    }


class _ReplayGenerator:
    def __init__(self, tree: object) -> None:
        self.tree = tree
        self.generate_calls = 0

    def select_target(self, _job: object):
        from webarchiver.site_ai.workflow_runner import TargetDecision, TargetKind

        return TargetDecision(TargetKind.CREATE)

    def generate(self, request: object):
        from webarchiver.site_ai.package_tree import PackageTree
        from webarchiver.site_ai.workflow_runner import GenerationDisposition

        self.generate_calls += 1
        if self.generate_calls != 1:
            error = RuntimeError("replay candidate requested a model revision")
            feedback = getattr(request, "validation_feedback", None)
            if isinstance(feedback, str) and feedback:
                setattr(error, "validation_feedback", feedback)
            raise error
        workspace = Path(getattr(request, "workspace"))
        if any(workspace.iterdir()):
            raise RuntimeError("replay candidate workspace is not empty")
        for entry in getattr(self.tree, "entries"):
            target = workspace.joinpath(*entry.path.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(entry.data)
            target.chmod(0o755 if entry.executable else 0o644)
        observed = PackageTree.capture(workspace)
        observed.require_digest(getattr(self.tree, "digest"))
        return GenerationDisposition.READY


class _ReplayThenRealGenerator(_ReplayGenerator):
    """Seed once without a model, then delegate validation revisions."""

    def __init__(self, tree: object, delegate: object) -> None:
        super().__init__(tree)
        if not callable(getattr(delegate, "generate", None)):
            raise TypeError("real replay revision generator is invalid")
        self.delegate = delegate
        self.real_generate_calls = 0

    @property
    def last_selection_metrics(self):
        return getattr(self.delegate, "last_selection_metrics", None)

    @property
    def generation_metrics_history(self):
        return getattr(self.delegate, "generation_metrics_history", [])

    @property
    def last_audited_candidate(self):
        return getattr(self.delegate, "last_audited_candidate", None)

    @property
    def last_audited_digest(self):
        return getattr(self.delegate, "last_audited_digest", None)

    def generate(self, request: object):
        if self.generate_calls == 0:
            return super().generate(request)
        self.real_generate_calls += 1
        return self.delegate.generate(request)


class _RoundModelBudgetExceeded(RuntimeError):
    def __init__(self, snapshot: dict[str, object]) -> None:
        super().__init__("real-generation round model budget is exhausted")
        self.round_budget = snapshot


class _RoundBudgetGenerator:
    """Apply one cumulative host budget across fresh validation revisions."""

    _ENV = {
        "wall_seconds": "WEBARCHIVER_SITE_AI_AUTONOMOUS_SESSION_TIMEOUT_SECONDS",
        "tool_calls": "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS",
        "total_tokens": (
            "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS"
        ),
        "uncached_tokens": (
            "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS"
        ),
    }
    _OBSERVED_KEYS = {
        "tool_calls": "completed_tool_calls",
        "total_tokens": "cumulative_total_tokens",
        "uncached_tokens": "uncached_input_plus_output_tokens",
    }
    _EXCEPTION_GRAPH_LIMIT = 64

    def __init__(
        self,
        delegate: object,
        *,
        wall_seconds: float,
        tool_calls: int,
        total_tokens: int,
        uncached_tokens: int,
        clock: Any = time.monotonic,
    ) -> None:
        if not callable(getattr(delegate, "generate", None)):
            raise TypeError("round budget delegate is invalid")
        limits: dict[str, int | float] = {
            "wall_seconds": wall_seconds,
            "tool_calls": tool_calls,
            "total_tokens": total_tokens,
            "uncached_tokens": uncached_tokens,
        }
        if (
            isinstance(wall_seconds, bool)
            or not isinstance(wall_seconds, (int, float))
            or not math.isfinite(float(wall_seconds))
            or wall_seconds <= 0
        ):
            raise ValueError("round model wall_seconds must be positive and finite")
        for name in ("tool_calls", "total_tokens", "uncached_tokens"):
            value = limits[name]
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"round model {name} must be a positive integer")
        self.delegate = delegate
        self.limits = limits
        self._clock = clock
        self._started = float(clock())
        self._model_calls = 0
        self._stop_reason: str | None = None
        self._exception_metrics: list[dict[str, object]] = []
        self._usage_complete = True
        self._history_offset = len(self._raw_budget_history())

    @property
    def last_selection_metrics(self):
        return getattr(self.delegate, "last_selection_metrics", None)

    @property
    def generation_metrics_history(self):
        return getattr(self.delegate, "generation_metrics_history", [])

    @property
    def last_audited_candidate(self):
        return getattr(self.delegate, "last_audited_candidate", None)

    @property
    def last_audited_digest(self):
        return getattr(self.delegate, "last_audited_digest", None)

    def select_target(self, job: object):
        return self.delegate.select_target(job)

    def generate(self, request: object):
        before = self.snapshot()
        remaining = before["remaining"]
        if before["exhausted"] is True or not isinstance(remaining, dict) or any(
            float(remaining[name]) <= 0 for name in self._ENV
        ):
            if self._stop_reason is None:
                self._stop_reason = "limit_reached"
            raise _RoundModelBudgetExceeded(self.snapshot())
        history_before = len(self._raw_budget_history())
        if not self._usage_complete:
            raise _RoundModelBudgetExceeded(self.snapshot())
        previous = {name: os.environ.get(env) for name, env in self._ENV.items()}
        os.environ[self._ENV["wall_seconds"]] = str(
            max(0.001, float(remaining["wall_seconds"]))
        )
        for name in ("tool_calls", "total_tokens", "uncached_tokens"):
            os.environ[self._ENV[name]] = str(max(1, int(remaining[name])))
        self._model_calls += 1
        try:
            result = self.delegate.generate(request)
        except BaseException as exc:
            if len(self._raw_budget_history()) == history_before:
                metric = _round_budget_exception_metric(exc)
                if metric is None:
                    self._mark_usage_unavailable()
                else:
                    self._exception_metrics.append(metric)
            raise
        else:
            if len(self._raw_budget_history()) == history_before:
                self._mark_usage_unavailable()
            return result
        finally:
            for name, env in self._ENV.items():
                value = previous[name]
                if value is None:
                    os.environ.pop(env, None)
                else:
                    os.environ[env] = value

    def snapshot(self) -> dict[str, object]:
        consumed = {
            "wall_seconds": max(0.0, float(self._clock()) - self._started),
            "model_elapsed_seconds": 0.0,
            "tool_calls": 0,
            "total_tokens": 0,
            "uncached_tokens": 0,
        }
        selected: list[object] = self._budget_history(self._history_offset)
        selected = [*selected, *self._exception_metrics]
        for metric in selected:
            try:
                elapsed = _round_budget_metric_elapsed(metric)
                counters = _round_budget_metric_counters(metric)
            except BaseException:
                elapsed = None
                counters = None
            if elapsed is None or counters is None:
                self._mark_usage_unavailable()
                continue
            consumed["model_elapsed_seconds"] += elapsed
            for name, value in counters.items():
                consumed[name] += value
        remaining = {
            name: max(0.0, float(limit) - float(consumed[name]))
            for name, limit in self.limits.items()
        }
        exhausted = not self._usage_complete or any(
            value <= 0 for value in remaining.values()
        )
        stop_reason = self._stop_reason
        if stop_reason is None and exhausted:
            stop_reason = "limit_reached"
        return {
            "profile": "webarchiver-site-ai-round-model-budget-v1",
            "limits": dict(self.limits),
            "consumed": consumed,
            "remaining": remaining,
            "model_calls": self._model_calls,
            "exhausted": exhausted,
            "usage_complete": self._usage_complete,
            "stop_reason": stop_reason,
        }

    def _raw_budget_history(self) -> list[object]:
        try:
            history = getattr(self.delegate, "generation_metrics_history", [])
        except BaseException:
            self._mark_usage_unavailable()
            return []
        if type(history) not in (list, tuple):
            self._mark_usage_unavailable()
            return []
        return list(history)

    def _budget_history(self, start: int = 0) -> list[object]:
        history = self._raw_budget_history()
        normalized: list[object] = []
        for metric in history[max(0, start) :]:
            normalized_metric = _normalize_round_budget_metric(metric)
            normalized.append(normalized_metric)
            if normalized_metric is None:
                self._mark_usage_unavailable()
        return normalized

    def _mark_usage_unavailable(self) -> None:
        self._usage_complete = False
        self._stop_reason = "model_call_metrics_unavailable"


def _round_budget_metric_counters(
    metric: object,
) -> dict[str, int] | None:
    """Read only the final turn's complete session-cumulative counters."""

    if not _round_budget_dict_is_safe(metric):
        return None
    if "stream_budget" in metric:
        stream_budget = metric.get("stream_budget")
    elif "turns" in metric:
        raw_turns = metric.get("turns")
        if type(raw_turns) is not list or not raw_turns:
            return None
        final_turn = raw_turns[-1]
        if not _round_budget_dict_is_safe(final_turn):
            return None
        stream_budget = final_turn.get("stream_budget")
    elif "attempts" in metric:
        raw_attempts = metric.get("attempts")
        if type(raw_attempts) is not list or not raw_attempts:
            return None
        final_attempt = raw_attempts[-1]
        if not _round_budget_dict_is_safe(final_attempt):
            return None
        stream_budget = final_attempt.get("stream_budget")
    else:
        return None
    if not _round_budget_dict_is_safe(stream_budget):
        return None
    if (
        type(stream_budget.get("profile")) is not str
        or stream_budget.get("profile") != "webarchiver-codex-stream-budget-v1"
        or type(stream_budget.get("configured")) is not bool
        or stream_budget.get("configured") is not True
        or type(stream_budget.get("observer_attached")) is not bool
        or stream_budget.get("observer_attached") is not True
    ):
        return None
    observed = stream_budget.get("observed")
    if not _round_budget_dict_is_safe(observed):
        return None
    counters: dict[str, int] = {}
    for name, key in _RoundBudgetGenerator._OBSERVED_KEYS.items():
        value = observed.get(key)
        if (
            type(value) is not int
            or value < 0
            or value > _ROUND_METRIC_COUNTER_MAX
        ):
            return None
        counters[name] = value
    return counters


def _round_budget_metric_elapsed(metric: object) -> float | None:
    if not _round_budget_dict_is_safe(metric):
        return None
    raw = metric.get("elapsed_seconds")
    if type(raw) not in (int, float):
        return None
    try:
        parsed = float(raw)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(parsed) or parsed < 0:
        return None
    return parsed


def _round_budget_dict_is_safe(value: object) -> bool:
    if type(value) is not dict:
        return False
    try:
        if len(value) > _ROUND_METRIC_KEY_LIMIT:
            return False
        return all(type(key) is str for key in value)
    except BaseException:
        return False


def _normalize_round_budget_metric(metric: object) -> dict[str, object] | None:
    """Copy only the bounded counters needed by the host round ledger."""

    elapsed = _round_budget_metric_elapsed(metric)
    counters = _round_budget_metric_counters(metric)
    if elapsed is None or counters is None:
        return None
    observed = {
        "completed_tool_calls": counters["tool_calls"],
        "cumulative_total_tokens": counters["total_tokens"],
        "uncached_input_plus_output_tokens": counters["uncached_tokens"],
    }
    return {
        "elapsed_seconds": elapsed,
        "turns": [
            {
                "stream_budget": {
                    "profile": "webarchiver-codex-stream-budget-v1",
                    "configured": True,
                    "observer_attached": True,
                    "observed": observed,
                }
            }
        ],
    }


def _round_budget_exception_metric(error: BaseException) -> dict[str, object] | None:
    """Find host-only provider counters without serializing exception text."""

    pending = [error]
    seen: set[int] = set()
    while pending and len(seen) < _RoundBudgetGenerator._EXCEPTION_GRAPH_LIMIT:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        try:
            raw_metrics = getattr(current, "metrics", None)
            if type(raw_metrics) is dict:
                metric = _normalize_round_budget_metric(raw_metrics)
                if metric is not None:
                    return metric
        except BaseException:
            # Provider diagnostics are untrusted and must never replace the
            # original model-call failure. No usable metric fails closed.
            pass
        remaining = max(
            0,
            _RoundBudgetGenerator._EXCEPTION_GRAPH_LIMIT - len(seen) - len(pending),
        )
        if remaining:
            pending.extend(_round_budget_exception_children(current, remaining))
    return None


def _round_budget_exception_children(
    error: BaseException,
    limit: int,
) -> tuple[BaseException, ...]:
    if limit <= 0:
        return ()
    children: list[BaseException] = []
    for attribute in ("__cause__", "__context__"):
        try:
            child = getattr(error, attribute, None)
        except BaseException:
            continue
        if isinstance(child, BaseException):
            children.append(child)
            if len(children) >= limit:
                return tuple(children)
    try:
        nested = getattr(error, "exceptions", ())
    except BaseException:
        nested = ()
    if type(nested) is tuple:
        for child in nested[: max(0, limit - len(children))]:
            if isinstance(child, BaseException):
                children.append(child)
    return tuple(children)


def _audit_replay_tree(tree: object, paths: RoundPaths) -> dict[str, object]:
    """Re-audit one imported candidate before executing or exposing it."""

    from webarchiver.site_ai.model_visibility import (
        audit_model_visible_tree,
        model_boundary_forbidden_values,
    )

    root = paths.root / "replay-audit"
    root.mkdir(mode=0o700)
    try:
        for entry in getattr(tree, "entries"):
            target = root.joinpath(*entry.path.split("/"))
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            target.write_bytes(entry.data)
            target.chmod(0o700 if entry.executable else 0o600)
        forbidden = model_boundary_forbidden_values(
            os.environ,
            {
                "WEBARCHIVER_SITE_AI_EVALUATION_ID": str(paths.root),
                "WEBARCHIVER_SITE_AI_REPO_ROOT": str(REPO_ROOT),
                "WEBARCHIVER_SITE_AI_PROXY_URL": PROXY_URL,
            },
        )
        audit = audit_model_visible_tree(
            root,
            forbidden_values=forbidden,
            allowed_literals=(TARGET_APEX, *TARGET_ENTRY_URLS),
        )
        if audit.get("passed") is not True:
            raise RuntimeError("replay candidate failed model-visibility audit")
        return audit
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _copy_replay_tree(tree: object, destination: Path) -> dict[str, object]:
    """Persist an audited replay input even when dynamic validation rejects it."""

    from webarchiver.site_ai.package_tree import PackageTree

    destination.mkdir(parents=True, exist_ok=False)
    for entry in getattr(tree, "entries"):
        target = destination.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)
        target.chmod(0o700 if entry.executable else 0o600)
    observed = PackageTree.capture(destination)
    observed.require_digest(getattr(tree, "digest"))
    return {
        "digest": observed.digest,
        "file_count": len(observed.entries),
        "bytes": sum(len(entry.data) for entry in observed.entries),
        "files": [entry.path for entry in observed.entries],
    }


def _copy_candidate(runtime: Any, job_id: int, digest: str, destination: Path) -> dict[str, object]:
    seal = runtime.candidates.find(job_id, digest)
    tree = runtime.candidates.tree(seal)
    destination.mkdir(parents=True, exist_ok=True)
    for entry in tree.entries:
        target = destination.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)
        target.chmod(0o700 if entry.executable else 0o600)
    source = "\n".join(
        entry.data.decode("utf-8", errors="replace")
        for entry in tree.entries
        if entry.path.endswith((".py", ".md", ".txt"))
    ).casefold()
    return {
        "digest": tree.digest,
        "file_count": len(tree.entries),
        "bytes": sum(len(entry.data) for entry in tree.entries),
        "files": [entry.path for entry in tree.entries],
        "quality_signals": {
            "fetch_time": any(term in source for term in ("fetched_at", "observed_at", "crawl_time", "captured_at")),
            "durable_progress": any(term in source for term in ("cursor", "watermark", "checkpoint")),
            "deduplication": any(term in source for term in ("dedup", "unique", "on conflict")),
            "periodic_entrypoint": any(term in source for term in ("periodic", "refresh", "discover", "plan")),
            "artifact_handling": "store_artifact" in source,
        },
    }


def _last_audited_tree(generator: object) -> object | None:
    pending = [generator]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        tree = getattr(current, "last_audited_candidate", None)
        if tree is not None and isinstance(getattr(tree, "digest", None), str):
            return tree
        delegate = getattr(current, "delegate", None)
        if delegate is not None:
            pending.append(delegate)
    return None


def _copy_last_audited_candidate(
    generator: object,
    destination: Path,
) -> dict[str, object] | None:
    tree = _last_audited_tree(generator)
    if tree is None or destination.exists():
        return None
    copied = _copy_replay_tree(tree, destination)
    copied["source"] = "last_static_and_visibility_audited_draft"
    return copied


def _run_once_with_host_retry(runtime: Any, job_id: int) -> int:
    """Retry one sealed infrastructure failure without invoking the model."""

    from webarchiver.site_ai.workflow_runner import PublicationRetry

    retries = 0
    while True:
        try:
            runtime.runner.run_once(job_id)
            return retries
        except PublicationRetry as exc:
            if retries >= 1:
                setattr(exc, "host_validation_retry_count", retries)
                raise
            retries += 1


def _job(runtime: Any, job_id: int) -> dict[str, object] | None:
    try:
        with runtime.session_scope() as db:
            return runtime.console_service.job(db, job_id)
    except LookupError:
        return None


def _route_entries(runtime: Any, apex_id: int) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for url in TARGET_ENTRY_URLS:
        with runtime.execution.admissions.selection_scope() as selection:
            admission = selection.admit(apex_id)
            row: dict[str, object] = {
                "decision": admission.decision.value,
                "reason": admission.reason.value,
                "package_id": admission.package_id,
            }
            if admission.should_run:
                try:
                    result = runtime.execution.execute_admitted(
                        admission,
                        {
                            "url": url,
                            "entry_url": url,
                            "logical_entrypoint": "passive-url",
                            "subject_term": TARGET_SUBJECT,
                        },
                    )
                    row["status"] = "ok"
                    row["result"] = _bounded_value(result.value)
                except Exception as exc:
                    from webarchiver.site_ai.tools import model_safe_error_message

                    row["status"] = "failed"
                    row["error_kind"] = type(exc).__name__
                    row["message"] = model_safe_error_message(exc)
            rows.append(row)
    return rows


def _run_workflow(
    runtime: Any,
    apex_id: int,
    paths: RoundPaths,
    *,
    auto_accept: bool,
    instruction: str | None = None,
) -> dict[str, object]:
    with runtime.session_scope() as db:
        receipt = runtime.console_service.start_job(
            db,
            apex_domain_id=apex_id,
            operation="select",
            target_package_id=None,
            instruction=instruction,
        )
    job_id = int(receipt["job_id"])
    host_validation_retries = 0
    try:
        host_validation_retries = _run_once_with_host_retry(runtime, job_id)
    except Exception as exc:
        host_validation_retries = int(
            getattr(exc, "host_validation_retry_count", host_validation_retries)
        )
        observed = _job(runtime, job_id)
        failure: dict[str, object] = {
            "status": "failed",
            "job_id": job_id,
            "job": observed,
            "host_validation_retries": host_validation_retries,
            "failure_types": _failure_type_names(exc),
            "failure_diagnostics": _failure_diagnostics(exc),
        }
        invocation_trace = _failure_invocation_trace(exc)
        if invocation_trace:
            failure["invocation_trace"] = invocation_trace
        validation_feedback = getattr(exc, "validation_feedback", None)
        if isinstance(validation_feedback, str) and validation_feedback:
            failure["validation_feedback"] = validation_feedback
        if isinstance(observed, dict):
            digest = observed.get("candidate_digest")
            if isinstance(digest, str) and digest:
                try:
                    failure["candidate"] = _copy_candidate(
                        runtime,
                        job_id,
                        digest,
                        paths.report_dir / "candidate",
                    )
                except Exception as copy_error:
                    failure["candidate_copy_failure_type"] = type(copy_error).__name__
        if "candidate" not in failure:
            fallback = _copy_last_audited_candidate(
                runtime.runner.generator,
                paths.report_dir / "candidate",
            )
            if fallback is not None:
                failure["candidate"] = fallback
        revision_control = getattr(exc, "revision_control", None)
        if isinstance(revision_control, dict):
            failure["revision_control"] = revision_control
        setattr(exc, "site_ai_workflow_report", failure)
        raise
    observed = _job(runtime, job_id)
    if observed is None:
        refused: dict[str, object] = {
            "status": "refused",
            "job_id": job_id,
            "host_validation_retries": host_validation_retries,
        }
        fallback = _copy_last_audited_candidate(
            runtime.runner.generator,
            paths.report_dir / "candidate",
        )
        if fallback is not None:
            refused["candidate"] = fallback
        return refused
    if observed.get("state") != "awaiting_review":
        return {"status": "failed", "job_id": job_id, "job": observed}
    digest = str(observed["candidate_digest"])
    candidate = _copy_candidate(
        runtime,
        job_id,
        digest,
        paths.report_dir / "candidate",
    )
    result: dict[str, object] = {
        "status": "awaiting_review",
        "job_id": job_id,
        "job": observed,
        "candidate": candidate,
        "selection_metrics": getattr(runtime.runner.generator, "last_selection_metrics", None),
        "generation_metrics": getattr(runtime.runner.generator, "generation_metrics_history", []),
        "host_validation_retries": host_validation_retries,
    }
    if not auto_accept:
        return result

    runtime.runner.accept(
        job_id,
        expected_digest=digest,
        expected_review_epoch=int(observed["claim_epoch"]),
    )
    runtime.runner.run_once(job_id)
    after_publish = _job(runtime, job_id)
    result["after_publish"] = after_publish
    result["routes"] = _route_entries(runtime, apex_id)
    if after_publish is not None:
        runtime.runner.run_once(job_id)
    result["status"] = "activated"
    return result


def _run_replay_revision(
    runtime: Any,
    *,
    paths: RoundPaths,
    workflow: dict[str, object],
) -> dict[str, object]:
    """Human-style modify CAS followed by one real generator pass.

    The replay establishes an honest frozen review proof in this fresh round;
    only then is the fixed universal revision instruction sent to the real
    authoring adapter.  No acceptance or publication action is reachable here.
    """

    job_id = workflow.get("job_id")
    observed = _job(runtime, int(job_id)) if isinstance(job_id, int) else None
    if not isinstance(observed, dict) or observed.get("state") != "awaiting_review":
        raise RuntimeError("replay must reach awaiting_review before revision")
    digest = observed.get("candidate_digest")
    epoch = observed.get("claim_epoch")
    if not isinstance(digest, str) or not digest or not isinstance(epoch, int):
        raise RuntimeError("replay review proof is incomplete")

    before = _copy_candidate(
        runtime,
        int(job_id),
        digest,
        paths.report_dir / "candidate-before-review",
    )
    runtime.runner.modify(
        int(job_id),
        instruction=REVISION_INSTRUCTION,
        expected_digest=digest,
        expected_review_epoch=epoch,
    )
    host_validation_retries = 0
    try:
        host_validation_retries = _run_once_with_host_retry(runtime, int(job_id))
    except Exception as exc:
        host_validation_retries = int(
            getattr(exc, "host_validation_retry_count", host_validation_retries)
        )
        revised = _job(runtime, int(job_id))
        failure: dict[str, object] = {
            "status": "failed",
            "job_id": int(job_id),
            "job": revised,
            "host_validation_retries": host_validation_retries,
            "failure_types": _failure_type_names(exc),
            "failure_diagnostics": _failure_diagnostics(exc),
        }
        invocation_trace = _failure_invocation_trace(exc)
        if invocation_trace:
            failure["invocation_trace"] = invocation_trace
        validation_feedback = getattr(exc, "validation_feedback", None)
        if isinstance(validation_feedback, str) and validation_feedback:
            failure["validation_feedback"] = validation_feedback
        if isinstance(revised, dict):
            revised_digest = revised.get("candidate_digest")
            if isinstance(revised_digest, str) and revised_digest:
                try:
                    failure["candidate-after-review"] = _copy_candidate(
                        runtime,
                        int(job_id),
                        revised_digest,
                        paths.report_dir / "candidate-after-review",
                    )
                except Exception:
                    failure["candidate_copy_failure_type"] = "CandidateCopyError"
        if "candidate-after-review" not in failure:
            fallback = _copy_last_audited_candidate(
                runtime.runner.generator,
                paths.report_dir / "candidate-after-review",
            )
            if fallback is not None:
                failure["candidate-after-review"] = fallback
        revision_control = getattr(exc, "revision_control", None)
        if isinstance(revision_control, dict):
            failure["revision_control"] = revision_control
        result = {
            "status": "failed",
            "replay": workflow,
            "revision": failure,
            "candidate-before-review": before,
        }
        setattr(exc, "site_ai_workflow_report", result)
        raise

    revised = _job(runtime, int(job_id))
    result: dict[str, object] = {
        "status": "failed",
        "replay": workflow,
        "candidate-before-review": before,
        "job_id": int(job_id),
        "job": revised,
        "revision_instruction": REVISION_INSTRUCTION,
        "generation_metrics": getattr(runtime.runner.generator, "generation_metrics_history", []),
        "host_validation_retries": host_validation_retries,
    }
    if isinstance(revised, dict) and revised.get("state") == "awaiting_review":
        revised_digest = revised.get("candidate_digest")
        if isinstance(revised_digest, str) and revised_digest:
            result["candidate-after-review"] = _copy_candidate(
                runtime,
                int(job_id),
                revised_digest,
                paths.report_dir / "candidate-after-review",
            )
            result["status"] = "awaiting_review"
    if "candidate-after-review" not in result:
        fallback = _copy_last_audited_candidate(
            runtime.runner.generator,
            paths.report_dir / "candidate-after-review",
        )
        if fallback is not None:
            result["candidate-after-review"] = fallback
    return result


def run_round(
    *,
    round_name: str,
    mode: str,
    model: str,
    effort: str,
    timeout_seconds: int,
    tool_budget: int,
    total_token_budget: int,
    uncached_token_budget: int,
    auto_accept: bool,
    replay_rollout: Path | None = None,
    replay_base_rollout: Path | None = None,
    replay_candidate: Path | None = None,
    replay_candidate_digest: str | None = None,
    replay_delta_rollouts: Sequence[Path] | None = None,
    revise_after_replay: bool = False,
) -> dict[str, object]:
    if isinstance(replay_delta_rollouts, (str, bytes, Path)):
        raise TypeError("replay_delta_rollouts must be a sequence of paths")
    delta_rollouts = (
        ()
        if replay_delta_rollouts is None
        else tuple(Path(path) for path in replay_delta_rollouts)
    )
    if ROUND_RE.fullmatch(round_name) is None:
        raise ValueError("round must be lowercase alphanumeric with optional hyphens")
    if mode not in {"preflight", "run"}:
        raise ValueError("mode must be preflight or run")
    if replay_base_rollout is not None and replay_rollout is None:
        raise ValueError("replay_base_rollout requires replay_rollout")
    if replay_rollout is not None and replay_candidate is not None:
        raise ValueError("replay_rollout and replay_candidate are mutually exclusive")
    if replay_candidate is not None and not replay_candidate_digest:
        raise ValueError("replay_candidate requires replay_candidate_digest")
    if replay_candidate is None and replay_candidate_digest is not None:
        raise ValueError("replay_candidate_digest requires replay_candidate")
    if delta_rollouts and replay_rollout is None and replay_candidate is None:
        raise ValueError(
            "replay_delta_rollout requires --replay-candidate or --replay-rollout"
        )
    if replay_candidate_digest is not None and re.fullmatch(
        r"[0-9a-f]{64}", replay_candidate_digest
    ) is None:
        raise ValueError("replay_candidate_digest must be lowercase SHA-256")
    if replay_candidate is not None:
        candidate_source = replay_candidate.expanduser().absolute()
        allocated_report = (
            REPO_ROOT / ".artifacts" / "site-ai-real-generation" / round_name
        ).absolute()
        if candidate_source == allocated_report or candidate_source.is_relative_to(
            allocated_report
        ):
            raise ValueError("replay candidate cannot be inside its output round")
    replay_requested = replay_rollout is not None or replay_candidate is not None
    if revise_after_replay and not replay_requested:
        raise ValueError("revise_after_replay requires a replay source")
    if revise_after_replay and auto_accept:
        raise ValueError("revision replay cannot auto-accept")
    started = datetime.now(UTC)
    fixture = DatabaseFixture.allocate()
    paths = RoundPaths.allocate(round_name)
    report: dict[str, object] = {
        "profile": PROFILE,
        "round": round_name,
        "mode": "replay" if replay_requested else mode,
        "model": model,
        "reasoning_effort": effort,
        "started_at": started.isoformat(),
        "uses_real_llm": False,
        "status": "failed",
        "sections": {},
    }
    runtime: Any | None = None
    round_budget: _RoundBudgetGenerator | None = None
    try:
        report["sections"]["cgroup"] = _prepare_cgroup_root()
        fixture.provision()
        _configure_environment(
            fixture,
            paths,
            model=model,
            effort=effort,
            timeout_seconds=timeout_seconds,
            tool_budget=tool_budget,
            total_token_budget=total_token_budget,
            uncached_token_budget=uncached_token_budget,
        )
        report["sections"]["migration"] = _run_migrations()
        report["sections"]["candidate_reset"] = _reset_candidate_notes()
        report["sections"]["approved_knowledge"] = _approved_knowledge_preflight()
        apex_id = _seed_database(fixture)
        report["apex_id"] = apex_id
        report["sections"]["reference"] = _reference_preflight(paths)

        from webarchiver.site_ai.preflight import build_site_ai_agent_preflight
        from webarchiver.site_ai.runtime_composition import (
            build_production_site_ai_runtime,
        )

        report["sections"]["agent_preflight"] = build_site_ai_agent_preflight(
            fixture.data_url
        )
        runtime = build_production_site_ai_runtime()
        report["sections"]["runtime"] = {"status": "ready"}
        report["sections"]["network"] = _runtime_preflight(runtime, apex_id)
        baseline = _table_snapshot(runtime)
        report["database_before"] = baseline
        failures = [
            name
            for name, section in report["sections"].items()
            if isinstance(section, dict) and section.get("status") not in {"ready", "ok"}
        ]
        if failures:
            report["status"] = "not_ready"
            report["failed_sections"] = failures
            return report
        if mode == "preflight" and not replay_requested:
            report["status"] = "ready"
            return report

        if not replay_requested:
            report["uses_real_llm"] = True
            original_generator = runtime.runner.generator
            round_budget = _RoundBudgetGenerator(
                original_generator,
                wall_seconds=timeout_seconds,
                tool_calls=tool_budget,
                total_tokens=total_token_budget,
                uncached_tokens=uncached_token_budget,
            )
            runtime.runner.generator = round_budget
            try:
                workflow = _run_workflow(
                    runtime,
                    apex_id,
                    paths,
                    auto_accept=auto_accept,
                )
            finally:
                runtime.runner.generator = original_generator
        else:
            replay_tree, replay_sources = _load_replay_candidate(
                replay_rollout=replay_rollout,
                replay_base_rollout=replay_base_rollout,
                replay_candidate=replay_candidate,
                replay_candidate_digest=replay_candidate_digest,
                replay_delta_rollouts=delta_rollouts,
            )
            replay_audit = _audit_replay_tree(replay_tree, paths)
            replay_candidate = _copy_replay_tree(
                replay_tree,
                paths.report_dir / "replay-candidate",
            )
            report["replay"] = {
                **replay_sources,
                "candidate_digest": replay_tree.digest,
                "file_count": len(replay_tree.entries),
                "bytes": sum(len(entry.data) for entry in replay_tree.entries),
                "candidate": replay_candidate,
                "model_visible_leakage_audit": replay_audit,
            }
            original_generator = runtime.runner.generator
            if revise_after_replay:
                round_budget = _RoundBudgetGenerator(
                    original_generator,
                    wall_seconds=timeout_seconds,
                    tool_calls=tool_budget,
                    total_tokens=total_token_budget,
                    uncached_tokens=uncached_token_budget,
                )
            replay_generator: _ReplayGenerator = (
                _ReplayThenRealGenerator(replay_tree, round_budget)
                if revise_after_replay
                else _ReplayGenerator(replay_tree)
            )
            runtime.runner.generator = replay_generator
            if revise_after_replay:
                report["uses_real_llm"] = True
            try:
                workflow = _run_workflow(
                    runtime,
                    apex_id,
                    paths,
                    auto_accept=False if revise_after_replay else auto_accept,
                    instruction=(
                        REVISION_INSTRUCTION if revise_after_replay else None
                    ),
                )
                if (
                    revise_after_replay
                    and isinstance(replay_generator, _ReplayThenRealGenerator)
                    and replay_generator.real_generate_calls == 0
                ):
                    workflow = _run_replay_revision(
                        runtime,
                        paths=paths,
                        workflow=workflow,
                    )
                elif isinstance(replay_generator, _ReplayThenRealGenerator):
                    final_candidate = workflow.pop("candidate", None)
                    workflow["candidate-before-review"] = {
                        "digest": replay_tree.digest,
                        "file_count": len(replay_tree.entries),
                        "bytes": sum(len(entry.data) for entry in replay_tree.entries),
                    }
                    if final_candidate is not None:
                        workflow["candidate-after-review"] = final_candidate
                    workflow["replay_validation_revision"] = True
            finally:
                runtime.runner.generator = original_generator
        if round_budget is not None:
            report["round_budget"] = round_budget.snapshot()
        report["workflow"] = workflow
        after_counts = _table_snapshot(runtime)
        before_tables = set(baseline["tables"])
        new_tables = set(after_counts["tables"]) - before_tables
        report["database_after"] = _table_snapshot(runtime, samples=new_tables)
        report["new_tables"] = sorted(new_tables)
        report["status"] = (
            "complete"
            if workflow.get("status") in {"awaiting_review", "activated", "refused"}
            else "failed"
        )
        return report
    except Exception as exc:
        from webarchiver.site_ai.tools import model_safe_error_message

        report["status"] = "failed"
        report["error_kind"] = type(exc).__name__
        report["message"] = model_safe_error_message(exc, max_chars=1000)
        workflow_report = getattr(exc, "site_ai_workflow_report", None)
        if isinstance(workflow_report, dict):
            report["workflow"] = workflow_report
        failure_type = getattr(exc, "failure_type", None)
        if isinstance(failure_type, str) and failure_type.isidentifier():
            report["failure_type"] = failure_type
        failure_types = _failure_type_names(exc)
        if failure_types:
            report["failure_types"] = failure_types
            report["failure_diagnostics"] = _failure_diagnostics(exc)
        invocation_trace = _failure_invocation_trace(exc)
        if invocation_trace:
            report["invocation_trace"] = invocation_trace
        return report
    finally:
        if round_budget is not None:
            report["round_budget"] = round_budget.snapshot()
        report["finished_at"] = datetime.now(UTC).isoformat()
        report["elapsed_seconds"] = (
            datetime.now(UTC) - started
        ).total_seconds()
        _write_json(paths.report_dir / "report.json", report)
        if paths.agent_runs.exists():
            shutil.copytree(
                paths.agent_runs,
                paths.report_dir / "agent-runs",
                dirs_exist_ok=True,
            )
        runtime = None
        gc.collect()
        try:
            from webarchiver.db.session import engine

            engine.dispose()
        except Exception:
            pass
        fixture.cleanup()
        shutil.rmtree(paths.root, ignore_errors=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a fresh isolated real Site-AI Codex generation round."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--run", action="store_true")
    parser.add_argument("--round", default="r30")
    parser.add_argument("--model", default="gpt-5.6-luna")
    parser.add_argument("--effort", default="max")
    parser.add_argument("--timeout-seconds", type=int, default=2400)
    parser.add_argument("--tool-budget", type=int, default=160)
    parser.add_argument("--total-token-budget", type=int, default=12_000_000)
    parser.add_argument("--uncached-token-budget", type=int, default=1_000_000)
    parser.add_argument("--auto-accept", action="store_true")
    replay_source = parser.add_mutually_exclusive_group()
    replay_source.add_argument(
        "--replay-rollout",
        type=Path,
        help="replay one host-only Codex rollout without invoking an LLM",
    )
    parser.add_argument(
        "--replay-base-rollout",
        type=Path,
        help="apply --replay-rollout as a CAS delta over this host-only rollout",
    )
    replay_source.add_argument(
        "--replay-candidate",
        type=Path,
        help="replay one sealed host-only candidate directory without invoking an LLM",
    )
    parser.add_argument(
        "--replay-candidate-digest",
        help="required SHA-256 package digest for --replay-candidate",
    )
    parser.add_argument(
        "--replay-delta-rollout",
        dest="replay_delta_rollouts",
        action="append",
        type=Path,
        default=[],
        help=(
            "apply one successful draft-mutation rollout in order over the replay "
            "baseline; repeat for multiple CAS deltas"
        ),
    )
    parser.add_argument(
        "--revise-after-replay",
        action="store_true",
        help="after a host-only replay reaches review, run one real universal revision pass",
    )
    parser.add_argument("--compact", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = run_round(
        round_name=args.round,
        mode="run" if args.run else "preflight",
        model=args.model,
        effort=args.effort,
        timeout_seconds=args.timeout_seconds,
        tool_budget=args.tool_budget,
        total_token_budget=args.total_token_budget,
        uncached_token_budget=args.uncached_token_budget,
        auto_accept=args.auto_accept,
        replay_rollout=args.replay_rollout,
        replay_base_rollout=args.replay_base_rollout,
        replay_candidate=args.replay_candidate,
        replay_candidate_digest=args.replay_candidate_digest,
        replay_delta_rollouts=args.replay_delta_rollouts,
        revise_after_replay=args.revise_after_replay,
    )
    print(_json(report, pretty=not args.compact))
    return 0 if report["status"] in {"ready", "complete"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
