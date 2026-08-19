"""Host-side composition service for autonomous authoring MCP requests."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
import math
import os
from pathlib import Path
import re
import secrets
import socket
import tempfile
import time
from threading import Event, Lock, Thread
from types import SimpleNamespace
from typing import Any

from aichiver.application.archive.service import ArchiveService
from aichiver.integer_limits import SIGNED_INT32_MAX
from aichiver.execution_gates.context import current_execution_scope
from aichiver.site_ai.authoring.mcp.meta import SiteAiMetaTools
from aichiver.site_ai.authoring.mcp.protocol import handle_request
from aichiver.site_ai.authoring.review.assets import ensure_global_knowledge
from aichiver.site_ai.authoring.review.paths import (
    require_candidate_knowledge_scope_id,
)
from aichiver.site_ai.authoring.review.snapshots import (
    ApprovedKnowledgeSnapshot,
    capture_approved_knowledge_snapshot,
)
from aichiver.site_ai.authoring.tools.broker.audit import (
    _AuthoringToolAuditEventLimitExceeded,
    _AuthoringToolUsageLedger,
    _authoring_tool_audit_name,
    _authoring_tool_audit_operation,
    _authoring_tool_audit_request_header_names,
    _tool_response_audit_reason,
)
from aichiver.site_ai.authoring.tools.broker.budget import (
    _AUTHORING_STAGE_MAX_CALLS,
    _AuthoringStageBudget,
    _authoring_stage_tool,
    _candidate_tree_has_required_skeleton,
    _tool_audit_transport_closed_response,
    _tool_budget_exhausted_response,
    _tool_capability_response,
    _tool_stage_budget_response,
)
from aichiver.site_ai.authoring.tools.broker.models import (
    AuthoringToolBrokerError,
    AuthoringToolCapability,
    SessionScope,
    _ClosureTree,
)
from aichiver.site_ai.authoring.tools.broker.lifetime import (
    _AuthoringCapabilityLifetime,
)
from aichiver.site_ai.authoring.tools.broker.stage_gate import (
    _AuthoringClosureGate,
    _capture_closure_tree,
)
from aichiver.site_ai.authoring.tools.broker.transport import (
    _BROKER_ENVELOPE_BYTES,
    _TOKEN_BYTES,
    _absolute_existing_directory,
    _absolute_path,
    _authenticated_request,
    _is_metered_tool_call,
    _plain_directory_identity,
    _plain_socket_identity,
    _receive_json_line,
    _remove_private_directory,
    _send_json_line,
)
from aichiver.site_ai.authoring.tools.catalog import (
    VALIDATION_REVISION_DIRECT_TOOL_NAMES,
)
from aichiver.site_ai.authoring.tools.contracts import (
    AUTHORING_TOOL_AUDIT_MAX_EVENTS,
    AUTHORING_TOOL_AUDIT_REASON_CODES,
    DEFAULT_AUTHORING_TOOL_CALL_LIMIT,
    FRESH_AUTHORING_CAPABILITY_PROFILE,
    FRESH_AUTHORING_TOOL_NAMES as _FRESH_AUTHORING_TOOL_NAMES,
    VALIDATION_REVISION_CAPABILITY_PROFILE,
    VALIDATION_REVISION_TOOL_NAMES as _VALIDATION_REVISION_TOOL_NAMES,
    site_ai_generation_time_only_enabled,
)
import aichiver.site_ai.authoring.tools.context as tool_context
from aichiver.site_ai.authoring.tools.live_fetch_provenance import LiveFetchProvenance
from aichiver.site_ai.authoring.inputs import AuthoringTopicContext
from aichiver.storage.factory import build_artifact_storage


_BROKER_SHUTDOWN_TIMEOUT_SECONDS = 5.0
_USAGE_BINDING_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,255}\Z")
_VALIDATED_TERMINAL_MESSAGE = (
    "The exact candidate already passed static validation and is sealed. "
    "This rejected tool call made no candidate byte change and did not invalidate "
    "that success. Call no more tools. Return action=finish with payload_json "
    "exactly '{}', unless you independently know the sealed candidate has a "
    "reliability gap; never refuse merely because this post-validation call was "
    "rejected."
)
_CAPABILITY_TOOL_NAMES = {
    FRESH_AUTHORING_CAPABILITY_PROFILE: _FRESH_AUTHORING_TOOL_NAMES,
    VALIDATION_REVISION_CAPABILITY_PROFILE: _VALIDATION_REVISION_TOOL_NAMES,
}


class AuthoringToolBroker:
    """Execute each model tool call inside a fresh host-owned DB scope."""

    def __init__(
        self,
        *,
        session_scope: SessionScope,
        apex_domain_id: int,
        apex_hostname: str,
        package_path: str | Path,
        reference_root: str | Path,
        candidate_knowledge_scope_id: str,
        reference_sha256: str | None = None,
        candidate_knowledge_baseline: Mapping[str, str] | None = None,
        approved_knowledge_snapshot: ApprovedKnowledgeSnapshot | None = None,
        authoring_topic_context: AuthoringTopicContext | None = None,
        entry_urls: tuple[str, ...] = (),
        socket_root: str | Path | None = None,
        tool_call_limit: int = DEFAULT_AUTHORING_TOOL_CALL_LIMIT,
        wall_time_limit_seconds: float | None = None,
        stage_clock: Callable[[], float] = time.monotonic,
        usage_binding: str | None = None,
        capability_profile: str = FRESH_AUTHORING_CAPABILITY_PROFILE,
    ) -> None:
        if not callable(session_scope):
            raise TypeError("session_scope must be callable")
        if (
            type(tool_call_limit) is not int
            or tool_call_limit <= 0
            or tool_call_limit > AUTHORING_TOOL_AUDIT_MAX_EVENTS
        ):
            raise ValueError(
                "tool_call_limit must be a positive integer within the "
                "authoring audit event bound"
            )
        if (
            isinstance(apex_domain_id, bool)
            or not isinstance(apex_domain_id, int)
            or not -(1 << 31) <= apex_domain_id <= SIGNED_INT32_MAX
        ):
            raise ValueError(
                "apex_domain_id must be an integer in "
                f"{-(1 << 31)}..{SIGNED_INT32_MAX}"
            )
        hostname = str(apex_hostname).strip()
        if not hostname:
            raise ValueError("apex_hostname is required")
        package = _absolute_existing_directory(package_path, label="package path")
        reference = _absolute_path(reference_root)
        if reference.exists() and (reference.is_symlink() or not reference.is_dir()):
            raise ValueError("reference root must be a plain directory")
        reference_digest = (
            None if reference_sha256 is None else str(reference_sha256).strip()
        )
        if (
            reference_digest is not None
            and re.fullmatch(r"[0-9a-f]{64}", reference_digest) is None
        ):
            raise ValueError("reference SHA-256 must be lowercase SHA-256")
        root = None if socket_root is None else _absolute_path(socket_root)
        if root is not None and root.is_symlink():
            raise ValueError("broker socket root must not be a symlink")
        if wall_time_limit_seconds is not None and (
            isinstance(wall_time_limit_seconds, bool)
            or not isinstance(wall_time_limit_seconds, (int, float))
            or not math.isfinite(float(wall_time_limit_seconds))
            or float(wall_time_limit_seconds) <= 0
        ):
            raise ValueError("wall_time_limit_seconds must be finite and positive")
        if not callable(stage_clock):
            raise TypeError("stage_clock must be callable")
        if usage_binding is not None and (
            not isinstance(usage_binding, str)
            or _USAGE_BINDING_RE.fullmatch(usage_binding) is None
        ):
            raise ValueError("usage_binding must be a bounded safe identifier or None")
        if (
            type(capability_profile) is not str
            or capability_profile not in _CAPABILITY_TOOL_NAMES
        ):
            raise ValueError("unsupported authoring capability profile")
        if type(entry_urls) is not tuple or any(
            type(value) is not str for value in entry_urls
        ):
            raise TypeError("entry_urls must be a tuple of strings")
        # Refuse malformed host-owned seeds before publishing a capability.
        # The state itself is recreated for every serve() lifetime below.
        LiveFetchProvenance.create(
            apex_hostname=hostname,
            entry_urls=entry_urls,
        )
        try:
            time_only = site_ai_generation_time_only_enabled()
        except ValueError as exc:
            raise ValueError("unsupported site-AI generation budget profile") from exc

        self._sessions = session_scope
        self._apex_domain_id = apex_domain_id
        self._apex_hostname = hostname
        self._package_path = package
        self._reference_root = reference
        self._reference_sha256 = reference_digest
        self._candidate_knowledge_scope_id = require_candidate_knowledge_scope_id(
            candidate_knowledge_scope_id
        )
        # The caller seals the invocation baseline before this capability is
        # published. Candidate-note tools expose only the invocation delta;
        # fresh DB contexts keep that same baseline without revealing an older
        # proposal from the durable job scope.
        self._candidate_knowledge_baseline = {
            str(path): str(digest)
            for path, digest in (candidate_knowledge_baseline or {}).items()
        }
        if approved_knowledge_snapshot is None:
            ensure_global_knowledge()
            approved_knowledge_snapshot = capture_approved_knowledge_snapshot()
        if not isinstance(approved_knowledge_snapshot, ApprovedKnowledgeSnapshot):
            raise TypeError(
                "approved_knowledge_snapshot must be an ApprovedKnowledgeSnapshot"
            )
        if authoring_topic_context is not None and not isinstance(
            authoring_topic_context,
            AuthoringTopicContext,
        ):
            raise TypeError(
                "authoring_topic_context must be an AuthoringTopicContext or None"
            )
        self._approved_knowledge_snapshot = approved_knowledge_snapshot
        self._authoring_topic_context = authoring_topic_context
        self._entry_urls = entry_urls
        self._socket_root = root
        self._tool_call_limit = tool_call_limit
        self._time_only = time_only
        self._stage_limit = (
            tool_call_limit
            if time_only
            else (
                min(tool_call_limit, _AUTHORING_STAGE_MAX_CALLS)
                if capability_profile == FRESH_AUTHORING_CAPABILITY_PROFILE
                else tool_call_limit
            )
        )
        self._wall_time_limit_seconds = (
            None if wall_time_limit_seconds is None else float(wall_time_limit_seconds)
        )
        self._stage_clock = stage_clock
        self._usage_binding = usage_binding
        self._capability_profile = capability_profile
        self._capability_tool_names = _CAPABILITY_TOOL_NAMES[capability_profile]
        self._allowed_direct_tool_names = (
            VALIDATION_REVISION_DIRECT_TOOL_NAMES
            if capability_profile == VALIDATION_REVISION_CAPABILITY_PROFILE
            else None
        )
        self._restricted_live_fetch_lock = Lock()
        self._restricted_live_fetch_used = False
        self._usage_state_lock = Lock()
        self._active_lifetime: _AuthoringCapabilityLifetime | None = None
        self._latest_lifetime: _AuthoringCapabilityLifetime | None = None
        self._artifact_read_ranges: dict[int, list[tuple[int, int]]] = {}
        self._review_events: list[dict[str, object]] = []
        self._catalog_meta = SiteAiMetaTools(
            SimpleNamespace(phase="build"),
            allowed_direct_tool_names=self._allowed_direct_tool_names,
        )

    @contextmanager
    def serve(self) -> Iterator[AuthoringToolCapability]:
        # Response bodies are intentionally scoped to one broker capability.
        # Every MCP call gets a fresh DB/context boundary, but continuation
        # handles must address the same in-memory observations until this
        # capability is closed.
        lifetime = self._begin_lifetime()
        live_response_cache: dict[str, object] = {}
        deferred_cleanup = False
        try:
            stage_budget = _AuthoringStageBudget(
                limit=self._stage_limit,
                draft_established=_candidate_tree_has_required_skeleton(
                    self._package_path
                ),
                time_only=self._time_only,
                wall_time_limit_seconds=self._wall_time_limit_seconds,
                clock=self._stage_clock,
            )
            directory = Path(
                tempfile.mkdtemp(
                    prefix="aichiver-site-ai-mcp-",
                    dir=None if self._socket_root is None else self._socket_root,
                )
            )
            directory_identity: tuple[int, int] | None = None
            try:
                directory_identity = _plain_directory_identity(directory)
                os.chmod(directory, 0o700)
                socket_path = directory / "broker.sock"
                if len(os.fsencode(socket_path)) >= 104:
                    raise AuthoringToolBrokerError(
                        "authoring broker socket path is too long"
                    )

                listener: socket.socket | None = None
                try:
                    try:
                        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                        listener.bind(os.fspath(socket_path))
                        os.chmod(socket_path, 0o600)
                        _plain_socket_identity(socket_path)
                        listener.listen(1)
                        listener.settimeout(
                            min(0.2, _BROKER_SHUTDOWN_TIMEOUT_SECONDS / 2)
                        )
                    except OSError as exc:
                        raise AuthoringToolBrokerError(
                            "authoring broker listener could not be established"
                        ) from exc

                    stop = Event()
                    failure: list[BaseException] = []
                    token = secrets.token_hex(_TOKEN_BYTES)

                    def run_guarded() -> None:
                        try:
                            self._run(
                                listener,
                                stop,
                                token,
                                failure,
                                live_response_cache,
                                lifetime,
                                stage_budget,
                            )
                        except BaseException as exc:  # pragma: no cover - guard rail
                            failure.append(exc)

                    thread = Thread(
                        target=run_guarded,
                        name="site-ai-authoring-tool-broker",
                        daemon=True,
                    )
                    thread.start()
                    try:
                        yield AuthoringToolCapability(
                            socket_path=socket_path,
                            token=token,
                        )
                    finally:
                        stop.set()
                        listener.close()
                        thread.join(timeout=_BROKER_SHUTDOWN_TIMEOUT_SECONDS)
                        if thread.is_alive():
                            self._defer_lifetime_cleanup(
                                lifetime,
                                thread=thread,
                                live_response_cache=live_response_cache,
                            )
                            deferred_cleanup = True
                            raise AuthoringToolBrokerError(
                                "authoring tool broker did not stop"
                            )
                    if failure:
                        raise AuthoringToolBrokerError(
                            "authoring tool broker failed"
                        ) from failure[0]
                finally:
                    if listener is not None:
                        listener.close()
            finally:
                if directory_identity is None:
                    try:
                        directory.rmdir()
                    except OSError:
                        pass
                else:
                    _remove_private_directory(directory, directory_identity)
        finally:
            if not deferred_cleanup:
                live_response_cache.clear()
                self._seal_lifetime(lifetime)

    def usage_snapshot(self) -> dict[str, object]:
        """Return the live or most recently sealed host-owned usage snapshot."""

        with self._usage_state_lock:
            lifetime = self._latest_lifetime
        if lifetime is None:
            raise AuthoringToolBrokerError("authoring tool usage is unavailable")
        return lifetime.usage_ledger.snapshot()

    def audit_snapshot(self) -> dict[str, object]:
        """Return value-free outcomes for the same host-owned usage lifetime."""

        with self._usage_state_lock:
            lifetime = self._latest_lifetime
        if lifetime is None:
            raise AuthoringToolBrokerError("authoring tool audit is unavailable")
        with lifetime.audit_lock:
            audit = lifetime.usage_ledger.audit_snapshot()
            audit["closure"] = lifetime.closure_gate.snapshot()
            return audit

    def sealed_validated_candidate_digest(self) -> str | None:
        """Return the host-bound terminal validation digest after sealing only."""

        with self._usage_state_lock:
            lifetime = self._latest_lifetime
        if lifetime is None:
            return None
        with lifetime.audit_lock:
            usage = lifetime.usage_ledger.snapshot()
            closure = lifetime.closure_gate.snapshot()
            if (
                usage.get("state") != "sealed"
                or closure.get("lifetime_state") != "sealed"
                or closure.get("state") != "terminal_only"
            ):
                return None
            events = closure.get("events")
            if not isinstance(events, list) or not events:
                return None
            terminal = events[-1]
            if not isinstance(terminal, dict) or terminal.get("transition") not in {
                "first_validation_succeeded",
                "repair_revalidation_succeeded",
            }:
                return None
            digest = terminal.get("candidate_digest")
            return (
                digest
                if type(digest) is str
                and re.fullmatch(r"[0-9a-f]{64}", digest) is not None
                else None
            )

    def _begin_lifetime(self) -> _AuthoringCapabilityLifetime:
        with self._usage_state_lock:
            if self._active_lifetime is not None:
                raise AuthoringToolBrokerError(
                    "authoring tool broker is already serving"
                )
        lifetime = _AuthoringCapabilityLifetime(
            usage_ledger=_AuthoringToolUsageLedger(
                limit=self._tool_call_limit,
                usage_binding=self._usage_binding,
                time_only=self._time_only,
            ),
            closure_gate=_AuthoringClosureGate(
                package_path=self._package_path,
                validation_revision=(
                    self._capability_profile == VALIDATION_REVISION_CAPABILITY_PROFILE
                ),
            ),
            audit_lock=Lock(),
            live_fetch_provenance=LiveFetchProvenance.create(
                apex_hostname=self._apex_hostname,
                entry_urls=self._entry_urls,
            ),
        )
        with self._usage_state_lock:
            if self._active_lifetime is not None:
                raise AuthoringToolBrokerError(
                    "authoring tool broker is already serving"
                )
            self._active_lifetime = lifetime
            self._latest_lifetime = lifetime
        return lifetime

    def _seal_lifetime(self, lifetime: _AuthoringCapabilityLifetime) -> None:
        with lifetime.audit_lock:
            lifetime.closure_gate.snapshot()
            usage = lifetime.usage_ledger.snapshot()
            if usage["in_flight_tool_calls"] != 0:
                raise AuthoringToolBrokerError(
                    "authoring capability cannot seal with calls in flight"
                )
            lifetime.closure_gate.seal()
            lifetime.usage_ledger.seal()
            lifetime.live_fetch_provenance = None
        with self._usage_state_lock:
            if self._active_lifetime is not lifetime:
                raise AuthoringToolBrokerError(
                    "authoring capability lifetime changed unexpectedly"
                )
            self._active_lifetime = None

    def _defer_lifetime_cleanup(
        self,
        lifetime: _AuthoringCapabilityLifetime,
        *,
        thread: Thread,
        live_response_cache: dict[str, object],
    ) -> None:
        def reap() -> None:
            thread.join()
            live_response_cache.clear()
            self._seal_lifetime(lifetime)

        Thread(
            target=reap,
            name="site-ai-authoring-tool-broker-reaper",
            daemon=True,
        ).start()

    def _run(
        self,
        listener: socket.socket,
        stop: Event,
        token: str,
        failure: list[BaseException],
        live_response_cache: dict[str, object],
        lifetime: _AuthoringCapabilityLifetime,
        stage_budget: _AuthoringStageBudget,
    ) -> None:
        while not stop.is_set():
            try:
                connection, _address = listener.accept()
            except TimeoutError:
                continue
            except OSError as exc:
                if stop.is_set():
                    return
                failure.append(exc)
                return
            with connection:
                metered_request = False
                delivery_failure_recorded = False
                close_transport = False
                try:
                    envelope = _receive_json_line(
                        connection,
                        max_bytes=_BROKER_ENVELOPE_BYTES,
                    )
                    request = _authenticated_request(envelope, token=token)
                    if _is_metered_tool_call(request):
                        try:
                            with lifetime.audit_lock:
                                ticket = lifetime.usage_ledger.admit(
                                    tool_name=_authoring_tool_audit_name(request),
                                    operation=_authoring_tool_audit_operation(request),
                                    request_header_names=(
                                        _authoring_tool_audit_request_header_names(
                                            request
                                        )
                                    ),
                                )
                        except _AuthoringToolAuditEventLimitExceeded:
                            response = _tool_audit_transport_closed_response(request)
                            close_transport = True
                        else:
                            metered_request = True
                            response = (
                                _tool_budget_exhausted_response(request)
                                if ticket is None
                                else self._handle_metered_request(
                                    request,
                                    ticket=ticket,
                                    live_response_cache=live_response_cache,
                                    lifetime=lifetime,
                                    stage_budget=stage_budget,
                                )
                            )
                    else:
                        response = self._dispatch(
                            request,
                            live_response_cache=live_response_cache,
                        )
                    try:
                        _send_json_line(connection, {"response": response})
                    except BaseException:
                        if metered_request:
                            with lifetime.audit_lock:
                                lifetime.usage_ledger.record_response_delivery_failure()
                            delivery_failure_recorded = True
                        raise
                except BaseException:
                    # Authentication, framing, and host failures share one
                    # value-free response. The stdio proxy converts it to the
                    # ordinary JSON-RPC internal-error shape.
                    try:
                        _send_json_line(connection, {"error": "broker_unavailable"})
                    except OSError:
                        if metered_request and not delivery_failure_recorded:
                            with lifetime.audit_lock:
                                lifetime.usage_ledger.record_response_delivery_failure()
                finally:
                    if close_transport:
                        stop.set()
                        listener.close()
                if close_transport:
                    return

    def _handle_metered_request(
        self,
        request: object,
        *,
        ticket: int,
        live_response_cache: dict[str, object],
        lifetime: _AuthoringCapabilityLifetime,
        stage_budget: _AuthoringStageBudget,
    ) -> dict[str, object] | None:
        ledger = lifetime.usage_ledger
        closure_gate = lifetime.closure_gate
        ticket_pending = True
        mutation_before: _ClosureTree | None = None
        mutation_after: _ClosureTree | None = None

        def complete_ticket(*, failed: bool, reason_code: str) -> None:
            nonlocal ticket_pending
            if not ticket_pending:
                raise AuthoringToolBrokerError(
                    "authoring tool usage completion is invalid"
                )
            if reason_code not in AUTHORING_TOOL_AUDIT_REASON_CODES or failed is (
                reason_code == "ok"
            ):
                raise AuthoringToolBrokerError(
                    "authoring tool usage outcome is invalid"
                )
            ledger.complete(
                ticket,
                failed=failed,
                reason_code=reason_code,
            )
            ticket_pending = False

        try:
            with lifetime.audit_lock:
                block_reason = closure_gate.block_reason(request)
                if block_reason is not None:
                    response = _tool_stage_budget_response(
                        request,
                        reason="terminal_required",
                        message=(
                            _VALIDATED_TERMINAL_MESSAGE
                            if block_reason == "validated_terminal_required"
                            else None
                        ),
                    )
                    reason_code = _tool_response_audit_reason(
                        response,
                        tool_name=_authoring_tool_audit_name(request),
                    )
                    complete_ticket(failed=True, reason_code=reason_code)
                    return response

                stage_tool = _authoring_stage_tool(request)
                block_reason = stage_budget.block_reason(ticket, stage_tool)
                if block_reason is not None:
                    if block_reason == "terminal_required":
                        closure_gate.abort()
                    response = _tool_stage_budget_response(
                        request,
                        reason=block_reason,
                    )
                    reason_code = _tool_response_audit_reason(
                        response,
                        tool_name=_authoring_tool_audit_name(request),
                    )
                    complete_ticket(failed=True, reason_code=reason_code)
                    return response

                capability_error = self._capability_tool_error(request)
                if capability_error is not None:
                    response = _tool_capability_response(
                        request,
                        error=capability_error[0],
                        tool_name=capability_error[1],
                    )
                    mutation_changed = False if stage_tool.mutation else None
                    required_skeleton_present = _candidate_tree_has_required_skeleton(
                        self._package_path
                    )
                    response, close_closure, stage_transition = (
                        stage_budget.record_result(
                            ticket,
                            stage_tool,
                            response,
                            required_skeleton_present=required_skeleton_present,
                            mutation_changed=mutation_changed,
                        )
                    )
                    if stage_transition is not None:
                        closure_gate.record_stage_transition(
                            ticket,
                            stage_transition,
                        )
                    if close_closure:
                        closure_gate.abort()
                    reason_code = _tool_response_audit_reason(
                        response,
                        tool_name=_authoring_tool_audit_name(request),
                    )
                    complete_ticket(
                        failed=reason_code != "ok",
                        reason_code=reason_code,
                    )
                    return response

                closure_gate.before_dispatch(request)
                if stage_tool.mutation:
                    mutation_before = _capture_closure_tree(self._package_path)

            response = self._dispatch(
                request,
                live_response_cache=live_response_cache,
            )
            mutation_changed: bool | None = None
            if stage_tool.mutation:
                if mutation_before is None:
                    raise AuthoringToolBrokerError(
                        "authoring mutation baseline is unavailable"
                    )
                mutation_after = _capture_closure_tree(self._package_path)
                mutation_changed = mutation_after.digest != mutation_before.digest
            required_skeleton_present = _candidate_tree_has_required_skeleton(
                self._package_path
            )
            with lifetime.audit_lock:
                response = closure_gate.record_result(
                    ticket,
                    request,
                    response,
                )
                response, close_closure, stage_transition = stage_budget.record_result(
                    ticket,
                    stage_tool,
                    response,
                    required_skeleton_present=required_skeleton_present,
                    mutation_changed=mutation_changed,
                )
                if stage_transition is not None:
                    closure_gate.record_stage_transition(
                        ticket,
                        stage_transition,
                        before=mutation_before,
                        after=mutation_after,
                    )
                if close_closure:
                    closure_gate.abort()
                reason_code = _tool_response_audit_reason(
                    response,
                    tool_name=_authoring_tool_audit_name(request),
                )
                complete_ticket(
                    failed=reason_code != "ok",
                    reason_code=reason_code,
                )
            return response
        except BaseException:
            if ticket is not None and ticket_pending:
                with lifetime.audit_lock:
                    try:
                        closure_gate.abort()
                    finally:
                        complete_ticket(
                            failed=True,
                            reason_code="broker_dispatch_error",
                        )
            raise

    def _dispatch(
        self,
        request: object,
        *,
        live_response_cache: dict[str, object],
    ) -> dict[str, Any] | None:
        if not _is_metered_tool_call(request):
            return handle_request(self._catalog_meta, request)
        with self._usage_state_lock:
            lifetime = self._active_lifetime
        provenance = (
            None if lifetime is None else lifetime.live_fetch_provenance
        )
        if provenance is None:
            raise AuthoringToolBrokerError(
                "authoring live-fetch provenance is unavailable"
            )
        with self._sessions() as db:
            context = tool_context.SiteAiToolContext(
                db=db,
                apex_domain_id=self._apex_domain_id,
                apex_hostname=self._apex_hostname,
                execution_scope=current_execution_scope(),
                phase="build",
                storage=build_artifact_storage(),
                archive_service=ArchiveService(),
                package_path=os.fspath(self._package_path),
                reference_root=os.fspath(self._reference_root),
                reference_sha256=self._reference_sha256,
                candidate_knowledge_scope_id=self._candidate_knowledge_scope_id,
                candidate_knowledge_baseline=self._candidate_knowledge_baseline,
                approved_knowledge_snapshot=self._approved_knowledge_snapshot,
                authoring_topic_context=self._authoring_topic_context,
                artifact_read_ranges=self._artifact_read_ranges,
                live_response_cache=live_response_cache,
                live_fetch_provenance=provenance,
                review_events=self._review_events,
                candidate_validator=None,
            )
            try:
                return handle_request(
                    SiteAiMetaTools(
                        context,
                        allowed_direct_tool_names=self._allowed_direct_tool_names,
                        tool_call_gate=self._restricted_tool_call_gate,
                    ),
                    request,
                )
            finally:
                context.close()

    def _capability_tool_error(
        self,
        request: object,
    ) -> tuple[str, str] | None:
        """Reject hidden tools after stage charging, before host context setup."""

        params = request.get("params") if isinstance(request, Mapping) else None
        name = params.get("name") if isinstance(params, Mapping) else None
        if type(name) is not str or not name:
            return None
        if name in self._capability_tool_names:
            return None
        return (
            f"tool_not_allowed_in_{self._capability_profile}",
            name[:100],
        )

    def _restricted_tool_call_gate(self, name: str) -> str | None:
        """Permit one live-evidence call in the bounded validation profile."""

        if (
            self._capability_profile != VALIDATION_REVISION_CAPABILITY_PROFILE
            or name != "fetch_live_url"
            or self._time_only
        ):
            return None
        with self._restricted_live_fetch_lock:
            if self._restricted_live_fetch_used:
                return "validation_live_evidence_budget_exhausted"
            self._restricted_live_fetch_used = True
        return None
