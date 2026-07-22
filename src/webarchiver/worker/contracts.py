from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class CaptureRequest:
    url: str
    script_id: int
    route_id: int | None = None
    trigger: str = "manual"
    extra: dict[str, object] = field(default_factory=dict)
    # Per-execution capture policy.  Kept out of ``extra`` so it cannot be
    # mistaken for an HTTP request option by script transports.
    discover: bool = True


@dataclass(slots=True)
class TrialCaptureRequest:
    url: str
    package_script_id: int
    script_id_by_path: dict[str, int]
    trial_schema_name: str
    trial_database_url: str
    route_id: int | None = None
    trigger: str = "trial"
    extra: dict[str, object] = field(default_factory=dict)
    discover: bool = True


@dataclass(slots=True)
class ApplySchemaRequest:
    script_id: int


@dataclass(slots=True)
class WorkerResult:
    ok: bool
    payload: dict[str, object] | None = None
    error: str | None = None
    logs: list[dict[str, object]] = field(default_factory=list)
