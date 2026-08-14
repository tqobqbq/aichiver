"""Clean child for the disposable production Site-AI qualification fixture.

The parent starts this file with ``python -I`` and passes one inherited Unix
socket.  Import time is deliberately stdlib-only.  Project and third-party
modules are loaded only after an authenticated hello has fixed the fixture
identity and the child has installed an isolated, explicit environment.

Nothing in this module is model-visible.  The child returns only bounded,
authenticated projections; candidate bytes, row values, response bodies,
database credentials, and exception strings never cross the control channel.
"""

from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import struct
import sys
import time
from typing import Any


_HEADER = struct.Struct("!Q")
_MAX_FRAME_BYTES = 64 * 1024 * 1024
_FIXTURE_NONCE_RE = re.compile(r"[0-9a-f]{16}\Z")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{32,128}\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_ROLE_RE = re.compile(r"wa_(?:owner|app|data|control)_[0-9a-f]{16}\Z")
_DATABASE_RE = re.compile(r"wa_acceptance_[0-9a-f]{16}\Z")
_TARGET_APEX = "www.pixiv.net"
_TARGET_SUBJECT = "マリア様がみてる"
_ENTRY_URLS = (
    "https://www.pixiv.net/tags/マリア様がみてる/novels",
    "https://www.pixiv.net/tags/マリア様がみてる/manga",
    "https://www.pixiv.net/tags/マリア様がみてる/illustrations",
)
_RUN_WALL_SECONDS = 120.0
_SLICE_WALL_SECONDS = 30.0
_CLEANUP_SECONDS = 30.0
_PLAN_PROBE_ATTEMPTS = 6
_PLAN_PROBES_PER_ENTRY = 2


class _GuardianError(RuntimeError):
    """The trusted fixture boundary could not be established."""


class _CandidateFailure(RuntimeError):
    """The admitted candidate failed before a semantic verdict existed."""


@dataclass(frozen=True, slots=True)
class _Names:
    database: str
    owner_role: str
    app_role: str
    data_role: str
    control_role: str

    @property
    def roles(self) -> tuple[str, str, str, str]:
        return (
            self.owner_role,
            self.app_role,
            self.data_role,
            self.control_role,
        )


@dataclass(frozen=True, slots=True)
class _Roots:
    external: Path
    project_state: Path
    scripts: Path
    package_store: Path
    agent_runs: Path
    invocations: Path
    artifacts: Path


@dataclass(slots=True)
class _RunState:
    fixture_nonce: str
    names: _Names
    roots: _Roots
    runtime_cgroup: Path
    project_root: Path
    resources_created: bool = False
    project_loaded: bool = False
    run_finished: bool = False
    dependencies: dict[str, Any] | None = None
    publication_before: tuple[object, object] | None = None
    publication_after: tuple[object, object] | None = None
    qualification: object | None = None
    readback: object | None = None
    business: object | None = None
    source_set_profile: str | None = None
    source_set_sha256: str | None = None


class _SignedChannel:
    def __init__(self, channel: socket.socket) -> None:
        self._channel = channel
        self._token: str | None = None
        self._key: bytes | None = None
        self._send_sequence = 0
        self._receive_sequence = 0

    def receive_hello(self) -> tuple[str, str]:
        frame = _receive_frame(self._channel)
        if type(frame) is not dict or set(frame) != {
            "op",
            "token",
            "session_key",
            "fixture_nonce",
        }:
            raise _GuardianError("guardian hello is invalid")
        token = frame.get("token")
        encoded_key = frame.get("session_key")
        fixture_nonce = frame.get("fixture_nonce")
        if (
            frame.get("op") != "hello"
            or type(token) is not str
            or _TOKEN_RE.fullmatch(token) is None
            or type(encoded_key) is not str
            or type(fixture_nonce) is not str
            or _FIXTURE_NONCE_RE.fullmatch(fixture_nonce) is None
        ):
            raise _GuardianError("guardian hello is invalid")
        try:
            key = base64.b64decode(encoded_key, validate=True)
        except (ValueError, TypeError):
            raise _GuardianError("guardian hello is invalid") from None
        if len(key) != 32:
            raise _GuardianError("guardian hello is invalid")
        self._token = token
        self._key = key
        return token, fixture_nonce

    def send(self, operation: str, payload: dict[str, object]) -> None:
        token, key = self._authority()
        self._send_sequence += 1
        body = {
            "op": operation,
            "seq": self._send_sequence,
            "token": token,
            "payload": payload,
        }
        raw = _canonical_json(body)
        frame = dict(body)
        frame["mac"] = hmac.new(key, raw, hashlib.sha256).hexdigest()
        _send_frame(self._channel, frame)

    def receive(self, expected_operation: str) -> dict[str, object]:
        token, key = self._authority()
        frame = _receive_frame(self._channel)
        if type(frame) is not dict or set(frame) != {
            "op",
            "seq",
            "token",
            "payload",
            "mac",
        }:
            raise _GuardianError("guardian frame is invalid")
        sequence = frame.get("seq")
        payload = frame.get("payload")
        mac = frame.get("mac")
        body = {name: frame[name] for name in ("op", "seq", "token", "payload")}
        raw = _canonical_json(body)
        if (
            frame.get("op") != expected_operation
            or type(sequence) is not int
            or sequence != self._receive_sequence + 1
            or frame.get("token") != token
            or type(payload) is not dict
            or type(mac) is not str
            or _SHA256_RE.fullmatch(mac) is None
            or not hmac.compare_digest(
                mac,
                hmac.new(key, raw, hashlib.sha256).hexdigest(),
            )
        ):
            raise _GuardianError("guardian frame is invalid")
        self._receive_sequence = sequence
        return payload

    def _authority(self) -> tuple[str, bytes]:
        if self._token is None or self._key is None:
            raise _GuardianError("guardian channel is unauthenticated")
        return self._token, self._key


