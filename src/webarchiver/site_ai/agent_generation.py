"""Autonomous authoring of one already-selected fresh package candidate."""

from __future__ import annotations

import logging
import math
import os
import re
import shutil
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Literal

from webarchiver.db.models import ApexDomain
from webarchiver.site_ai.agent_claude import claude_agent_turn
from webarchiver.site_ai.agent_codex import (
    cleanup_site_ai_codex_home,
    codex_agent_turn,
    prepare_site_ai_codex_runtime,
    scrub_stale_site_ai_codex_homes,
    site_ai_codex_model_policy,
)
from webarchiver.site_ai.agent_lease import FolderRequest
from webarchiver.site_ai.agent_prompts import (
    AUTONOMOUS_BUILD_PROMPT,
    CLAUDE_AUTONOMOUS_BUILD_PROMPT,
    CLAUDE_VALIDATION_REVISION_PROMPT,
    PROMPT_PROFILE,
    TARGET_CONTEXT_KEYS,
    VALIDATION_REVISION_PROMPT,
    build_autonomous_prompt,
)
from webarchiver.site_ai.agent_run import AgentRun
from webarchiver.site_ai.agent_supervisor import (
    AgentTurn,
    ResolvedTarget,
    SiteAiAgentSupervisor,
    SupervisorStateError,
    _seal_generation_failure,
    _supervisor_generation_failure_projection,
    _trusted_generation_failure_projection,
    drive_autonomous_session,
    generation_failure_projection_payload,
)
from webarchiver.site_ai.authoring_tool_contract import (
    AUTHORING_TOOL_AUDIT_MAX_EVENTS,
    site_ai_generation_time_only_enabled,
)
from webarchiver.site_ai.candidate_visibility import (
    CANDIDATE_VISIBILITY_ATTESTATION_KEY,
    CandidateVisibilityAttestationError,
    audit_candidate_visibility,
    require_candidate_visibility_attestation,
)
from webarchiver.site_ai.model_visibility import (
    merge_model_visibility_audits,
    model_boundary_forbidden_values,
)
from webarchiver.site_ai.package_asset_lock import AuthoringProcessHandoff
from webarchiver.site_ai.package_tree import (
    SITE_AI_CANDIDATE_TREE_LIMITS,
    PackageTree,
)
from webarchiver.site_ai.path_safety import (
    PathSafetyError,
    assert_no_symlinks,
    require_outside,
)

AUTONOMOUS_SESSION_TIMEOUT_ENV = (
    "WEBARCHIVER_SITE_AI_AUTONOMOUS_SESSION_TIMEOUT_SECONDS"
)
_LOGGER = logging.getLogger(__name__)

PackageOperation = Literal["create", "reuse", "repair"]
CandidateValidator = Callable[[Path], Mapping[str, object]]

_TARGET_SELECTION_RE = re.compile(r"(?:none|create|reuse:([1-9][0-9]{0,18}))\Z")
TARGET_SELECTION_OUTPUT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["finish"]},
        "reason": {
            "type": "string",
            "pattern": r"^(?:none|create|reuse:[1-9][0-9]{0,18})$",
            "maxLength": 32,
        },
        "payload_json": {"type": "string", "enum": ["{}"]},
    },
    "required": ["action", "reason", "payload_json"],
    "additionalProperties": False,
}


class AgentGenerationError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        metrics: dict[str, object] | None = None,
        _generation_failure: object | None = None,
    ) -> None:
        self.metrics = dict(metrics) if metrics is not None else None
        self.__generation_failure = _trusted_generation_failure_projection(
            _generation_failure
        )
        super().__init__(message)


def agent_generation_failure_projection(error: BaseException) -> dict[str, str] | None:
    """Read only the base error's private host seal and return fixed fields."""

    return generation_failure_projection_payload(_agent_generation_failure_seal(error))


def _agent_generation_failure_seal(error: BaseException) -> object | None:
    """Return the opaque seal for the next trusted in-process host boundary."""

    if not isinstance(error, AgentGenerationError):
        return None
    try:
        projection = object.__getattribute__(
            error,
            "_AgentGenerationError__generation_failure",
        )
    except (AttributeError, TypeError):
        return None
    return _trusted_generation_failure_projection(projection)


def _bind_agent_generation_failure(
    error: AgentGenerationError,
    projection: object | None,
) -> None:
    """Bind a trusted host seal while ignoring exception attribute hooks."""

    sealed = _trusted_generation_failure_projection(projection)
    if sealed is not None:
        object.__setattr__(
            error,
            "_AgentGenerationError__generation_failure",
            sealed,
        )


@dataclass(frozen=True, slots=True)
class AgentTargetSelection:
    choice: Literal["none", "create", "reuse"]
    package_id: int | None
    metrics: dict[str, object]


class _WorkflowWorkspaceRun(AgentRun):
    """Keep AgentRun telemetry while the DB-claimed candidate is the draft."""

    def __init__(
        self,
        run_root: str | Path,
        run_id: str,
        *,
        repo_root: str | Path,
        workspace: Path,
        folder_key: str,
    ) -> None:
        super().__init__(run_root, run_id, repo_root=repo_root)
        self._workspace = workspace
        self._folder_key = folder_key

    def _require_folder(self, folder_key: str) -> None:
        if folder_key != self._folder_key:
            raise AgentGenerationError(
                "authoring folder differs from the workflow target"
            )

    def draft_root(self, folder_key: str) -> Path:
        self._require_folder(folder_key)
        return self._workspace

    def create_draft(
        self,
        folder_key: str,
        *,
        source_dir: str | Path | None = None,
    ) -> Path:
        self._require_folder(folder_key)
        if source_dir is not None:
            raise AgentGenerationError(
                "workflow candidate must be seeded before authoring starts"
            )
        if not self._workspace.is_dir() or self._workspace.is_symlink():
            raise AgentGenerationError("workflow candidate workspace is unavailable")
        return self._workspace

    def discard_draft(self, folder_key: str) -> bool:
        # CandidateStore owns deletion after the job's abort CAS settles.
        self._require_folder(folder_key)
        return False


