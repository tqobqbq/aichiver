"""Process-local CLI conversation lifecycle for candidate generation."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from pathlib import Path

import aichiver.site_ai.authoring.agents.codex.home as codex_home
from aichiver.site_ai.authoring.agents.run import AgentRun
from aichiver.site_ai.authoring.agents.supervisor import AgentTurn

import aichiver.site_ai.authoring.generation.provider as provider
from .constraints import nondefault_package_id, optional_sha256
from .errors import AgentGenerationError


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
        package_id = nondefault_package_id(target_package_id)
        candidate_workspace = Path(workspace).expanduser().resolve(strict=True)
        repository_root = Path(repo_root).expanduser().resolve(strict=True)
        self.provider = provider.resolve_cli_provider_name()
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
        self._reference_sha256 = optional_sha256(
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
        requested_sha256 = optional_sha256(
            reference_sha256,
            name="agent reference snapshot SHA-256",
        )
        if (
            candidate_workspace != self.workspace
            or nondefault_package_id(target_package_id)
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
        digest = optional_sha256(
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
                    codex_home.cleanup_site_ai_codex_home(self._isolated_home)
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
                model, effort = provider.codex_model_identity()
                self._model = model
                self._reasoning_effort = effort
                agent_turn = provider.resolve_agent_turn_for_run(
                    self.provider,
                    model_identity=(model, effort),
                )
                codex_home.scrub_stale_site_ai_codex_homes(self.run.root.parent)
                runtime = codex_home.prepare_site_ai_codex_runtime()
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
                agent_turn = provider.resolve_agent_turn_for_run(self.provider)
        self._agent_turn = agent_turn
        self._started = True

    def _assert_runtime_identity(self) -> None:
        if provider.resolve_cli_provider_name() != self.provider:
            self._poisoned = True
            raise AgentGenerationError(
                "CLI provider changed within the generation conversation"
            )
        if self._model is not None or self._reasoning_effort is not None:
            model, effort = provider.codex_model_identity()
            if model != self._model or effort != self._reasoning_effort:
                self._poisoned = True
                raise AgentGenerationError(
                    "Codex model identity changed within the generation conversation"
                )


__all__ = [
    "AgentGenerationConversation",
    "AgentGenerationInvocation",
]