def _names(fixture_nonce: str) -> _Names:
    names = _Names(
        database=f"wa_acceptance_{fixture_nonce}",
        owner_role=f"wa_owner_{fixture_nonce}",
        app_role=f"wa_app_{fixture_nonce}",
        data_role=f"wa_data_{fixture_nonce}",
        control_role=f"wa_control_{fixture_nonce}",
    )
    if _DATABASE_RE.fullmatch(names.database) is None or any(
        _ROLE_RE.fullmatch(role) is None for role in names.roles
    ):
        raise AssertionError("guardian database identity is invalid")
    return names


def _roots(project_root: Path, fixture_nonce: str) -> _Roots:
    external = Path(f"/tmp/webarchiver-disposable-acceptance-{fixture_nonce}")
    project_state = project_root / f".webarchiver-acceptance-{fixture_nonce}"
    return _Roots(
        external=external,
        project_state=project_state,
        scripts=project_state / "scripts",
        package_store=external / "package-store",
        agent_runs=external / "agent-runs",
        invocations=external / "invocations",
        artifacts=external / "artifacts",
    )


def _ready_payload(state: _RunState) -> dict[str, object]:
    return {
        "pid": os.getpid(),
        "start_time": _process_start_time(os.getpid()),
        "fixture_nonce": state.fixture_nonce,
        "database": state.names.database,
        "roles": list(state.names.roles),
        "external_root": os.fspath(state.roots.external),
        "project_state_root": os.fspath(state.roots.project_state),
    }


def _validate_parent_environment() -> tuple[Path, Path, str]:
    required = {
        "WEBARCHIVER_ACCEPTANCE_ADMIN_DATABASE_URL",
        "WEBARCHIVER_ACCEPTANCE_RUNTIME_CGROUP_ROOT",
        "WEBARCHIVER_ACCEPTANCE_PROJECT_ROOT",
    }
    values = {name: os.environ.get(name) for name in required}
    if any(type(value) is not str or not value for value in values.values()):
        raise _GuardianError("guardian environment is incomplete")
    project_requested = Path(values["WEBARCHIVER_ACCEPTANCE_PROJECT_ROOT"])
    cgroup_requested = Path(values["WEBARCHIVER_ACCEPTANCE_RUNTIME_CGROUP_ROOT"])
    try:
        project_root = project_requested.resolve(strict=True)
        runtime_cgroup = cgroup_requested.resolve(strict=True)
    except OSError:
        raise _GuardianError("guardian environment is invalid") from None
    if (
        project_root != project_requested
        or runtime_cgroup != cgroup_requested
        or not project_root.is_dir()
        or not runtime_cgroup.is_dir()
        or project_root.is_symlink()
        or runtime_cgroup.is_symlink()
        or Path(__file__).resolve().parents[3] != project_root
    ):
        raise _GuardianError("guardian environment is invalid")
    return (
        project_root,
        runtime_cgroup,
        str(values["WEBARCHIVER_ACCEPTANCE_ADMIN_DATABASE_URL"]),
    )


