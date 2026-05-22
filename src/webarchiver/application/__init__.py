"""Preferred application-layer imports for orchestration code.

The legacy top-level modules in ``webarchiver.*`` remain available for
compatibility, but new code should prefer these application-layer entrypoints.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .archive_service import ArchiveService
    from .frontier import FrontierRunner, RuntimeFrontierItem, _DOMAIN_QUOTA_WINDOW
    from .generated_workflow import GeneratedScriptWorkflow
    from .script_execution import (
        ScriptExecutionResult,
        ScriptExecutionService,
        TrialBlockedResult,
        TrialCapturedResult,
        TrialClaimContractError,
        TrialExecutionError,
        TrialWorkerExecutionFailed,
    )

__all__ = [
    "ArchiveService",
    "FrontierRunner",
    "GeneratedScriptWorkflow",
    "RuntimeFrontierItem",
    "ScriptExecutionResult",
    "ScriptExecutionService",
    "TrialBlockedResult",
    "TrialCapturedResult",
    "TrialClaimContractError",
    "TrialExecutionError",
    "TrialWorkerExecutionFailed",
    "_DOMAIN_QUOTA_WINDOW",
]

_EXPORT_MODULES = {
    "ArchiveService": ".archive_service",
    "FrontierRunner": ".frontier",
    "GeneratedScriptWorkflow": ".generated_workflow",
    "RuntimeFrontierItem": ".frontier",
    "ScriptExecutionResult": ".script_execution",
    "ScriptExecutionService": ".script_execution",
    "TrialBlockedResult": ".script_execution",
    "TrialCapturedResult": ".script_execution",
    "TrialClaimContractError": ".script_execution",
    "TrialExecutionError": ".script_execution",
    "TrialWorkerExecutionFailed": ".script_execution",
    "_DOMAIN_QUOTA_WINDOW": ".frontier",
}


def __getattr__(name: str) -> Any:
    if name not in _EXPORT_MODULES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = import_module(_EXPORT_MODULES[name], __name__)
    value = getattr(module, name)
    globals()[name] = value
    return value
