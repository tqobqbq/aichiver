from __future__ import annotations
"""Legacy compatibility module.

Prefer importing ``ArchiveService`` from ``webarchiver.application.archive_service``.
"""

from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.application.archive_service import ArchiveService as _ArchiveService
from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.script_execution import (
    ScriptExecutionService,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.db.bootstrap import create_tables, ensure_codebooks, ensure_seed_script_registration
from webarchiver.settings import get_settings


class ArchiveService(_ArchiveService):
    def __init__(
        self,
        *,
        script_execution: ScriptExecutionService | None = None,
        frontier_runner: FrontierRunner | None = None,
        settings_provider: Callable[[], Any] | None = None,
        create_tables_fn: Callable[[], None] | None = None,
        ensure_codebooks_fn: Callable[[Session], None] | None = None,
        ensure_seed_script_registration_fn: Callable[[Session, str], Any] | None = None,
    ) -> None:
        super().__init__(
            script_execution=script_execution or ScriptExecutionService(),
            frontier_runner=frontier_runner or FrontierRunner(),
            settings_provider=settings_provider or get_settings,
            create_tables_fn=create_tables_fn or create_tables,
            ensure_codebooks_fn=ensure_codebooks_fn or ensure_codebooks,
            ensure_seed_script_registration_fn=ensure_seed_script_registration_fn or ensure_seed_script_registration,
        )