def _validate_run_payload(payload: dict[str, object]) -> tuple[dict[str, object], dict[str, object]]:
    if set(payload) != {"binding", "request"}:
        raise _GuardianError("guardian run request is invalid")
    binding = payload.get("binding")
    request = payload.get("request")
    if type(binding) is not dict or set(binding) != {
            "generation_report_sha256",
            "harness_sha256",
            "candidate_digest",
            "target_spec_sha256",
            "acceptance_contract_sha256",
            "acceptance_source_set_sha256",
        }:
        raise _GuardianError("guardian run binding is invalid")
    if any(
        type(value) is not str or _SHA256_RE.fullmatch(value) is None
        for value in binding.values()
    ):
        raise _GuardianError("guardian run binding is invalid")
    request_keys = {
        "apex_domain_id",
        "target_apex",
        "target_subject",
        "entry_urls",
        "qualification_plan_probe_attempts",
        "qualification_plan_probes_per_entry",
        "wall_seconds",
        "slice_wall_seconds",
        "cleanup_seconds",
        "candidate",
    }
    if type(request) is not dict or set(request) != request_keys:
        raise _GuardianError("guardian execution request is invalid")
    if (
        type(request.get("apex_domain_id")) is not int
        or int(request["apex_domain_id"]) <= 0
        or request.get("target_apex") != _TARGET_APEX
        or request.get("target_subject") != _TARGET_SUBJECT
        or request.get("entry_urls") != list(_ENTRY_URLS)
        or request.get("qualification_plan_probe_attempts") != _PLAN_PROBE_ATTEMPTS
        or request.get("qualification_plan_probes_per_entry")
        != _PLAN_PROBES_PER_ENTRY
        or request.get("wall_seconds") != _RUN_WALL_SECONDS
        or request.get("slice_wall_seconds") != _SLICE_WALL_SECONDS
        or request.get("cleanup_seconds") != _CLEANUP_SECONDS
    ):
        raise _GuardianError("guardian execution request is invalid")
    raw_entries = request.get("candidate")
    if type(raw_entries) is not list or not raw_entries:
        raise _GuardianError("guardian candidate is invalid")
    for entry in raw_entries:
        if type(entry) is not dict or set(entry) != {"path", "mode", "data"}:
            raise _GuardianError("guardian candidate is invalid")
        if (
            type(entry.get("path")) is not str
            or type(entry.get("mode")) is not int
            or type(entry.get("data")) is not str
        ):
            raise _GuardianError("guardian candidate is invalid")
        try:
            base64.b64decode(entry["data"], validate=True)
        except (TypeError, ValueError):
            raise _GuardianError("guardian candidate is invalid") from None
    return binding, request


def _configure_project_environment(
    *,
    state: _RunState,
    app_url: str,
    data_url: str,
    control_url: str,
) -> None:
    values = {
        "WEBARCHIVER_DATABASE_URL": app_url,
        "WEBARCHIVER_DATABASE_OWNER_ROLE": state.names.owner_role,
        "WEBARCHIVER_SITE_AI_DATA_DATABASE_URL": data_url,
        "WEBARCHIVER_SITE_AI_BACKEND_CONTROL_DATABASE_URL": control_url,
        "WEBARCHIVER_SITE_AI_PACKAGE_STORE_ROOT": os.fspath(state.roots.package_store),
        "WEBARCHIVER_SITE_AI_AGENT_RUN_ROOT": os.fspath(state.roots.agent_runs),
        "WEBARCHIVER_SITE_AI_INVOCATION_STATE_ROOT": os.fspath(state.roots.invocations),
        "WEBARCHIVER_SITE_AI_DELEGATED_CGROUP_ROOT": os.fspath(state.runtime_cgroup),
        "WEBARCHIVER_LOCAL_ARTIFACT_ROOT": os.fspath(state.roots.artifacts),
        "WEBARCHIVER_SCRIPTS_ROOT": os.fspath(state.roots.scripts),
        "WEBARCHIVER_PROXY_POOL_ENABLED": "true",
        "WEBARCHIVER_TLDEXTRACT_OFFLINE": "true",
        "WEBARCHIVER_LOCAL_READINESS_MODE": "true",
        "WEBARCHIVER_SITE_AI_VALIDATION_WALL_SECONDS": str(_RUN_WALL_SECONDS),
        "WEBARCHIVER_SITE_AI_INVOCATION_CLEANUP_SECONDS": str(_CLEANUP_SECONDS),
    }
    for name, value in values.items():
        os.environ[name] = value
    for name in tuple(os.environ):
        folded = name.casefold()
        if folded.startswith("codex") or "model" in folded or "prompt" in folded:
            os.environ.pop(name, None)
    source_root = state.project_root / "src"
    if not source_root.is_dir():
        raise _GuardianError("guardian project source is unavailable")
    sys.path.insert(0, os.fspath(source_root))
    os.chdir(state.project_root)
    state.project_loaded = True