@dataclass(frozen=True, slots=True)
class AgentGenerationInvocation:
    """One outer generation call within a process-local CLI conversation."""

    index: int
    initial_resume: bool
    expected_session_id: str | None
    turn_cursor: int


class AgentGenerationConversation:
    """Stable anonymous CLI runtime and session for one target-generation loop.

    The object is deliberately process-local.  Its opaque session id is kept in
    the stable :class:`AgentRun` only while this object is alive; a later claim
    always allocates another random run id and therefore cannot resume it.
    """

    def __init__(
        self,
        *,
        workspace: str | Path,
        target_package_id: int,
        run_root: str | Path,
        run_id: str,
        repo_root: str | Path,
        reference_root: str | Path,
        reference_sha256: str | None,
        agent_turn: AgentTurn | None,
    ) -> None:
        package_id = _positive_package_id(target_package_id)
        candidate_workspace = Path(workspace).expanduser().resolve(strict=True)
        repository_root = Path(repo_root).expanduser().resolve(strict=True)
        self.provider = resolve_cli_provider_name()
        self.workspace = candidate_workspace
        self.repo_root = repository_root
        self.folder_key = f"package-{package_id}"
        self.run = _WorkflowWorkspaceRun(
            run_root,
            run_id,
            repo_root=repository_root,
            workspace=candidate_workspace,
            folder_key=self.folder_key,
        ).ensure_dirs()
        self.reference_root = Path(reference_root).expanduser().resolve(strict=False)
        self._reference_sha256 = _optional_sha256(
            reference_sha256,
            name="agent reference snapshot SHA-256",
        )
        self._provided_agent_turn = agent_turn
        self._agent_turn: AgentTurn | None = None
        self._model_workspace: Path | None = None
        self._isolated_home: Path | None = None
        self._model: str | None = None
        self._reasoning_effort: str | None = None
        self._expected_session_id: str | None = None
        self._invocation_count = 0
        self._active_invocation: AgentGenerationInvocation | None = None
        self._started = False
        self._closed = False
        self._poisoned = False
        self._session_cleanup_done = False
        self._home_cleanup_done = False

    @property
    def conversation_id(self) -> str:
        return self.run.run_id

    @property
    def invocation_count(self) -> int:
        return self._invocation_count

    @property
    def reference_sha256(self) -> str | None:
        return self._reference_sha256

    @property
    def agent_turn(self) -> AgentTurn:
        if self._agent_turn is None:
            raise AgentGenerationError("generation conversation is not started")
        return self._agent_turn

    @property
    def model_workspace(self) -> Path | None:
        return self._model_workspace

    def assert_binding(
        self,
        *,
        workspace: str | Path,
        target_package_id: int,
        run_root: str | Path,
        run_id: str,
        repo_root: str | Path,
        reference_root: str | Path,
        reference_sha256: str | None,
        agent_turn: AgentTurn | None,
    ) -> None:
        if self._closed or self._poisoned:
            raise AgentGenerationError("generation conversation is unavailable")
        try:
            candidate_workspace = Path(workspace).expanduser().resolve(strict=True)
            repository_root = Path(repo_root).expanduser().resolve(strict=True)
        except OSError as exc:
            raise AgentGenerationError(
                "generation conversation binding is unavailable"
            ) from exc
        expected_run_root = (Path(run_root) / str(run_id)).resolve(strict=False)
        requested_reference = Path(reference_root).expanduser().resolve(strict=False)
        requested_sha256 = _optional_sha256(
            reference_sha256,
            name="agent reference snapshot SHA-256",
        )
        if (
            candidate_workspace != self.workspace
            or _positive_package_id(target_package_id)
            != int(self.folder_key.removeprefix("package-"))
            or expected_run_root != self.run.root
            or str(run_id) != self.run.run_id
            or repository_root != self.repo_root
            or requested_reference != self.reference_root
            or agent_turn is not self._provided_agent_turn
        ):
            raise AgentGenerationError(
                "generation invocation differs from its bound conversation"
            )
        if requested_sha256 != self._reference_sha256:
            raise AgentGenerationError(
                "generation reference identity changed within the conversation"
            )

    def bind_reference_sha256(self, value: object) -> None:
        digest = _optional_sha256(
            value,
            name="validated agent reference snapshot SHA-256",
        )
        if digest is None:
            raise AgentGenerationError(
                "validated agent reference snapshot SHA-256 is missing"
            )
        if self._reference_sha256 is not None and digest != self._reference_sha256:
            raise AgentGenerationError(
                "generation reference identity changed within the conversation"
            )
        self._reference_sha256 = digest

    def begin_invocation(self) -> AgentGenerationInvocation:
        if self._closed or self._poisoned:
            raise AgentGenerationError("generation conversation is unavailable")
        if self._active_invocation is not None:
            raise AgentGenerationError(
                "generation conversation already has an active invocation"
            )
        self._start_runtime()
        self._assert_runtime_identity()
        persisted_session = self.run.load_session(self.provider)
        if persisted_session != self._expected_session_id:
            self._poisoned = True
            raise AgentGenerationError(
                "generation conversation session identity changed"
            )
        initial_resume = self._invocation_count > 0
        if initial_resume and self._expected_session_id is None:
            self._poisoned = True
            raise AgentGenerationError(
                "generation revision lacks its expected CLI session"
            )
        invocation = AgentGenerationInvocation(
            index=self._invocation_count + 1,
            initial_resume=initial_resume,
            expected_session_id=self._expected_session_id,
            turn_cursor=self.run.supervisor_turn_count(),
        )
        self._invocation_count = invocation.index
        self._active_invocation = invocation
        return invocation

    def complete_invocation(
        self,
        *,
        invocation: AgentGenerationInvocation,
        session_id: str | None,
    ) -> None:
        if invocation is not self._active_invocation:
            self._poisoned = True
            raise AgentGenerationError(
                "generation conversation invocation identity changed"
            )
        if type(session_id) is not str or not session_id:
            self._poisoned = True
            raise AgentGenerationError(
                "generation invocation did not return a CLI session"
            )
        if (
            invocation.expected_session_id is not None
            and session_id != invocation.expected_session_id
        ):
            self._poisoned = True
            raise AgentGenerationError(
                "generation invocation changed CLI session identity"
            )
        if self.run.load_session(self.provider) != session_id:
            self._poisoned = True
            raise AgentGenerationError(
                "generation invocation did not persist the expected CLI session"
            )
        self._expected_session_id = session_id
        self._active_invocation = None

    def fail_invocation(self, invocation: AgentGenerationInvocation | None) -> None:
        if invocation is not None and invocation is self._active_invocation:
            self._active_invocation = None
        self._poisoned = True

    def close(self) -> None:
        if self._closed and self._session_cleanup_done and self._home_cleanup_done:
            return
        self._closed = True
        self._poisoned = True
        failures: list[AgentGenerationError] = []
        if not self._session_cleanup_done:
            try:
                self.run.discard_session(self.provider)
            except BaseException:
                failures.append(
                    AgentGenerationError(
                        "generation conversation session cleanup failed"
                    )
                )
            else:
                self._session_cleanup_done = True
        if not self._home_cleanup_done:
            try:
                if self._isolated_home is not None:
                    cleanup_site_ai_codex_home(self._isolated_home)
            except BaseException:
                failures.append(
                    AgentGenerationError(
                        "generation conversation runtime cleanup failed"
                    )
                )
            else:
                self._home_cleanup_done = True
        if len(failures) == 1:
            raise failures[0] from None
        if failures:
            raise ExceptionGroup(
                "generation conversation cleanup failed",
                failures,
            ) from None

    def _start_runtime(self) -> None:
        if self._started:
            return
        agent_turn = self._provided_agent_turn
        if agent_turn is None:
            if self.provider == "codex":
                model, effort = _codex_model_identity()
                self._model = model
                self._reasoning_effort = effort
                agent_turn = _resolve_agent_turn_for_run(
                    self.provider,
                    model_identity=(model, effort),
                )
                scrub_stale_site_ai_codex_homes(self.run.root.parent)
                runtime = prepare_site_ai_codex_runtime()
                self._isolated_home = runtime["codex_home"]
                self._model_workspace = runtime["workspace"]
                self.run.append_supervisor_event(
                    {
                        "event": "anonymous_codex_runtime",
                        "session_root": str(runtime["session_root"]),
                    }
                )
                agent_turn = partial(
                    agent_turn,
                    codex_home=self._isolated_home,
                    anonymous_cli_runtime=True,
                )
            else:
                agent_turn = _resolve_agent_turn_for_run(self.provider)
        self._agent_turn = agent_turn
        self._started = True

    def _assert_runtime_identity(self) -> None:
        if resolve_cli_provider_name() != self.provider:
            self._poisoned = True
            raise AgentGenerationError(
                "CLI provider changed within the generation conversation"
            )
        if self._model is not None or self._reasoning_effort is not None:
            model, effort = _codex_model_identity()
            if model != self._model or effort != self._reasoning_effort:
                self._poisoned = True
                raise AgentGenerationError(
                    "Codex model identity changed within the generation conversation"
                )


