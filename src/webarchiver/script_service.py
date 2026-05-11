from __future__ import annotations
"""Legacy compatibility module.

Prefer importing script-execution orchestration from
``webarchiver.application.script_execution``.
"""

from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.application.script_execution import (
    ScriptExecutionResult,
    ScriptExecutionService as _ScriptExecutionService,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialClaimContractError,
    TrialExecutionError,
    TrialWorkerExecutionFailed,
)
from webarchiver.db.models import CrawlerScript
from webarchiver.route_packages import _get_registry
from webarchiver.route_packages.service import RoutePackageService
from webarchiver.route_packages.trial_staging import RoutePackageTrialStaging
from webarchiver.routes.resolver import extract_apex_domain
from webarchiver.script_loader import ScriptNotFoundError, get_script_root, load_script_module, resolve_script_for_url
from webarchiver.settings import get_settings
from webarchiver.worker.service import WorkerExecutionService


class ScriptExecutionService(_ScriptExecutionService):
    def __init__(
        self,
        *,
        worker_execution: WorkerExecutionService | None = None,
        route_package_service: RoutePackageService | None = None,
        trial_staging: RoutePackageTrialStaging | None = None,
        registry_getter: Callable[[], Any] | None = None,
        extract_apex_domain_fn: Callable[[str], str] | None = None,
        load_script_module_fn: Callable[[str], Any] | None = None,
        resolve_script_for_url_fn: Callable[[str], Any] | None = None,
        get_script_root_fn: Callable[[], Path] | None = None,
        settings_provider: Callable[[], Any] | None = None,
        worker_execution_factory: Callable[[], WorkerExecutionService] | None = None,
    ) -> None:
        super().__init__(
            worker_execution=worker_execution,
            route_package_service=route_package_service or RoutePackageService(),
            trial_staging=trial_staging or RoutePackageTrialStaging(),
            registry_getter=registry_getter or (lambda: _get_registry()),
            extract_apex_domain_fn=extract_apex_domain_fn or (lambda url: extract_apex_domain(url)),
            load_script_module_fn=load_script_module_fn or (lambda script_path: load_script_module(script_path)),
            resolve_script_for_url_fn=resolve_script_for_url_fn or (lambda url: resolve_script_for_url(url)),
            get_script_root_fn=get_script_root_fn or (lambda: get_script_root()),
            settings_provider=settings_provider or (lambda: get_settings()),
            worker_execution_factory=worker_execution_factory or (lambda: WorkerExecutionService()),
        )