def _create_database_resources(
    *,
    state: _RunState,
    admin_url: str,
) -> tuple[str, str, str]:
    from psycopg import connect, sql
    from sqlalchemy.engine import make_url

    state.roots.external.mkdir(mode=0o700)
    state.roots.project_state.mkdir(mode=0o700)
    state.resources_created = True
    for root in (
        state.roots.package_store,
        state.roots.agent_runs,
        state.roots.invocations,
        state.roots.artifacts,
        state.roots.scripts,
    ):
        root.mkdir(mode=0o700, parents=True)

    parsed = make_url(admin_url)
    if parsed.get_backend_name() != "postgresql" or not parsed.database:
        raise _GuardianError("guardian admin database is invalid")
    passwords = {role: secrets.token_urlsafe(32) for role in state.names.roles}
    admin_conninfo = parsed.set(drivername="postgresql").render_as_string(
        hide_password=False
    )
    with connect(admin_conninfo, autocommit=True) as connection:
        with connection.cursor() as cursor:
            existing = cursor.execute(
                "SELECT datname FROM pg_database WHERE datname = %s",
                (state.names.database,),
            ).fetchone()
            role_rows = cursor.execute(
                "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)",
                (list(state.names.roles),),
            ).fetchall()
            if existing is not None or role_rows:
                raise _GuardianError("guardian database identity already exists")
            cursor.execute(
                sql.SQL(
                    "CREATE ROLE {} NOLOGIN NOSUPERUSER NOCREATEDB "
                    "NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                ).format(sql.Identifier(state.names.owner_role))
            )
            for role in (
                state.names.app_role,
                state.names.data_role,
                state.names.control_role,
            ):
                cursor.execute(
                    sql.SQL(
                        "CREATE ROLE {} LOGIN PASSWORD %s NOINHERIT "
                        "NOSUPERUSER NOCREATEDB NOCREATEROLE "
                        "NOREPLICATION NOBYPASSRLS"
                    ).format(sql.Identifier(role)),
                    (passwords[role],),
                )
            for role in (state.names.app_role, state.names.data_role):
                cursor.execute(
                    sql.SQL("GRANT {} TO {}").format(
                        sql.Identifier(state.names.owner_role),
                        sql.Identifier(role),
                    )
                )
            cursor.execute(
                sql.SQL("GRANT pg_monitor, pg_signal_backend TO {}").format(
                    sql.Identifier(state.names.control_role)
                )
            )
            cursor.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier(state.names.database),
                    sql.Identifier(state.names.owner_role),
                )
            )
            cursor.execute(
                sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(
                    sql.Identifier(state.names.database)
                )
            )
            cursor.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}, {}").format(
                    sql.Identifier(state.names.database),
                    sql.Identifier(state.names.app_role),
                    sql.Identifier(state.names.data_role),
                    sql.Identifier(state.names.control_role),
                )
            )

    def role_url(role: str) -> str:
        return parsed.set(
            drivername="postgresql+psycopg",
            username=role,
            password=passwords[role],
            database=state.names.database,
        ).render_as_string(hide_password=False)

    app_url = role_url(state.names.app_role)
    data_url = role_url(state.names.data_role)
    control_url = role_url(state.names.control_role)
    database_admin = parsed.set(
        drivername="postgresql",
        database=state.names.database,
    ).render_as_string(hide_password=False)
    with connect(database_admin, autocommit=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                sql.SQL("ALTER SCHEMA public OWNER TO {}").format(
                    sql.Identifier(state.names.owner_role)
                )
            )
            cursor.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")

    control_conninfo = make_url(control_url).set(
        drivername="postgresql"
    ).render_as_string(hide_password=False)
    with connect(control_conninfo, autocommit=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                sql.SQL("CREATE SCHEMA webarchiver_control AUTHORIZATION {}").format(
                    sql.Identifier(state.names.control_role)
                )
            )
            cursor.execute("REVOKE ALL ON SCHEMA webarchiver_control FROM PUBLIC")
    return app_url, data_url, control_url


def _run_migrations(state: _RunState) -> None:
    from alembic import command
    from alembic.config import Config

    configuration = Config(os.fspath(state.project_root / "alembic.ini"))
    command.upgrade(configuration, "head")


def _materialize_default_package(state: _RunState) -> None:
    from webarchiver.site_ai.package_tree import PackageTree

    source = state.project_root / "scripts" / "site_packages" / "0"
    destination = state.roots.scripts / "site_packages" / "0"
    tree = PackageTree.capture(source)
    destination.mkdir(mode=0o700, parents=True)
    for entry in tree.entries:
        path = destination / entry.path
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_bytes(entry.data)
        os.chmod(path, entry.mode)
    PackageTree.capture(destination).require_digest(tree.digest)


def _seed_database() -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from webarchiver.db.bootstrap import bootstrap_database
    from webarchiver.db.enums import ProxyHealth
    from webarchiver.db.model_site_ai import ProxyEndpoint
    from webarchiver.settings import get_settings

    settings = get_settings()
    engine = create_engine(settings.database_url, future=True)
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql(
                f'SET ROLE "{settings.database_owner_role}"'
            )
            with Session(bind=connection, autoflush=False) as database:
                bootstrap_database(database)
                database.add(
                    ProxyEndpoint(
                        proxy_url="http://127.0.0.1:20171",
                        label="anonymous-pool-entry",
                        health=ProxyHealth.UNKNOWN,
                        enabled=True,
                        is_deleted=False,
                    )
                )
                database.commit()
    finally:
        engine.dispose(close=True)


def _capture_source_set(state: _RunState, binding: dict[str, object]) -> None:
    from webarchiver.site_ai.acceptance_source_set import (
        capture_acceptance_source_set,
        require_acceptance_source_set,
    )

    expected = binding.get("acceptance_source_set_sha256")
    if type(expected) is not str or _SHA256_RE.fullmatch(expected) is None:
        raise _GuardianError("guardian source-set binding is unavailable")
    snapshot = require_acceptance_source_set(expected)
    independently_observed = capture_acceptance_source_set()
    if (
        independently_observed != snapshot
        or snapshot.sha256 != expected
        or type(snapshot.profile) is not str
        or not snapshot.profile
    ):
        raise _GuardianError("guardian source-set binding changed")
    state.source_set_profile = snapshot.profile
    state.source_set_sha256 = snapshot.sha256