def resolve_cli_provider_name(provider: str | None = None) -> str:
    chosen = (
        provider
        if provider is not None
        else os.environ.get("WEBARCHIVER_LLM_CLI_PROVIDER", "")
    )
    return str(chosen).strip().lower() or "codex"


def resolve_agent_turn(provider: str | None = None) -> AgentTurn:
    chosen = resolve_cli_provider_name(provider)
    if chosen == "codex":
        return codex_agent_turn
    if chosen == "claude":
        return claude_agent_turn
    raise AgentGenerationError(f"unsupported WEBARCHIVER_LLM_CLI_PROVIDER: {chosen!r}")


def _resolve_agent_turn_for_run(
    provider: str,
    model_identity: tuple[str, str] | None = None,
) -> AgentTurn:
    turn = resolve_agent_turn(provider)
    if provider != "codex":
        return turn
    model, effort = (
        _codex_model_identity() if model_identity is None else model_identity
    )
    return partial(turn, model=model, reasoning_effort=effort)


def _codex_model_identity() -> tuple[str, str]:
    policy = site_ai_codex_model_policy()
    model = str(policy["model"])
    effort = str(policy["reasoning_effort"])
    if not policy["selection_valid"]:
        raise AgentGenerationError(f"unsupported site-ai Codex model: {model!r}")
    if not policy["reasoning_effort_selection_valid"]:
        raise AgentGenerationError(
            f"unsupported site-ai Codex reasoning effort: {effort!r}"
        )
    return model, effort


