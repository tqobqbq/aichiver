from __future__ import annotations

from dataclasses import dataclass, field


TRIAL_CAPTURE_KINDS = frozenset({"get", "post"})


@dataclass(slots=True)
class CaptureRequest:
    url: str
    script_id: int
    route_id: int | None = None
    trigger: str = "manual"
    extra: dict[str, object] = field(default_factory=dict)


@dataclass(slots=True)
class TrialCaptureRequest:
    url: str
    script_id: int
    script_path: str
    trial_schema_name: str
    trial_database_url: str
    route_id: int | None = None
    trigger: str = "trial"
    extra: dict[str, object] = field(default_factory=dict)


@dataclass(slots=True)
class ApplySchemaRequest:
    script_id: int


@dataclass(slots=True)
class WorkerResult:
    ok: bool
    payload: dict[str, object] | None = None
    error: str | None = None