def _build_candidate(request: dict[str, object]) -> object:
    from webarchiver.site_ai.package_tree import PackageTree, PackageTreeEntry

    entries = []
    for raw in request["candidate"]:
        assert type(raw) is dict
        entries.append(
            PackageTreeEntry(
                path=str(raw["path"]),
                mode=int(raw["mode"]),
                data=base64.b64decode(str(raw["data"]), validate=True),
            )
        )
    return PackageTree.from_entries(entries)


def _seed_entry_urls(dependencies: dict[str, Any]) -> int:
    from sqlalchemy import select
    from webarchiver.db.model_site_ai import ApexDomain
    from webarchiver.route_packages.execution_context import bind_execution_scope
    from webarchiver.storage.shared import get_or_create_url

    execution = dependencies["execution"]
    factory = dependencies["session_factory"]
    with execution.execution_scope() as scope:
        if not scope.can_execute:
            raise _GuardianError("guardian execution gate is unavailable")
        with bind_execution_scope(scope):
            with factory(execution_scope=scope) as database:
                for url in _ENTRY_URLS:
                    get_or_create_url(database, url)
                database.commit()
                apex_rows = tuple(
                    database.execute(
                        select(ApexDomain).where(
                            ApexDomain.apex_hostname == _TARGET_APEX,
                            ApexDomain.is_deleted.is_(False),
                        )
                    ).scalars()
                )
                if len(apex_rows) != 1:
                    raise _GuardianError("guardian target apex is unavailable")
                apex_id = apex_rows[0].id
                scope.assert_active()
    if type(apex_id) is not int or apex_id <= 0:
        raise _GuardianError("guardian target apex is invalid")
    return apex_id


def _publication_inventory(dependencies: dict[str, Any]) -> tuple[object, object]:
    repository = dependencies["repository"]
    layout = dependencies["layout"]
    accepted = repository.accepted_refs()
    pointers: list[tuple[str, int, str]] = []
    for path in sorted(layout.pointers.iterdir(), key=lambda value: value.name):
        metadata = path.lstat()
        if not stat.S_ISREG(metadata.st_mode):
            raise _GuardianError("guardian runtime pointer inventory is invalid")
        payload = path.read_bytes()
        second = path.lstat()
        if (metadata.st_dev, metadata.st_ino, metadata.st_size) != (
            second.st_dev,
            second.st_ino,
            second.st_size,
        ):
            raise _GuardianError("guardian runtime pointer inventory changed")
        pointers.append((path.name, len(payload), hashlib.sha256(payload).hexdigest()))
    return accepted, tuple(pointers)


def _schedule_plans(
    _checkpoint: str,
    identities: tuple[tuple[int, str, int], ...],
) -> tuple[tuple[int, str, int], ...]:
    if len(identities) < len(_ENTRY_URLS):
        return ()
    return tuple(identities[: len(_ENTRY_URLS)])


