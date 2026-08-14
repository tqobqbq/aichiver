"""Parent-side guardian for the disposable production acceptance fixture.

Only a small authenticated control channel crosses from the clean guardian
process.  Candidate bytes never execute in this process, and the guardian's
runtime cgroup, database identities and filesystem roots are unique per run.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import struct
import subprocess
import sys
from threading import Thread, current_thread
import time
from typing import Any
from uuid import uuid4

from webarchiver.site_ai.disposable_acceptance import (
    ACCEPTANCE_WALL_SECONDS,
    CLEANUP_SECONDS,
    AcceptanceCleanup,
    AcceptanceExecutionRequest,
    AcceptanceObservation,
    DisposableAcceptanceUnavailable,
    _ProductionQualificationBinding,
)
from webarchiver.site_ai.acceptance_source_snapshot import (
    AcceptanceSourceSnapshot,
    cleanup_acceptance_source_snapshot,
    create_acceptance_source_snapshot,
    require_acceptance_source_snapshot,
)
from webarchiver.settings import get_settings


_HEADER = struct.Struct("!Q")
_CGROUP_NAME_RE = re.compile(r"acceptance-[0-9a-f]{32}\Z")
_ROLE_SUFFIX_RE = re.compile(r"[0-9a-f]{16}\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_MAX_FRAME_BYTES = 64 * 1024 * 1024
_READY_SECONDS = 10.0
# Keep production admission closed until binary authority and independent
# parent-side database/root cleanup are both bound into the evidence schema.
_PRODUCTION_FIXTURE_READY = False
_OBSERVATION_KEYS = frozenset(
    {
        "production_runtime",
        "targets_exercised",
        "qualification_plan_probe_attempts",
        "successful_qualification_plan_probe_attempts",
        "durable_content",
        "fetch_time",
        "invocations",
        "budget_exhausted",
        "budget_exhausted_reason",
        "new_table_count",
        "saved_row_count",
        "artifact_count",
        "capture_count",
        "crawl_plan_count",
    }
)
_RUN_RESULT_KEYS = frozenset(
    {"status", "classification", "observation", "proof"}
)
_RUN_PROOF_KEYS = frozenset(
    {
        "oracle_sha256",
        "acceptance_source_set_profile",
        "acceptance_source_set_sha256",
    }
)
_CLEANUP_RESULT_KEYS = frozenset(
    {
        "status",
        "cleanup",
        "acceptance_source_set_profile",
        "acceptance_source_set_sha256",
    }
)
_CLEANUP_KEYS = frozenset(
    {
        "database_absent",
        "roles_absent",
        "verified_role_count",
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
    }
)


@dataclass(frozen=True, slots=True)
class _GuardianBusinessProof:
    request: AcceptanceExecutionRequest
    binding: _ProductionQualificationBinding
    observation: AcceptanceObservation | None
    classification: str
    fixture_nonce: str
    pid: int
    start_time: str
    response_sha256: str
    response_mac: str
    sequence: int
    owner_pid: int
    owner_thread: Thread

    def __post_init__(self) -> None:
        if (
            type(self.request) is not AcceptanceExecutionRequest
            or type(self.binding) is not _ProductionQualificationBinding
            or (
                self.observation is not None
                and type(self.observation) is not AcceptanceObservation
            )
            or self.classification
            not in {"qualified", "candidate_not_qualified", "candidate_failure"}
            or self.request.candidate.digest != self.binding.candidate_digest
            or (
                self.classification == "candidate_failure"
                and self.observation is not None
            )
            or (
                self.classification != "candidate_failure"
                and self.observation is None
            )
            or _ROLE_SUFFIX_RE.fullmatch(self.fixture_nonce) is None
            or self.pid <= 1
            or type(self.start_time) is not str
            or not self.start_time.isdecimal()
            or _SHA256_RE.fullmatch(self.response_sha256) is None
            or _SHA256_RE.fullmatch(self.response_mac) is None
            or self.sequence <= 0
            or self.owner_pid != os.getpid()
            or self.owner_thread is not current_thread()
        ):
            raise ValueError("guardian business proof is unavailable")


@dataclass(frozen=True, slots=True)
class _GuardianOracleProof:
    request: AcceptanceExecutionRequest
    binding: _ProductionQualificationBinding
    observation: AcceptanceObservation | None
    classification: str
    fixture_nonce: str
    oracle_sha256: str | None
    acceptance_source_set_profile: str | None
    acceptance_source_set_sha256: str | None
    pid: int
    start_time: str
    response_sha256: str
    response_mac: str
    sequence: int
    owner_pid: int
    owner_thread: Thread

    def __post_init__(self) -> None:
        qualified = self.classification == "qualified"
        if (
            type(self.request) is not AcceptanceExecutionRequest
            or type(self.binding) is not _ProductionQualificationBinding
            or (
                self.observation is not None
                and type(self.observation) is not AcceptanceObservation
            )
            or self.classification
            not in {"qualified", "candidate_not_qualified", "candidate_failure"}
            or self.request.candidate.digest != self.binding.candidate_digest
            or (
                self.classification == "candidate_failure"
                and self.observation is not None
            )
            or (
                self.classification != "candidate_failure"
                and self.observation is None
            )
            or _ROLE_SUFFIX_RE.fullmatch(self.fixture_nonce) is None
            or (
                qualified
                and (
                    type(self.oracle_sha256) is not str
                    or _SHA256_RE.fullmatch(self.oracle_sha256) is None
                    or type(self.acceptance_source_set_profile) is not str
                    or not self.acceptance_source_set_profile
                    or self.acceptance_source_set_sha256
                    != self.binding.acceptance_source_set_sha256
                )
            )
            or (
                not qualified
                and any(
                    value is not None
                    for value in (
                        self.oracle_sha256,
                        self.acceptance_source_set_profile,
                        self.acceptance_source_set_sha256,
                    )
                )
            )
            or self.pid <= 1
            or type(self.start_time) is not str
            or not self.start_time.isdecimal()
            or _SHA256_RE.fullmatch(self.response_sha256) is None
            or _SHA256_RE.fullmatch(self.response_mac) is None
            or self.sequence <= 0
            or self.owner_pid != os.getpid()
            or self.owner_thread is not current_thread()
        ):
            raise ValueError("guardian oracle proof is unavailable")


@dataclass(frozen=True, slots=True)
class _GuardianCleanupProof:
    fixture_nonce: str
    pid: int
    start_time: str
    response_sha256: str
    response_mac: str
    sequence: int
    cgroup_root: str
    cgroup_absent: bool
    process_reaped: bool
    snapshot_root_absent: bool

    def __post_init__(self) -> None:
        if (
            _ROLE_SUFFIX_RE.fullmatch(self.fixture_nonce) is None
            or self.pid <= 1
            or type(self.start_time) is not str
            or not self.start_time.isdecimal()
            or _SHA256_RE.fullmatch(self.response_sha256) is None
            or _SHA256_RE.fullmatch(self.response_mac) is None
            or self.sequence <= 0
            or type(self.cgroup_root) is not str
            or not self.cgroup_root
            or self.cgroup_absent is not True
            or self.process_reaped is not True
            or self.snapshot_root_absent is not True
        ):
            raise ValueError("guardian cleanup proof is unavailable")


class _GuardianProtocolError(RuntimeError):
    pass


class _GuardianFixtureBackend:
    def __init__(
        self,
        *,
        run_evidence_factory: Callable[..., object],
        cleanup_evidence_factory: Callable[..., object],
    ) -> None:
        self._run_evidence_factory = run_evidence_factory
        self._cleanup_evidence_factory = cleanup_evidence_factory
        self._owner_pid = os.getpid()
        self._session_key = secrets.token_bytes(32)
        self._token = secrets.token_urlsafe(32)
        self._send_sequence = 0
        self._receive_sequence = 0
        self._run_finished = False
        self._cleanup_finished = False
        self._closed = False
        self._fixture_nonce = uuid4().hex[:16]
        if _ROLE_SUFFIX_RE.fullmatch(self._fixture_nonce) is None:
            raise AssertionError("fixture nonce is invalid")
        self._admin_database_url = get_settings().database_url
        self._cgroup_parent = _delegated_cgroup_parent()
        self._source_snapshot: AcceptanceSourceSnapshot = (
            create_acceptance_source_snapshot()
        )
        self._snapshot_cleaned = False
        self._binding: _ProductionQualificationBinding | None = None
        self._run_business_proof: _GuardianBusinessProof | None = None
        self._run_oracle_proof: _GuardianOracleProof | None = None
        try:
            self._cgroup_root, self._guard_cgroup, self._runtime_cgroup = (
                _create_fixture_cgroups(self._cgroup_parent)
            )
        except BaseException:
            self._cleanup_source_snapshot()
            raise
        try:
            parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        except BaseException:
            _remove_empty_fixture_cgroups(
                self._cgroup_root,
                self._guard_cgroup,
                self._runtime_cgroup,
            )
            self._cleanup_source_snapshot()
            raise
        parent.set_inheritable(False)
        child.set_inheritable(True)
        self._channel = parent
        self._process: subprocess.Popen[bytes] | None = None
        try:
            require_acceptance_source_snapshot(
                self._source_snapshot,
                expected_sha256=self._source_snapshot.tree_sha256,
            )
            runner = (
                self._source_snapshot.root
                / "src/webarchiver/site_ai/production_disposable_guardian.py"
            ).resolve(strict=True)
            environment = _guardian_environment(
                admin_database_url=self._admin_database_url,
                runtime_cgroup=self._runtime_cgroup,
                project_root=self._source_snapshot.root,
            )
            process = subprocess.Popen(
                (
                    sys.executable,
                    "-I",
                    os.fspath(runner),
                    "--control-fd",
                    str(child.fileno()),
                ),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                pass_fds=(child.fileno(),),
                env=environment,
                start_new_session=True,
            )
            self._process = process
            child.close()
            _attach_cgroup_process(self._guard_cgroup, process.pid)
            self._channel.settimeout(_READY_SECONDS)
            _send_unsigned(
                self._channel,
                {
                    "op": "hello",
                    "token": self._token,
                    "session_key": base64.b64encode(
                        self._session_key
                    ).decode("ascii"),
                    "fixture_nonce": self._fixture_nonce,
                },
            )
            ready, _raw, _mac = self._receive_signed(expected_op="ready")
            observed_pid = ready.get("pid")
            start_time = ready.get("start_time")
            if (
                set(ready)
                != {
                    "pid",
                    "start_time",
                    "fixture_nonce",
                    "database",
                    "roles",
                    "external_root",
                    "project_state_root",
                }
                or type(observed_pid) is not int
                or observed_pid != process.pid
                or type(start_time) is not str
                or start_time != _process_start_time(process.pid)
                or ready.get("fixture_nonce") != self._fixture_nonce
                or ready.get("database")
                != f"wa_acceptance_{self._fixture_nonce}"
                or ready.get("roles")
                != [
                    f"wa_owner_{self._fixture_nonce}",
                    f"wa_app_{self._fixture_nonce}",
                    f"wa_data_{self._fixture_nonce}",
                    f"wa_control_{self._fixture_nonce}",
                ]
                or ready.get("external_root")
                != f"/tmp/webarchiver-disposable-acceptance-{self._fixture_nonce}"
                or ready.get("project_state_root")
                != (
                    f"/tmp/webarchiver-disposable-acceptance-"
                    f"{self._fixture_nonce}/project-state"
                )
                or not _pid_in_cgroup(process.pid, self._guard_cgroup)
            ):
                raise _GuardianProtocolError(
                    "acceptance guardian identity is invalid"
                )
            self._guardian_start_time = start_time
        except BaseException:
            child.close()
            self._abort_parent_boundary(deadline=time.monotonic() + CLEANUP_SECONDS)
            raise

    def _assert_owner(self) -> None:
        if self._owner_pid != os.getpid():
            raise _GuardianProtocolError("acceptance guardian owner changed")

    def run(
        self,
        request: AcceptanceExecutionRequest,
        binding: _ProductionQualificationBinding,
    ) -> object:
        self._assert_owner()
        if self._run_finished or self._cleanup_finished or self._closed:
            raise _GuardianProtocolError("acceptance guardian is unavailable")
        require_acceptance_source_snapshot(
            self._source_snapshot,
            expected_sha256=binding.acceptance_source_set_sha256,
        )
        self._binding = binding
        payload = {
            "binding": {
                "generation_report_sha256": binding.generation_report_sha256,
                "harness_sha256": binding.harness_sha256,
                "candidate_digest": binding.candidate_digest,
                "target_spec_sha256": binding.target_spec_sha256,
                "acceptance_contract_sha256": binding.acceptance_contract_sha256,
                "acceptance_source_set_sha256": (
                    binding.acceptance_source_set_sha256
                ),
            },
            "request": {
                "apex_domain_id": request.apex_domain_id,
                "target_apex": request.target_apex,
                "target_subject": request.target_subject,
                "entry_urls": list(request.entry_urls),
                "qualification_plan_probe_attempts": (
                    request.qualification_plan_probe_attempts
                ),
                "qualification_plan_probes_per_entry": (
                    request.qualification_plan_probes_per_entry
                ),
                "wall_seconds": request.wall_seconds,
                "slice_wall_seconds": request.slice_wall_seconds,
                "cleanup_seconds": request.cleanup_seconds,
                "candidate": [
                    {
                        "path": entry.path,
                        "mode": entry.mode,
                        "data": base64.b64encode(entry.data).decode("ascii"),
                    }
                    for entry in request.candidate.entries
                ],
            },
        }
        deadline = time.monotonic() + float(ACCEPTANCE_WALL_SECONDS)
        self._send_signed("run", payload)
        self._channel.settimeout(max(0.001, deadline - time.monotonic()))
        try:
            response, raw, mac = self._receive_signed(expected_op="run_result")
        except BaseException:
            self._run_finished = True
            raise
        self._run_finished = True
        require_acceptance_source_snapshot(
            self._source_snapshot,
            expected_sha256=binding.acceptance_source_set_sha256,
        )
        if set(response) != _RUN_RESULT_KEYS:
            raise _GuardianProtocolError(
                "acceptance guardian run response is invalid"
            )
        status = response.get("status")
        if status == "platform_failure":
            if any(
                response.get(name) is not None
                for name in ("classification", "observation", "proof")
            ):
                raise _GuardianProtocolError(
                    "acceptance guardian platform response is invalid"
                )
            raise DisposableAcceptanceUnavailable(
                "production disposable guardian execution failed"
            )
        if status != "ok":
            raise _GuardianProtocolError(
                "acceptance guardian run response is invalid"
            )
        classification = response.get("classification")
        if classification not in {
            "qualified",
            "candidate_not_qualified",
            "candidate_failure",
        }:
            raise _GuardianProtocolError(
                "acceptance guardian classification is invalid"
            )
        raw_proof = response.get("proof")
        if type(raw_proof) is not dict or set(raw_proof) != _RUN_PROOF_KEYS:
            raise _GuardianProtocolError(
                "acceptance guardian run proof is invalid"
            )
        oracle_sha256 = raw_proof.get("oracle_sha256")
        source_profile = raw_proof.get("acceptance_source_set_profile")
        source_sha256 = raw_proof.get("acceptance_source_set_sha256")
        if (
            type(source_profile) is not str
            or not source_profile
            or source_sha256 != binding.acceptance_source_set_sha256
            or (
                classification == "qualified"
                and (
                    type(oracle_sha256) is not str
                    or _SHA256_RE.fullmatch(oracle_sha256) is None
                )
            )
            or (
                classification != "qualified" and oracle_sha256 is not None
            )
        ):
            raise _GuardianProtocolError(
                "acceptance guardian run proof is invalid"
            )
        raw_observation = response.get("observation")
        if classification == "candidate_failure":
            if raw_observation is not None:
                raise _GuardianProtocolError(
                    "acceptance guardian observation is invalid"
                )
            observation = None
        else:
            if (
                type(raw_observation) is not dict
                or set(raw_observation) != _OBSERVATION_KEYS
            ):
                raise _GuardianProtocolError(
                    "acceptance guardian observation is invalid"
                )
            try:
                observation = AcceptanceObservation(**raw_observation)
            except (TypeError, ValueError):
                raise _GuardianProtocolError(
                    "acceptance guardian observation is invalid"
                ) from None
        proof_values = {
            "request": request,
            "binding": binding,
            "observation": observation,
            "classification": classification,
            "fixture_nonce": self._fixture_nonce,
            "pid": self._require_process().pid,
            "start_time": self._guardian_start_time,
            "response_sha256": hashlib.sha256(raw).hexdigest(),
            "response_mac": mac,
            "sequence": self._receive_sequence,
            "owner_pid": self._owner_pid,
            "owner_thread": current_thread(),
        }
        business_proof = _GuardianBusinessProof(**proof_values)
        oracle_proof = _GuardianOracleProof(
            **proof_values,
            oracle_sha256=oracle_sha256,
            acceptance_source_set_profile=(
                source_profile if classification == "qualified" else None
            ),
            acceptance_source_set_sha256=(
                source_sha256 if classification == "qualified" else None
            ),
        )
        self._run_business_proof = business_proof
        self._run_oracle_proof = oracle_proof
        return self._run_evidence_factory(
            classification=classification,
            observation=observation,
            business_proof=business_proof,
            oracle_proof=oracle_proof,
        )

    def cleanup(self) -> object:
        self._assert_owner()
        if not self._run_finished or self._cleanup_finished or self._closed:
            raise _GuardianProtocolError("acceptance guardian cleanup is unavailable")
        binding = self._binding
        if binding is None:
            raise _GuardianProtocolError(
                "acceptance guardian cleanup binding is unavailable"
            )
        require_acceptance_source_snapshot(
            self._source_snapshot,
            expected_sha256=binding.acceptance_source_set_sha256,
        )
        deadline = time.monotonic() + float(CLEANUP_SECONDS)
        self._send_signed("cleanup", {})
        self._channel.settimeout(max(0.001, deadline - time.monotonic()))
        try:
            response, raw, mac = self._receive_signed(
                expected_op="cleanup_result"
            )
            if (
                set(response) != _CLEANUP_RESULT_KEYS
                or response.get("status") != "ok"
                or type(response.get("acceptance_source_set_profile"))
                is not str
                or not response.get("acceptance_source_set_profile")
                or response.get("acceptance_source_set_sha256")
                != binding.acceptance_source_set_sha256
            ):
                raise _GuardianProtocolError(
                    "acceptance guardian cleanup did not settle"
                )
            raw_cleanup = response.get("cleanup")
            if type(raw_cleanup) is not dict or set(raw_cleanup) != _CLEANUP_KEYS:
                raise _GuardianProtocolError(
                    "acceptance guardian cleanup proof is invalid"
                )
            process = self._require_process()
            _wait_process(process, deadline=deadline)
            self._channel.close()
            self._closed = True
            cgroup_absent = _remove_empty_fixture_cgroups(
                self._cgroup_root,
                self._guard_cgroup,
                self._runtime_cgroup,
            )
            process_reaped = process.returncode is not None and not _process_identity_exists(
                process.pid,
                self._guardian_start_time,
            )
            require_acceptance_source_snapshot(
                self._source_snapshot,
                expected_sha256=binding.acceptance_source_set_sha256,
            )
            self._cleanup_source_snapshot()
            snapshot_root_absent = (
                not self._source_snapshot.root.exists()
                and not self._source_snapshot.root.is_symlink()
            )
            projected_cleanup = dict(raw_cleanup)
            projected_cleanup.pop("cgroup_empty", None)
            projected_cleanup.pop("processes_absent", None)
            cleanup = AcceptanceCleanup(
                **projected_cleanup,
                cgroup_empty=bool(
                    raw_cleanup.get("cgroup_empty")
                    and cgroup_absent
                ),
                processes_absent=bool(
                    raw_cleanup.get("processes_absent")
                    and process_reaped
                ),
            )
            proof = _GuardianCleanupProof(
                fixture_nonce=self._fixture_nonce,
                pid=process.pid,
                start_time=self._guardian_start_time,
                response_sha256=hashlib.sha256(raw).hexdigest(),
                response_mac=mac,
                sequence=self._receive_sequence,
                cgroup_root=os.fspath(self._cgroup_root),
                cgroup_absent=cgroup_absent,
                process_reaped=process_reaped,
                snapshot_root_absent=snapshot_root_absent,
            )
            self._cleanup_finished = True
            return self._cleanup_evidence_factory(
                cleanup=cleanup,
                absence_proof=proof,
            )
        except BaseException:
            self._cleanup_finished = True
            self._abort_parent_boundary(deadline=deadline)
            raise

    def emergency_cleanup(self) -> None:
        self._assert_owner()
        if self._cleanup_finished and self._closed and self._snapshot_cleaned:
            return
        self._cleanup_finished = True
        self._abort_parent_boundary(
            deadline=time.monotonic() + float(CLEANUP_SECONDS)
        )

    def _cleanup_source_snapshot(self) -> None:
        if self._snapshot_cleaned:
            return
        cleanup_acceptance_source_snapshot(self._source_snapshot)
        if (
            self._source_snapshot.root.exists()
            or self._source_snapshot.root.is_symlink()
        ):
            raise _GuardianProtocolError(
                "acceptance source snapshot cleanup failed"
            )
        self._snapshot_cleaned = True

    def _require_process(self) -> subprocess.Popen[bytes]:
        process = self._process
        if process is None:
            raise _GuardianProtocolError("acceptance guardian process is absent")
        return process

    def _send_signed(self, operation: str, payload: Mapping[str, object]) -> None:
        self._send_sequence += 1
        body = {
            "op": operation,
            "seq": self._send_sequence,
            "token": self._token,
            "payload": dict(payload),
        }
        raw = _canonical_json(body)
        frame = dict(body)
        frame["mac"] = hmac.new(
            self._session_key,
            raw,
            hashlib.sha256,
        ).hexdigest()
        _send_frame(self._channel, frame)

    def _receive_signed(
        self,
        *,
        expected_op: str,
    ) -> tuple[dict[str, object], bytes, str]:
        frame = _receive_frame(self._channel)
        if not isinstance(frame, dict) or set(frame) != {
            "op",
            "seq",
            "token",
            "payload",
            "mac",
        }:
            raise _GuardianProtocolError("acceptance guardian frame is invalid")
        sequence = frame.get("seq")
        mac = frame.get("mac")
        body = {key: frame[key] for key in ("op", "seq", "token", "payload")}
        raw = _canonical_json(body)
        if (
            frame.get("op") != expected_op
            or type(sequence) is not int
            or sequence != self._receive_sequence + 1
            or frame.get("token") != self._token
            or not isinstance(frame.get("payload"), dict)
            or type(mac) is not str
            or not hmac.compare_digest(
                mac,
                hmac.new(self._session_key, raw, hashlib.sha256).hexdigest(),
            )
        ):
            raise _GuardianProtocolError("acceptance guardian frame is invalid")
        self._receive_sequence = sequence
        return frame["payload"], raw, mac

    def _abort_parent_boundary(self, *, deadline: float) -> None:
        process = self._process
        try:
            self._channel.close()
        except BaseException:
            pass
        if process is not None and process.poll() is None:
            _kill_cgroup(self._cgroup_root)
            try:
                _wait_process(process, deadline=deadline)
            except BaseException:
                try:
                    process.kill()
                except BaseException:
                    pass
                _wait_process(process, deadline=deadline)
        self._closed = True
        _remove_empty_fixture_cgroups(
            self._cgroup_root,
            self._guard_cgroup,
            self._runtime_cgroup,
        )
        self._cleanup_source_snapshot()


def build_production_disposable_fixture_backend(
    *,
    run_evidence_factory: Callable[..., object],
    cleanup_evidence_factory: Callable[..., object],
) -> _GuardianFixtureBackend:
    """Spawn and bind one clean guardian before returning an executor backend."""

    if not callable(run_evidence_factory) or not callable(cleanup_evidence_factory):
        raise TypeError("production fixture evidence factories are required")
    if not _PRODUCTION_FIXTURE_READY:
        raise DisposableAcceptanceUnavailable(
            "production disposable guardian attestation is incomplete"
        )
    try:
        return _GuardianFixtureBackend(
            run_evidence_factory=run_evidence_factory,
            cleanup_evidence_factory=cleanup_evidence_factory,
        )
    except BaseException as exc:
        raise DisposableAcceptanceUnavailable(
            "production disposable guardian is unavailable"
        ) from exc


def _guardian_environment(
    *,
    admin_database_url: str,
    runtime_cgroup: Path,
    project_root: Path,
) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "LC_ALL": os.environ.get("LC_ALL", "C.UTF-8"),
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "WEBARCHIVER_ACCEPTANCE_ADMIN_DATABASE_URL": admin_database_url,
        "WEBARCHIVER_ACCEPTANCE_RUNTIME_CGROUP_ROOT": os.fspath(runtime_cgroup),
        "WEBARCHIVER_ACCEPTANCE_PROJECT_ROOT": os.fspath(project_root),
    }


def _delegated_cgroup_parent() -> Path:
    requested = Path(
        os.path.abspath(
            os.fspath(Path(get_settings().site_ai_delegated_cgroup_root).expanduser())
        )
    )
    resolved = requested.resolve(strict=True)
    if (
        resolved != requested
        or resolved == Path("/sys/fs/cgroup")
        or not resolved.is_dir()
        or resolved.is_symlink()
    ):
        raise DisposableAcceptanceUnavailable(
            "production disposable cgroup parent is unavailable"
        )
    return resolved


def _create_fixture_cgroups(parent: Path) -> tuple[Path, Path, Path]:
    name = f"acceptance-{uuid4().hex}"
    if _CGROUP_NAME_RE.fullmatch(name) is None:
        raise AssertionError("acceptance cgroup name is invalid")
    root = parent / name
    guard = root / "guardian"
    runtime = root / "runtime"
    root.mkdir(mode=0o700)
    try:
        _enable_cgroup_controllers(root)
        guard.mkdir(mode=0o700)
        runtime.mkdir(mode=0o700)
        _enable_cgroup_controllers(runtime)
        return root, guard, runtime
    except BaseException:
        for path in (runtime, guard, root):
            try:
                path.rmdir()
            except OSError:
                pass
        raise


def _enable_cgroup_controllers(path: Path) -> None:
    controllers = set(
        (path / "cgroup.controllers").read_text(encoding="ascii").split()
    )
    required = {"memory", "pids"}
    if not required.issubset(controllers):
        raise DisposableAcceptanceUnavailable(
            "production disposable cgroup controllers are unavailable"
        )
    (path / "cgroup.subtree_control").write_text(
        "+memory +pids",
        encoding="ascii",
    )


def _attach_cgroup_process(path: Path, pid: int) -> None:
    if type(pid) is not int or pid <= 1:
        raise ValueError("guardian pid is invalid")
    (path / "cgroup.procs").write_text(str(pid), encoding="ascii")
    if not _pid_in_cgroup(pid, path):
        raise DisposableAcceptanceUnavailable(
            "production disposable guardian cgroup attachment failed"
        )


def _pid_in_cgroup(pid: int, path: Path) -> bool:
    try:
        expected = path.resolve(strict=True).relative_to(Path("/sys/fs/cgroup"))
        rows = Path(f"/proc/{pid}/cgroup").read_text(encoding="ascii").splitlines()
    except (OSError, ValueError):
        return False
    expected_text = "/" + expected.as_posix()
    return any(row.partition("::")[2] == expected_text for row in rows)


def _process_start_time(pid: int) -> str:
    text = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    _head, separator, tail = text.rpartition(") ")
    fields = tail.split()
    if not separator or len(fields) < 20:
        raise RuntimeError("guardian process identity is unavailable")
    return fields[19]


def _process_identity_exists(pid: int, start_time: str) -> bool:
    try:
        return _process_start_time(pid) == start_time
    except (OSError, RuntimeError):
        return False


def _kill_cgroup(path: Path) -> None:
    try:
        (path / "cgroup.kill").write_text("1", encoding="ascii")
    except OSError:
        pass


def _cgroup_populated(path: Path) -> bool:
    try:
        values = dict(
            line.split(maxsplit=1)
            for line in (path / "cgroup.events").read_text(
                encoding="ascii"
            ).splitlines()
        )
    except (OSError, ValueError):
        return True
    return values.get("populated") != "0"


def _remove_empty_fixture_cgroups(root: Path, guard: Path, runtime: Path) -> bool:
    try:
        if _cgroup_populated(root):
            return False
        if any(item.is_dir() for item in runtime.iterdir()):
            return False
        for path in (runtime, guard, root):
            path.rmdir()
        return not root.exists()
    except OSError:
        return False


def _wait_process(process: subprocess.Popen[bytes], *, deadline: float) -> None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("acceptance guardian cleanup deadline expired")
    process.wait(timeout=remaining)


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _send_unsigned(channel: socket.socket, value: object) -> None:
    _send_frame(channel, value)


def _send_frame(channel: socket.socket, value: object) -> None:
    payload = _canonical_json(value)
    if len(payload) > _MAX_FRAME_BYTES:
        raise _GuardianProtocolError("acceptance guardian frame is too large")
    channel.sendall(_HEADER.pack(len(payload)) + payload)


def _receive_frame(channel: socket.socket) -> object:
    header = _recv_exact(channel, _HEADER.size)
    (size,) = _HEADER.unpack(header)
    if size > _MAX_FRAME_BYTES:
        raise _GuardianProtocolError("acceptance guardian frame is too large")
    payload = _recv_exact(channel, size)
    try:
        return json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _GuardianProtocolError(
            "acceptance guardian frame is invalid"
        ) from exc


def _recv_exact(channel: socket.socket, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = channel.recv(remaining)
        if not chunk:
            raise EOFError("acceptance guardian channel closed")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


__all__: list[str] = []
