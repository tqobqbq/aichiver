from webarchiver.application import (
    ArchiveService,
    FrontierRunner,
    GeneratedScriptWorkflow,
    ScriptExecutionService,
)
from webarchiver.frontier_runner import FrontierRunner as LegacyFrontierRunner
from webarchiver.generated_workflow import GeneratedScriptWorkflow as LegacyGeneratedScriptWorkflow
from webarchiver.script_service import ScriptExecutionService as LegacyScriptExecutionService
from webarchiver.service import ArchiveService as LegacyArchiveService


def test_application_archive_service_is_base_for_legacy_wrapper() -> None:
    assert issubclass(LegacyArchiveService, ArchiveService)


def test_application_script_execution_is_base_for_legacy_wrapper() -> None:
    assert issubclass(LegacyScriptExecutionService, ScriptExecutionService)


def test_application_frontier_runner_is_base_for_legacy_wrapper() -> None:
    assert issubclass(LegacyFrontierRunner, FrontierRunner)


def test_application_generated_workflow_is_base_for_legacy_wrapper() -> None:
    assert issubclass(LegacyGeneratedScriptWorkflow, GeneratedScriptWorkflow)