def _execute_validation(
    *,
    state: _RunState,
    binding: dict[str, object],
    request: dict[str, object],
) -> dict[str, object]:
    from webarchiver.site_ai.candidate_store import CandidateScope
    from webarchiver.site_ai.host_validation_qualification import (
        ProductionQualificationController,
        QualificationPlanProbeEvidence,
    )
    from webarchiver.site_ai.lifecycle_contract import validate_package_contract
    from webarchiver.site_ai.lifecycle_executor import validate_lifecycle
    from webarchiver.site_ai.production_trial_readback import (
        ProductionTrialReadbackProof,
        prove_production_trial_readback,
        revoke_production_trial_readback_proof,
    )
    from webarchiver.site_ai.production_acceptance_oracle import (
        ProductionPixivBusinessProof,
        consume_production_pixiv_business_proof,
        evaluate_production_pixiv_business,
        prove_production_artifact_readbacks,
        revoke_production_artifact_readbacks,
        revoke_production_pixiv_business_proof,
    )
    from webarchiver.site_ai.disposable_acceptance import AcceptanceObservation

    dependencies = state.dependencies
    if dependencies is None:
        raise _GuardianError("guardian runtime dependencies are unavailable")
    candidate = _build_candidate(request)
    if (
        candidate.digest != binding["candidate_digest"]
        or candidate.digest != str(binding["candidate_digest"])
    ):
        raise _GuardianError("guardian candidate binding changed")
    candidates = dependencies["candidates"]
    scope = CandidateScope(job_id=1, claim_epoch=1)
    candidates.create_workspace(scope, package_id=0, source=candidate)
    seal = candidates.freeze(scope)
    sealed_tree = candidates.tree(seal)
    if seal.digest != candidate.digest or sealed_tree.digest != candidate.digest:
        raise _GuardianError("guardian candidate snapshot changed")
    snapshot_root = candidates.snapshot_path(seal)
    contract = validate_package_contract(
        snapshot_root,
        global_limits=dependencies["global_limits"](),
    )
    if contract.digest != candidate.digest:
        raise _GuardianError("guardian candidate contract changed")

    apex_id = _seed_entry_urls(dependencies)
    holder: dict[str, object] = {}

    def observe(transaction: object, invocation: object, qualification: object) -> None:
        if type(qualification) is not QualificationPlanProbeEvidence:
            raise _GuardianError("guardian qualification evidence is invalid")
        readback = prove_production_trial_readback(
            transaction,
            qualification.trial_result,
            expected_owner_role=state.names.owner_role,
        )
        if type(readback) is not ProductionTrialReadbackProof:
            revoke_production_trial_readback_proof(readback)
            raise _GuardianError("guardian readback evidence is invalid")
        try:
            artifacts = prove_production_artifact_readbacks(
                transaction,
                qualification.helper_effect_ledger,
            )
        except BaseException:
            revoke_production_trial_readback_proof(readback)
            raise
        holder["qualification"] = qualification
        holder["readback"] = readback
        holder["artifacts"] = artifacts

    controller = ProductionQualificationController(
        expected_candidate_digest=contract.digest,
        expected_apex_domain_id=apex_id,
        expected_entry_urls=_ENTRY_URLS,
        plan_scheduler=_schedule_plans,
        evidence_observer=observe,
        slice_wall_seconds=_SLICE_WALL_SECONDS,
    )
    execution = dependencies["execution"]
    try:
        validate_lifecycle(
            contract,
            source=snapshot_root,
            apex_domain_id=apex_id,
            gate_backend=execution.gate_backend,
            quarantine=execution.quarantine,
            fence_check=lambda _transaction, _lease, _contract: None,
            transaction_scope=execution.validation_transaction_scope,
            context_factory=execution.context_factory,
            supervisor=execution.supervisor,
            gate_timeout=_SLICE_WALL_SECONDS,
            required_target_urls=_ENTRY_URLS,
            pass_controller=controller,
        )
        qualification = controller.claim_proof()
        if qualification is not holder.get("qualification"):
            raise _GuardianError("guardian qualification proof changed")
        readback = holder.get("readback")
        if type(readback) is not ProductionTrialReadbackProof:
            raise _GuardianError("guardian readback proof is unavailable")
        artifacts = holder.get("artifacts")
        if type(artifacts) is not tuple:
            raise _GuardianError("guardian artifact proofs are unavailable")
        business = evaluate_production_pixiv_business(
            qualification=qualification,
            readback=readback,
            artifacts=artifacts,
            subject=_TARGET_SUBJECT,
        )
        if type(business) is not ProductionPixivBusinessProof:
            raise _GuardianError("guardian semantic proof is invalid")
        oracle_digest = business.snapshot_sha256
        if type(oracle_digest) is not str or _SHA256_RE.fullmatch(
            oracle_digest
        ) is None:
            raise _GuardianError("guardian semantic proof is invalid")
        observation_value = consume_production_pixiv_business_proof(
            business,
            qualification=qualification,
            readback=readback,
        )
        if type(observation_value) is not AcceptanceObservation:
            raise _GuardianError("guardian semantic observation is invalid")
        observation = _observation_document(observation_value)
    except BaseException:
        revoke_production_trial_readback_proof(holder.get("readback"))
        revoke_production_artifact_readbacks(holder.get("artifacts"))
        revoke_production_pixiv_business_proof(locals().get("business"))
        raise
    finally:
        # All three revokers are intentionally idempotent.  Successful
        # evaluator/observation consumption has already burned the authority;
        # failure paths cannot leave a live same-transaction proof behind.
        revoke_production_trial_readback_proof(holder.get("readback"))
        revoke_production_artifact_readbacks(holder.get("artifacts"))
        revoke_production_pixiv_business_proof(locals().get("business"))

    state.qualification = qualification
    state.readback = readback
    state.business = business
    return {
        "status": "ok",
        "classification": "qualified",
        "observation": observation,
        "proof": {
            "oracle_sha256": oracle_digest,
            "acceptance_source_set_profile": state.source_set_profile,
            "acceptance_source_set_sha256": state.source_set_sha256,
        },
    }


def _observation_document(observation: object) -> dict[str, object]:
    return {
        "production_runtime": observation.production_runtime,
        "targets_exercised": observation.targets_exercised,
        "qualification_plan_probe_attempts": (
            observation.qualification_plan_probe_attempts
        ),
        "successful_qualification_plan_probe_attempts": (
            observation.successful_qualification_plan_probe_attempts
        ),
        "durable_content": observation.durable_content,
        "fetch_time": observation.fetch_time,
        "invocations": observation.invocations,
        "budget_exhausted": observation.budget_exhausted,
        "budget_exhausted_reason": observation.budget_exhausted_reason,
        "new_table_count": observation.new_table_count,
        "saved_row_count": observation.saved_row_count,
        "artifact_count": observation.artifact_count,
        "capture_count": observation.capture_count,
        "crawl_plan_count": observation.crawl_plan_count,
    }