def autonomous_session_timeout_seconds() -> float | None:
    raw = os.environ.get(AUTONOMOUS_SESSION_TIMEOUT_ENV, "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError as exc:
        raise AgentGenerationError(
            f"{AUTONOMOUS_SESSION_TIMEOUT_ENV} must be a finite number greater than zero"
        ) from exc
    if not math.isfinite(value) or value <= 0:
        raise AgentGenerationError(
            f"{AUTONOMOUS_SESSION_TIMEOUT_ENV} must be a finite number greater than zero"
        )
    return value


def run_agent_target_selection(
    *,
    workspace: str | Path,
    prompt: str,
    agent_turn: AgentTurn | None = None,
    provider: str | None = None,
) -> AgentTargetSelection:
    """Ask the CLI model for one strict, bounded package target decision.

    ``workspace`` is a host-built, read-only catalog containing only verified
    active package snapshots.  The model cannot create a package row; the
    workflow runner performs that allocation later under its claim CAS.
    """

    catalog = Path(workspace).expanduser()
    if catalog.is_symlink():
        raise AgentGenerationError("target catalog workspace must not be a symlink")
    try:
        catalog = catalog.resolve(strict=True)
    except OSError as exc:
        raise AgentGenerationError("target catalog workspace is unavailable") from exc
    if not catalog.is_dir():
        raise AgentGenerationError("target catalog workspace is not a directory")
    try:
        assert_no_symlinks(catalog, label="target catalog")
    except (OSError, PathSafetyError) as exc:
        raise AgentGenerationError("target catalog workspace is unsafe") from exc
    if not isinstance(prompt, str) or not prompt.strip():
        raise AgentGenerationError("target selection prompt is required")

    provider_name = resolve_cli_provider_name(provider)
    isolated_home: Path | None = None
    model_workspace = catalog
    try:
        if agent_turn is None:
            agent_turn = _resolve_agent_turn_for_run(provider_name)
            if provider_name == "codex":
                runtime = prepare_site_ai_codex_runtime()
                isolated_home = runtime["codex_home"]
                model_workspace = runtime["workspace"]
                _copy_target_catalog(catalog, model_workspace)
                agent_turn = partial(
                    agent_turn,
                    codex_home=isolated_home,
                    anonymous_cli_runtime=True,
                )
        result = agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=model_workspace,
            resume_session=None,
            prompt=prompt,
            output_schema=TARGET_SELECTION_OUTPUT_SCHEMA,
            add_dirs=None,
            mcp_env={},
            timeout=autonomous_session_timeout_seconds(),
        )
        envelope = result.envelope
        raw = str(envelope.reason)
        match = _TARGET_SELECTION_RE.fullmatch(raw)
        if (
            envelope.action != "finish"
            or envelope.payload_json != "{}"
            or match is None
        ):
            raise AgentGenerationError(
                "target selector returned an invalid bounded decision"
            )
        if raw == "none":
            choice: Literal["none", "create", "reuse"] = "none"
            package_id = None
        elif raw == "create":
            choice = "create"
            package_id = None
        else:
            choice = "reuse"
            package_id = _positive_package_id(match.group(1))
        return AgentTargetSelection(
            choice=choice,
            package_id=package_id,
            metrics=dict(result.metrics),
        )
    finally:
        if isolated_home is not None:
            primary_error = sys.exception()
            try:
                cleanup_site_ai_codex_home(isolated_home)
            except Exception as cleanup_error:
                if primary_error is None:
                    raise
                _LOGGER.error(
                    "isolated Codex home cleanup failed while preserving the primary target-selection error; error_kind=%s",
                    type(cleanup_error).__name__,
                )


def _copy_target_catalog(source: Path, destination: Path) -> None:
    """Materialize one read-only catalog inside an anonymous Codex workspace."""

    if destination.is_symlink() or not destination.is_dir():
        raise AgentGenerationError("anonymous target catalog workspace is invalid")
    if any(destination.iterdir()):
        raise AgentGenerationError("anonymous target catalog workspace is not empty")
    try:
        for item in sorted(source.rglob("*"), key=lambda path: path.parts):
            relative = item.relative_to(source)
            target = destination.joinpath(*relative.parts)
            if item.is_symlink():
                raise AgentGenerationError("target catalog contains a symlink")
            if item.is_dir():
                target.mkdir(mode=0o700)
                continue
            if not item.is_file():
                raise AgentGenerationError("target catalog contains a special file")
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copyfile(item, target, follow_symlinks=False)
            target.chmod(0o400)
        directories = [
            destination,
            *(path for path in destination.rglob("*") if path.is_dir()),
        ]
        for directory in sorted(
            directories,
            key=lambda path: len(path.parts),
            reverse=True,
        ):
            directory.chmod(0o500)
    except AgentGenerationError:
        raise
    except OSError as exc:
        raise AgentGenerationError(
            "anonymous target catalog materialization failed"
        ) from exc


def _positive_package_id(value: object) -> int:
    if isinstance(value, bool):
        raise AgentGenerationError("target_package_id must be a positive integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise AgentGenerationError(
            "target_package_id must be a positive integer"
        ) from exc
    if parsed <= 0:
        raise AgentGenerationError("target_package_id must be a positive integer")
    return parsed


def _optional_sha256(value: object, *, name: str) -> str | None:
    if value is None:
        return None
    digest = str(value).strip()
    if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise AgentGenerationError(f"{name} is invalid")
    return digest


def _positive_tool_call_limit(value: object) -> int:
    if type(value) is not int or value <= 0 or value > AUTHORING_TOOL_AUDIT_MAX_EVENTS:
        raise AgentGenerationError(
            "authoring_tool_call_limit must be a positive integer within "
            "the authoring audit event bound"
        )
    return value


