from pathlib import Path

import webarchiver.db.enums as enums


ROOT = Path(__file__).resolve().parents[2]


def test_legacy_script_persistence_module_is_removed() -> None:
    assert not (ROOT / "src/webarchiver/script_persistence.py").exists()


def test_legacy_persistence_placeholder_is_removed() -> None:
    assert not (ROOT / "src/webarchiver/persistence.py").exists()


def test_legacy_system_shared_storage_script_is_removed() -> None:
    assert not (ROOT / "scripts/system/shared_storage.py").exists()


def test_frontier_table_enums_are_removed() -> None:
    assert not hasattr(enums, "CrawlJobStatus")
    assert not hasattr(enums, "FrontierStatus")