def _run(
    *,
    state: _RunState,
    admin_url: str,
    payload: dict[str, object],
) -> dict[str, object]:
    if state.run_finished:
        raise _GuardianError("guardian run is one-shot")
    binding, request = _validate_run_payload(payload)
    try:
        app_url, data_url, control_url = _create_database_resources(
            state=state,
            admin_url=admin_url,
        )
        _configure_project_environment(
            state=state,
            app_url=app_url,
            data_url=data_url,
            control_url=control_url,
        )
        _capture_source_set(state, binding)
        _materialize_default_package(state)
        _run_migrations(state)
        _seed_database()
        from webarchiver.site_ai.runtime_dependencies import (
            build_production_runtime_dependencies,
        )

        state.dependencies = build_production_runtime_dependencies()
        state.publication_before = _publication_inventory(state.dependencies)
        result = _execute_validation(
            state=state,
            binding=binding,
            request=request,
        )
        state.publication_after = _publication_inventory(state.dependencies)
        if state.publication_after != state.publication_before:
            raise _GuardianError("guardian publication inventory changed")
        return result
    except _CandidateFailure:
        return {
            "status": "ok",
            "classification": "candidate_failure",
            "observation": None,
            "proof": None,
        }
    except BaseException:
        return {
            "status": "platform_failure",
            "classification": None,
            "observation": None,
            "proof": None,
        }
    finally:
        state.run_finished = True


def _dispose_project_engines(state: _RunState) -> None:
    if not state.project_loaded:
        return
    try:
        from webarchiver.db.session import engine

        engine.dispose(close=True)
    except BaseException:
        raise _GuardianError("guardian database engine did not dispose") from None


def _drop_database_resources(
    *,
    state: _RunState,
    admin_url: str,
) -> tuple[bool, bool, int]:
    from psycopg import connect, sql
    from sqlalchemy.engine import make_url

    parsed = make_url(admin_url)
    conninfo = parsed.set(drivername="postgresql").render_as_string(
        hide_password=False
    )
    with connect(conninfo, autocommit=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (state.names.database,),
            )
            cursor.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                    sql.Identifier(state.names.database)
                )
            )
            cursor.execute(
                sql.SQL("REVOKE {} FROM {}, {}").format(
                    sql.Identifier(state.names.owner_role),
                    sql.Identifier(state.names.app_role),
                    sql.Identifier(state.names.data_role),
                )
            )
            cursor.execute(
                sql.SQL("REVOKE pg_monitor, pg_signal_backend FROM {}").format(
                    sql.Identifier(state.names.control_role)
                )
            )
            for role in (
                state.names.app_role,
                state.names.data_role,
                state.names.control_role,
                state.names.owner_role,
            ):
                cursor.execute(
                    sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role))
                )
            database_absent = cursor.execute(
                "SELECT NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = %s)",
                (state.names.database,),
            ).fetchone()
            role_count = cursor.execute(
                "SELECT count(*) FROM pg_roles WHERE rolname = ANY(%s)",
                (list(state.names.roles),),
            ).fetchone()
    return (
        database_absent == (True,),
        role_count == (0,),
        4 if role_count == (0,) else 0,
    )


def _safe_remove_tree(path: Path, *, expected_parent: Path) -> bool:
    if not path.exists():
        return True
    try:
        parent = expected_parent.resolve(strict=True)
        if path.parent.resolve(strict=True) != parent or path.is_symlink():
            return False
        metadata = path.lstat()
        if not stat.S_ISDIR(metadata.st_mode):
            return False
        _assert_no_symlinks(path)
        shutil.rmtree(path)
        return not path.exists()
    except OSError:
        return False


def _assert_no_symlinks(root: Path) -> None:
    pending = [root]
    while pending:
        directory = pending.pop()
        for entry in os.scandir(directory):
            metadata = entry.stat(follow_symlinks=False)
            if stat.S_ISLNK(metadata.st_mode):
                raise OSError("guardian root contains a symbolic link")
            if stat.S_ISDIR(metadata.st_mode):
                pending.append(Path(entry.path))


def _runtime_cgroup_empty(root: Path) -> bool:
    try:
        directories = [root]
        directories.extend(
            path for path in root.rglob("*") if path.is_dir()
        )
        for path in sorted(directories, key=lambda value: len(value.parts), reverse=True):
            values = dict(
                line.split(maxsplit=1)
                for line in (path / "cgroup.events").read_text(
                    encoding="ascii"
                ).splitlines()
            )
            if values.get("populated") != "0":
                return False
            if path != root:
                path.rmdir()
        return not any(item.is_dir() for item in root.iterdir())
    except (OSError, ValueError):
        return False