def _positive_uncached_token_limit(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise AgentGenerationError(
            "authoring_uncached_token_limit must be a positive integer"
        )
    return value


def _optional_positive_wall_time_limit(value: object) -> float | None:
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or float(value) <= 0
    ):
        raise AgentGenerationError(
            "authoring_wall_time_limit_seconds must be finite and positive"
        )
    return float(value)


def _autonomous_prompt_and_context(
    *,
    apex: ApexDomain,
    base_prompt: str,
    context: Mapping[str, object] | None,
    target_package_id: int,
    tool_call_limit: int,
    uncached_token_limit: int,
    wall_time_limit_seconds: float | None,
    operation: PackageOperation,
) -> tuple[str, dict[str, object]]:
    target_context = {
        key: value
        for key, value in dict(context or {}).items()
        if isinstance(key, str) and key in TARGET_CONTEXT_KEYS
    }
    target_context.update(
        {
            "target_package_id": target_package_id,
            "operation": operation,
        }
    )
    try:
        time_only = site_ai_generation_time_only_enabled()
    except ValueError as exc:
        raise AgentGenerationError(
            "unsupported site-AI generation budget profile"
        ) from exc
    if not time_only:
        target_context.update(
            {
                "tool_call_limit": tool_call_limit,
                "uncached_token_limit": uncached_token_limit,
            }
        )
    target_context.pop("wall_time_limit_seconds", None)
    if wall_time_limit_seconds is not None:
        target_context["wall_time_limit_seconds"] = wall_time_limit_seconds
    subject = str(target_context.pop("subject_term", "") or "").strip()
    prompt = build_autonomous_prompt(
        apex_hostname=str(apex.apex_hostname),
        apex_domain_id=int(apex.id),
        subject_term=subject or None,
        context=target_context,
        base_prompt=base_prompt,
    )
    return prompt, target_context


def _effective_authoring_prompt(
    *,
    provider: str,
    build_prompt: str,
    context: Mapping[str, object] | None,
) -> str:
    """Select a compact dynamic-validation repair prompt only for defaults."""

    if build_prompt is not AUTONOMOUS_BUILD_PROMPT:
        return build_prompt
    validation_revision = bool(
        isinstance(context, Mapping) and "validation_summary" in context
    )
    if provider == "claude":
        return (
            CLAUDE_VALIDATION_REVISION_PROMPT
            if validation_revision
            else CLAUDE_AUTONOMOUS_BUILD_PROMPT
        )
    return (
        VALIDATION_REVISION_PROMPT if validation_revision else AUTONOMOUS_BUILD_PROMPT
    )


def _model_visibility_inputs(
    *,
    repo_root: str | Path,
    reference_root: Path,
    run: AgentRun,
    authoring_mcp_env: Mapping[str, str],
    forbidden_boundary_values: Mapping[str, object] | None,
) -> dict[str, object]:
    """Build the host-only inventory used to reject leaked literals.

    The returned mapping is consumed only by
    :func:`model_boundary_forbidden_values`.  It must never be added to a
    prompt, agent environment, event, metric, or exception.
    """

    values: dict[str, object] = {
        "WEBARCHIVER_LLM_CLI_ROOT": str(repo_root),
        "WEBARCHIVER_SITE_AI_AGENT_REFERENCE_ROOT": str(reference_root),
        "WEBARCHIVER_SITE_AI_AGENT_RUN_ROOT": str(run.root),
        **{str(name): str(value) for name, value in authoring_mcp_env.items()},
    }
    values.update(
        {
            str(key): value
            for key, value in dict(forbidden_boundary_values or {}).items()
            if isinstance(key, str)
        }
    )
    return values


