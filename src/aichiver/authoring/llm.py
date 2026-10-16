"""Provider-neutral turns, configuration, and session identity for authoring."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import Event
from typing import Protocol


@dataclass(frozen=True, slots=True)
class LLMConfig:
    adapter: str
    model: str
    effort: str


@dataclass(frozen=True, slots=True)
class LLMRequest:
    """One structured CLI turn; business phases belong to its caller."""

    workspace: Path
    prompt: str
    schema: Mapping[str, object]
    config: LLMConfig
    deadline: float
    continuation: str | None = None


@dataclass(frozen=True, slots=True)
class TurnMetrics:
    """One measurement of one provider turn, without workflow projections."""

    adapter: str
    model: str
    effort: str
    elapsed_seconds: float
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_output_tokens: int = 0
    tool_call_count: int = 0
    tool_name_counts: Mapping[str, int] = field(default_factory=dict)
    model_invoked: bool = False
    timed_out: bool = False
    failure_category: str | None = None
    usage_status: str = "complete"
    attempt_count: int = 1

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class LLMResult:
    value: Mapping[str, object]
    metrics: TurnMetrics
    continuation: str | None = None


class LLMError(RuntimeError):
    def __init__(self, message: str, *, metrics: TurnMetrics | None = None) -> None:
        super().__init__(message)
        self.metrics = metrics

    @property
    def recoverable(self) -> bool:
        return self.metrics is not None and self.metrics.failure_category in {
            "usage_limit",
            "rate_limit",
            "provider_unavailable",
            "authentication",
            "invalid_encrypted_content",
        }


class LLMAdapter(Protocol):
    def run(self, request: LLMRequest) -> LLMResult: ...

    def close(self) -> None: ...


@dataclass(slots=True)
class AdapterContext:
    """Host capabilities bound to an adapter, outside the public turn request."""

    environment: dict[str, str]
    authoring_cgroup_root: Path | None = None
    package_id: int | None = None
    on_event: Callable[[Mapping[str, object]], None] | None = None
    cancel_event: Event = field(default_factory=Event)
    on_session: Callable[[str | None], None] | None = None


AdapterFactory = Callable[[str, AdapterContext], LLMAdapter]


def create_llm_adapter(name: str, context: AdapterContext) -> LLMAdapter:
    if name == "codex":
        from .adapters.codex_cli import CodexCLIAdapter

        return CodexCLIAdapter(context)
    if name == "claude":
        from .adapters.claude_cli import ClaudeCLIAdapter

        return ClaudeCLIAdapter(context)
    raise ValueError(f"unsupported authoring LLM adapter: {name!r}")