def _cleanup(
    *,
    state: _RunState,
    admin_url: str,
) -> dict[str, object]:
    publication_unchanged = False
    try:
        if state.dependencies is not None:
            state.publication_after = _publication_inventory(state.dependencies)
            publication_unchanged = (
                state.publication_before is not None
                and state.publication_after == state.publication_before
            )
        else:
            publication_unchanged = state.business is None
    except BaseException:
        publication_unchanged = False

    engine_disposed = True
    try:
        _dispose_project_engines(state)
    except BaseException:
        engine_disposed = False

    database_absent = not state.resources_created
    roles_absent = not state.resources_created
    verified_role_count = 4 if not state.resources_created else 0
    if state.resources_created:
        try:
            database_absent, roles_absent, verified_role_count = (
                _drop_database_resources(state=state, admin_url=admin_url)
            )
        except BaseException:
            database_absent = False
            roles_absent = False
            verified_role_count = 0

    external_absent = _safe_remove_tree(
        state.roots.external,
        expected_parent=Path("/tmp"),
    )
    project_absent = _safe_remove_tree(
        state.roots.project_state,
        expected_parent=state.project_root,
    )
    cgroup_empty = _runtime_cgroup_empty(state.runtime_cgroup)
    roots_absent = external_absent and project_absent
    cleanup = {
        "database_absent": bool(database_absent and engine_disposed),
        "roles_absent": roles_absent,
        "verified_role_count": verified_role_count,
        "candidate_absent": roots_absent,
        "release_absent": roots_absent,
        "runtime_root_absent": roots_absent,
        "invocation_root_absent": roots_absent,
        "artifact_root_absent": roots_absent,
        "cgroup_empty": cgroup_empty,
        "processes_absent": cgroup_empty,
        "sockets_absent": roots_absent,
        "accepted_ref_unchanged": publication_unchanged,
        "runtime_pointer_unchanged": publication_unchanged,
    }
    ready = bool(
        cleanup["database_absent"]
        and cleanup["roles_absent"]
        and cleanup["verified_role_count"] == 4
        and all(
            cleanup[name]
            for name in (
                "candidate_absent",
                "release_absent",
                "runtime_root_absent",
                "invocation_root_absent",
                "artifact_root_absent",
                "cgroup_empty",
                "processes_absent",
                "sockets_absent",
                "accepted_ref_unchanged",
                "runtime_pointer_unchanged",
            )
        )
    )
    return {
        "status": "ok" if ready else "cleanup_failure",
        "cleanup": cleanup,
        "acceptance_source_set_profile": state.source_set_profile,
        "acceptance_source_set_sha256": state.source_set_sha256,
    }


def _main(control_fd: int) -> int:
    if type(control_fd) is not int or control_fd < 3:
        raise _GuardianError("guardian control descriptor is invalid")
    channel_socket = socket.socket(fileno=control_fd)
    protocol = _SignedChannel(channel_socket)
    project_root, runtime_cgroup, admin_url = _validate_parent_environment()
    _token, fixture_nonce = protocol.receive_hello()
    state = _RunState(
        fixture_nonce=fixture_nonce,
        names=_names(fixture_nonce),
        roots=_roots(project_root, fixture_nonce),
        runtime_cgroup=runtime_cgroup,
        project_root=project_root,
    )
    protocol.send("ready", _ready_payload(state))
    run_payload = protocol.receive("run")
    protocol.send(
        "run_result",
        _run(state=state, admin_url=admin_url, payload=run_payload),
    )
    cleanup_payload = protocol.receive("cleanup")
    if cleanup_payload:
        raise _GuardianError("guardian cleanup request is invalid")
    cleanup_result = _cleanup(state=state, admin_url=admin_url)
    protocol.send("cleanup_result", cleanup_result)
    channel_socket.close()
    return 0 if cleanup_result["status"] == "ok" else 1


def _process_start_time(pid: int) -> str:
    text = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    _head, separator, tail = text.rpartition(") ")
    fields = tail.split()
    if not separator or len(fields) < 20:
        raise _GuardianError("guardian process identity is unavailable")
    return fields[19]


def _canonical_json(value: object) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError):
        raise _GuardianError("guardian frame is not canonical") from None


def _send_frame(channel: socket.socket, value: object) -> None:
    payload = _canonical_json(value)
    if len(payload) > _MAX_FRAME_BYTES:
        raise _GuardianError("guardian frame is too large")
    channel.sendall(_HEADER.pack(len(payload)) + payload)


def _receive_frame(channel: socket.socket) -> object:
    header = _receive_exact(channel, _HEADER.size)
    (size,) = _HEADER.unpack(header)
    if size > _MAX_FRAME_BYTES:
        raise _GuardianError("guardian frame is too large")
    payload = _receive_exact(channel, size)
    try:
        return json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise _GuardianError("guardian frame is invalid") from None


def _receive_exact(channel: socket.socket, size: int) -> bytes:
    if type(size) is not int or size < 0:
        raise _GuardianError("guardian frame length is invalid")
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = channel.recv(remaining)
        if not chunk:
            raise EOFError("guardian channel closed")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--control-fd", type=int, required=True)
    return parser.parse_args()


if __name__ == "__main__":
    try:
        raise SystemExit(_main(_parse_args().control_fd))
    except BaseException:
        raise SystemExit(125) from None