def run_agent_generation(
    *,
    apex: ApexDomain,
    target_package_id: int,
    operation: PackageOperation,
    workspace: str | Path,
    validate_candidate: CandidateValidator,
    run_root: str | Path,
    run_id: str,
    repo_root: str | Path,
    authoring_mcp_env: Mapping[str, str],
    authoring_tool_call_limit: int,
    authoring_uncached_token_limit: int,
    authoring_wall_time_limit_seconds: float | None,
    authoring_handoff: AuthoringProcessHandoff,
    authoring_cgroup_root: str | Path,
    context: dict[str, object] | None = None,
    forbidden_boundary_values: Mapping[str, object] | None = None,
    agent_reference_root: str | Path | None = None,
    agent_reference_sha256: str | None = None,
    agent_turn: AgentTurn | None = None,
    build_prompt: str = AUTONOMOUS_BUILD_PROMPT,
    max_draft_bytes: int | None = None,
    conversation: AgentGenerationConversation | None = None,
) -> dict[str, object]:
    """Author and validate one workflow-owned package candidate.

    The workflow allocates/freezes the target before this function. The host
    validator must execute the authoritative static and rollback lifecycle pass;
    this function never trusts a digest or manifest supplied by the model.
    """

    package_id = _positive_package_id(target_package_id)
    tool_call_limit = _positive_tool_call_limit(authoring_tool_call_limit)
    uncached_token_limit = _positive_uncached_token_limit(
        authoring_uncached_token_limit
    )
    wall_time_limit = _optional_positive_wall_time_limit(
        authoring_wall_time_limit_seconds
    )
    if operation not in {"create", "reuse", "repair"}:
        raise AgentGenerationError(f"unsupported package operation: {operation!r}")
    if not isinstance(authoring_handoff, AuthoringProcessHandoff):
        raise AgentGenerationError("authoring process handoff is required")
    if authoring_handoff.package_id != package_id:
        raise AgentGenerationError(
            "authoring process handoff differs from target package"
        )
    raw_authoring_cgroup_root = Path(authoring_cgroup_root).expanduser()
    if not raw_authoring_cgroup_root.is_absolute():
        raise AgentGenerationError("authoring cgroup root must be absolute")
    if not isinstance(authoring_mcp_env, Mapping):
        raise AgentGenerationError("authoring MCP capability is required")
    candidate_workspace = Path(workspace).expanduser()
    if candidate_workspace.is_symlink():
        raise AgentGenerationError("candidate workspace must not be a symlink")
    try:
        candidate_workspace = candidate_workspace.resolve(strict=True)
    except OSError as exc:
        raise AgentGenerationError("candidate workspace is unavailable") from exc
    if not candidate_workspace.is_dir():
        raise AgentGenerationError("candidate workspace is not a directory")
    try:
        require_outside(
            candidate_workspace,
            repo_root,
            label="site-ai candidate workspace",
        )
        assert_no_symlinks(candidate_workspace, label="site-ai candidate workspace")
    except (OSError, PathSafetyError) as exc:
        raise AgentGenerationError("candidate workspace is unsafe") from exc

    requested_reference_root = (
        Path(
            agent_reference_root
            if agent_reference_root is not None
            else Path(run_root) / run_id / "reference"
        )
        .expanduser()
        .resolve(strict=False)
    )
    owned_conversation = conversation is None
    if conversation is None:
        conversation = AgentGenerationConversation(
            workspace=candidate_workspace,
            target_package_id=package_id,
            run_root=run_root,
            run_id=run_id,
            repo_root=repo_root,
            reference_root=requested_reference_root,
            reference_sha256=agent_reference_sha256,
            agent_turn=agent_turn,
        )
    else:
        if not isinstance(conversation, AgentGenerationConversation):
            raise AgentGenerationError("generation conversation has an invalid type")
        conversation.assert_binding(
            workspace=candidate_workspace,
            target_package_id=package_id,
            run_root=run_root,
            run_id=run_id,
            repo_root=repo_root,
            reference_root=requested_reference_root,
            reference_sha256=agent_reference_sha256,
            agent_turn=agent_turn,
        )
    provider = conversation.provider
    folder_key = conversation.folder_key
    run = conversation.run
    reference_root = conversation.reference_root
    expected_reference_sha256 = conversation.reference_sha256
    if reference_root.exists() and not reference_root.is_dir():
        raise AgentGenerationError("agent reference root is not a directory")

    from webarchiver.site_ai.agent_reference import (
        build_agent_reference_tree,
        validate_agent_reference_tree,
    )

    visibility_values = _model_visibility_inputs(
        repo_root=repo_root,
        reference_root=reference_root,
        run=run,
        authoring_mcp_env=authoring_mcp_env,
        forbidden_boundary_values=forbidden_boundary_values,
    )
    forbidden = model_boundary_forbidden_values(os.environ, visibility_values)
    forbidden_literals = tuple(
        literal for values in forbidden.values() for literal in values
    )
    try:
        reference_available = reference_root.exists() and any(reference_root.iterdir())
        if expected_reference_sha256 is not None and not reference_available:
            raise AgentGenerationError("pinned agent reference snapshot is unavailable")
        if not reference_available:
            build_agent_reference_tree(
                repo_root,
                reference_root,
                forbidden_literals=forbidden_literals,
            )
        validated_reference = validate_agent_reference_tree(
            reference_root,
            expected_sha256=expected_reference_sha256,
            forbidden_literals=forbidden_literals,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        conversation.fail_invocation(None)
        raise AgentGenerationError(
            "agent reference root failed the current public profile validation"
        ) from exc
    validated_reference_sha256 = (
        validated_reference.get("sha256")
        if isinstance(validated_reference, Mapping)
        else None
    )
    if (
        not isinstance(validated_reference_sha256, str)
        or re.fullmatch(r"[0-9a-f]{64}", validated_reference_sha256) is None
    ):
        conversation.fail_invocation(None)
        raise AgentGenerationError(
            "agent reference validation did not return a trustworthy digest"
        )
    conversation.bind_reference_sha256(validated_reference_sha256)

    expected_request = FolderRequest(
        choice=operation,
        target_package_id=package_id,
    )

    def validate_target(request: FolderRequest) -> ResolvedTarget:
        if request != expected_request:
            raise AgentGenerationError("authoring target changed after workflow freeze")
        return ResolvedTarget(
            folder_key=folder_key,
            source_dir=None,
            target_package_id=package_id,
        )

    invocation: AgentGenerationInvocation | None = None
    supervisor: SiteAiAgentSupervisor | None = None
    try:
        invocation = conversation.begin_invocation()

        supervisor_kwargs: dict[str, object] = {
            "run": run,
            "repo_root": repo_root,
            "reference_root": reference_root,
            "apex_domain_id": apex.id,
            "apex_hostname": apex.apex_hostname,
            "authoring_mcp_env": authoring_mcp_env,
            "authoring_handoff": authoring_handoff,
            "authoring_cgroup_root": raw_authoring_cgroup_root,
            "agent_turn": conversation.agent_turn,
            "validate_target": validate_target,
            "provider": provider,
            "model_workspace": conversation.model_workspace,
            "max_draft_bytes": max_draft_bytes,
            "mcp_runtime_sha256": validated_reference_sha256,
            # This inventory is host-only.  It is forwarded directly to the
            # terminal rollout audit and must never be serialized into model
            # input, the CLI environment, telemetry, or an exception.
            "host_only_forbidden_values": visibility_values,
        }
        if not owned_conversation:
            supervisor_kwargs["expected_session_id"] = invocation.expected_session_id
        supervisor = SiteAiAgentSupervisor(**supervisor_kwargs)
        allowed_literals: list[object] = [apex.apex_hostname]
        allowed_literals.extend(
            value
            for value in dict(context or {}).get("entry_urls", ())
            if isinstance(value, str)
        )

        def validate_finish(lease: Any, _envelope: Any) -> dict[str, object]:
            try:
                candidate_tree = PackageTree.capture(
                    lease.draft_root,
                    limits=SITE_AI_CANDIDATE_TREE_LIMITS,
                )
            except (OSError, ValueError) as exc:
                raise AgentGenerationError(
                    "candidate source could not be captured for visibility audit"
                ) from exc
            raw_attestation = audit_candidate_visibility(
                candidate_tree,
                forbidden_values=forbidden,
                allowed_literals=allowed_literals,
            )
            raw_audit = raw_attestation.get("audit")
            audit = dict(raw_audit) if isinstance(raw_audit, Mapping) else {}
            supervisor.run.append_supervisor_event(
                {"event": "model_visible_leakage_audit", "source": "draft", **audit}
            )
            if audit.get("passed") is not True:
                raise AgentGenerationError(
                    "model-visible leakage blocked in candidate source"
                )
            report = dict(validate_candidate(Path(lease.draft_root)))
            if report.get("status") != "ok":
                error = AgentGenerationError("candidate validation did not succeed")
                error.report = report  # type: ignore[attr-defined]
                raise error
            if report.get("candidate_digest") != candidate_tree.digest:
                raise AgentGenerationError(
                    "candidate changed between visibility and static validation"
                )
            try:
                attestation = require_candidate_visibility_attestation(
                    raw_attestation,
                    candidate_digest=candidate_tree.digest,
                    file_count=len(candidate_tree.entries),
                    total_bytes=sum(
                        len(entry.data) for entry in candidate_tree.entries
                    ),
                )
            except CandidateVisibilityAttestationError as exc:
                raise AgentGenerationError(
                    "candidate visibility attestation is unavailable"
                ) from exc
            report["model_visible_leakage_audit"] = audit
            report[CANDIDATE_VISIBILITY_ATTESTATION_KEY] = attestation
            return report

        effective_prompt = _effective_authoring_prompt(
            provider=provider,
            build_prompt=build_prompt,
            context=context,
        )
        prompt, target_context = _autonomous_prompt_and_context(
            apex=apex,
            base_prompt=effective_prompt,
            context=context,
            target_package_id=package_id,
            tool_call_limit=tool_call_limit,
            uncached_token_limit=uncached_token_limit,
            wall_time_limit_seconds=wall_time_limit,
            operation=operation,
        )
        run.append_supervisor_event(
            {
                "event": "autonomous_build_start",
                "profile": PROMPT_PROFILE,
                "operation": operation,
                "target_package_id": package_id,
                "context_keys": sorted(target_context),
            }
        )
        outcome = drive_autonomous_session(
            supervisor,
            prompt=prompt,
            target=expected_request,
            context=target_context,
            validate_finish=validate_finish,
            session_timeout_seconds=wall_time_limit,
            initial_resume=invocation.initial_resume,
        )
        try:
            final_validated_reference = validate_agent_reference_tree(
                reference_root,
                expected_sha256=validated_reference_sha256,
                forbidden_literals=forbidden_literals,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            supervisor._record_generation_failure(
                phase="post_generation",
                action="host_integrity_error",
            )
            raise AgentGenerationError(
                "agent reference snapshot changed during generation"
            ) from exc
        result = _complete_agent_generation_result(
            supervisor=supervisor,
            outcome=outcome,
            provider_name=provider,
            operation=operation,
            reference_snapshot=_reference_snapshot_summary(final_validated_reference),
        )
        if not owned_conversation:
            conversation.complete_invocation(
                invocation=invocation,
                session_id=supervisor.session_id,
            )
        return result
    except SupervisorStateError as exc:
        conversation.fail_invocation(invocation)
        projection = (
            _supervisor_generation_failure_projection(supervisor)
            if supervisor is not None
            else None
        )
        if projection is None:
            projection = _seal_generation_failure(
                phase="post_generation",
                action="host_integrity_error",
            )
        raise AgentGenerationError(
            f"agent supervisor failed: {type(exc).__name__}",
            metrics=(
                _agent_metrics(provider, supervisor) if supervisor is not None else None
            ),
            _generation_failure=projection,
        ) from exc
    except Exception as exc:
        conversation.fail_invocation(invocation)
        if supervisor is None:
            raise
        metrics = _agent_metrics(provider, supervisor)
        projection = _supervisor_generation_failure_projection(supervisor)
        if projection is None:
            projection = _seal_generation_failure(
                phase="post_generation",
                action="host_integrity_error",
            )
        if isinstance(exc, AgentGenerationError):
            exc.metrics = metrics
            _bind_agent_generation_failure(exc, projection)
            raise
        raise AgentGenerationError(
            f"agent generation failed: {type(exc).__name__}",
            metrics=metrics,
            _generation_failure=projection,
        ) from exc
    finally:
        if owned_conversation:
            primary_error = sys.exception()
            try:
                conversation.close()
            except Exception as cleanup_error:
                if primary_error is None:
                    raise
                _LOGGER.error(
                    "isolated Codex home cleanup failed while preserving the primary generation error; error_kind=%s",
                    type(cleanup_error).__name__,
                )


def _complete_agent_generation_result(
    *,
    supervisor: SiteAiAgentSupervisor,
    outcome: Any,
    provider_name: str,
    operation: PackageOperation,
    reference_snapshot: Mapping[str, object],
) -> dict[str, object]:
    lease = outcome.lease
    if outcome.envelope.action == "refuse":
        result: dict[str, object] = {
            "status": "refused",
            "target_package_id": lease.target_package_id,
            "operation": operation,
            "reason": outcome.envelope.reason,
            "candidate_discarded": not Path(lease.draft_root).exists(),
            "agent": _agent_metrics(provider_name, supervisor),
        }
    else:
        result = {
            "status": "candidate_ready",
            "target_package_id": lease.target_package_id,
            "operation": operation,
            "candidate_dir": lease.draft_root,
            "validation": outcome.validation_report,
            "agent": _agent_metrics(provider_name, supervisor),
        }
    if reference_snapshot:
        result["reference_snapshot"] = dict(reference_snapshot)
    return result


def _reference_snapshot_summary(
    validation: object,
) -> dict[str, object]:
    if not isinstance(validation, Mapping):
        return {}
    return {
        key: validation[key]
        for key in (
            "status",
            "profile",
            "file_count",
            "content_file_count",
            "sha256",
            "manifest_sha256",
        )
        if key in validation
    }


def _agent_metrics(
    provider: str,
    supervisor: SiteAiAgentSupervisor,
) -> dict[str, object]:
    normalized = [dict(turn) for turn in supervisor.turn_metrics]
    usage: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    tool_errors: Counter[str] = Counter()
    events: Counter[str] = Counter()
    visibility: list[dict[str, object]] = []
    stream_budgets: list[dict[str, object]] = []
    for turn in normalized:
        for source, counter in (
            (turn.get("usage"), usage),
            (turn.get("tool_name_counts"), tools),
            (turn.get("tool_error_name_counts"), tool_errors),
            (turn.get("event_type_counts"), events),
        ):
            if isinstance(source, Mapping):
                for key, value in source.items():
                    if isinstance(value, int) and not isinstance(value, bool):
                        counter[str(key)] += value
        if isinstance(turn.get("model_visible_leakage_audit"), dict):
            visibility.append(turn["model_visible_leakage_audit"])
        if isinstance(turn.get("stream_budget"), dict):
            stream_budgets.append(turn["stream_budget"])
    budget_exhausted = any(
        item.get("exhausted") is True for item in stream_budgets
    ) or any(turn.get("budget_exhausted") is True for turn in normalized)
    raw_session_budget = getattr(
        supervisor,
        "autonomous_session_budget",
        {},
    )
    session_budget = (
        dict(raw_session_budget) if isinstance(raw_session_budget, Mapping) else {}
    )
    deadline_exceeded = session_budget.get("deadline_exceeded") is True
    inconclusive = (
        deadline_exceeded
        or budget_exhausted
        or any(turn.get("inconclusive") is True for turn in normalized)
    )
    quality_failure = any(turn.get("quality_failure") is True for turn in normalized)
    provider_stall = any(turn.get("provider_stall") is True for turn in normalized)
    timed_out = deadline_exceeded or any(
        turn.get("timed_out") is True for turn in normalized
    )
    return {
        "profile": "webarchiver-site-ai-agent-metrics-v3",
        "prompt_profile": PROMPT_PROFILE,
        "run_id": supervisor.run.run_id,
        "provider": provider,
        "budget_exhausted": budget_exhausted,
        "inconclusive": inconclusive,
        "quality_failure": quality_failure,
        "provider_stall": provider_stall,
        "timed_out": timed_out,
        "deadline_exceeded": deadline_exceeded,
        "autonomous_session_budget": session_budget,
        "stop_reason": session_budget.get("stop_reason"),
        "stage": session_budget.get("stage"),
        "timeout_seconds": session_budget.get("timeout_seconds"),
        "model_invoked": any(_turn_shows_model_invocation(turn) for turn in normalized),
        "usage_accounting_complete": all(
            turn.get("usage_accounting_complete") is not False for turn in normalized
        ),
        "turn_count": len(normalized),
        "prompt_chars": sum(int(turn.get("prompt_chars") or 0) for turn in normalized),
        "elapsed_seconds": sum(
            float(turn.get("elapsed_seconds") or 0.0) for turn in normalized
        ),
        "event_type_counts": dict(sorted(events.items())),
        "tool_call_count": sum(
            int(turn.get("tool_call_count") or 0) for turn in normalized
        ),
        "tool_name_counts": dict(sorted(tools.items())),
        "tool_error_name_counts": dict(sorted(tool_errors.items())),
        "model_visible_leakage_audit": merge_model_visibility_audits(*visibility),
        "usage": {
            **{key: int(usage[key]) for key in sorted(usage) if key != "total_tokens"},
            "total_tokens": int(usage["input_tokens"] + usage["output_tokens"]),
        },
        "turns": normalized,
    }


def _turn_shows_model_invocation(turn: Mapping[str, object]) -> bool:
    if (
        turn.get("model_invoked") is True
        or int(turn.get("final_message_bytes") or 0) > 0
    ):
        return True
    usage = turn.get("usage")
    if isinstance(usage, Mapping) and (
        int(usage.get("input_tokens") or 0) > 0
        or int(usage.get("output_tokens") or 0) > 0
    ):
        return True
    event_types = turn.get("event_type_counts")
    return isinstance(event_types, Mapping) and (
        int(event_types.get("turn.started") or 0) > 0
        or int(event_types.get("turn.completed") or 0) > 0
    )


__all__ = [
    "AUTONOMOUS_SESSION_TIMEOUT_ENV",
    "AgentGenerationError",
    "AgentGenerationConversation",
    "AgentGenerationInvocation",
    "AgentTargetSelection",
    "CandidateValidator",
    "PackageOperation",
    "TARGET_SELECTION_OUTPUT_SCHEMA",
    "agent_generation_failure_projection",
    "autonomous_session_timeout_seconds",
    "resolve_agent_turn",
    "resolve_cli_provider_name",
    "run_agent_generation",
    "run_agent_target_selection",
]
