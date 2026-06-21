from __future__ import annotations

import json

import pytest

from webarchiver.api.background_maintenance import BackgroundMaintenanceConfig, BackgroundMaintenanceService


def test_background_maintenance_config_validates_probe_limits() -> None:
    with pytest.raises(ValueError, match="runtime_frontier_queue_refill_size"):
        BackgroundMaintenanceConfig(runtime_frontier_queue_refill_size=0)
    with pytest.raises(ValueError, match="site_ai_crawler_artifact_gc_keep"):
        BackgroundMaintenanceConfig(site_ai_crawler_artifact_gc_keep=-1)


def test_tick_runtime_frontier_queue_refills_process_local_queue_and_closes_session() -> None:
    runner = _Runner()
    session = _Session()
    service = BackgroundMaintenanceService(
        frontier_runner=runner,
        session_factory=lambda: session,
        config=BackgroundMaintenanceConfig(runtime_frontier_queue_refill_size=25),
    )

    service.tick_runtime_frontier_queue()

    assert runner.refill_calls == [(session, 25)]
    assert session.closed is True
    snapshot = service.status_snapshot()
    assert snapshot["runtime_frontier_queue"]["tick_count"] == 1
    assert snapshot["runtime_frontier_queue"]["last_error"] is None
    assert snapshot["runtime_frontier_queue"]["last_result"] is None


def test_tick_site_ai_crawler_artifact_gc_prunes_superseded_lineage(tmp_path, monkeypatch) -> None:
    scripts_root = tmp_path / "scripts"
    package_dir = scripts_root / "site_packages" / "7"
    package_dir.mkdir(parents=True)
    for stem in ("0", "1", "2"):
        (package_dir / f"{stem}.py").write_text(f"# crawler {stem}\n", encoding="utf-8")
        (package_dir / f"{stem}.codec.html").write_text(f"<main>{stem}</main>", encoding="utf-8")
    (package_dir / "manifest.json").write_text(json.dumps({
        "apex_hostname": "example.com",
        "apex_domain_id": 7,
        "script_id": 3,
        "crawlers": [
            {"script_id": 1, "script": "0.py", "codec": "0.codec.html", "active": False},
            {"script_id": 2, "script": "1.py", "codec": "1.codec.html", "supersedes": 1, "active": False},
            {"script_id": 3, "script": "2.py", "codec": "2.codec.html", "supersedes": 2, "active": True},
        ],
    }), encoding="utf-8")
    monkeypatch.setattr("webarchiver.site_ai.site_packages.get_script_root", lambda: scripts_root)
    session = _Session()
    service = BackgroundMaintenanceService(
        frontier_runner=_Runner(),
        session_factory=lambda: session,
        config=BackgroundMaintenanceConfig(
            site_ai_crawler_artifact_gc_enabled=True,
            site_ai_crawler_artifact_gc_keep=1,
        ),
    )

    service.tick_site_ai_crawler_artifact_gc()

    assert not (package_dir / "0.py").exists()
    assert not (package_dir / "0.codec.html").exists()
    assert (package_dir / "1.py").exists()
    assert (package_dir / "1.codec.html").exists()
    assert (package_dir / "2.py").exists()
    snapshot = service.status_snapshot()["site_ai_crawler_artifact_gc"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["last_result"] == {"packages": 1, "pruned_files": 2, "pruned": ["0"]}
    assert session.closed is True


class _Runner:
    def __init__(self) -> None:
        self.refill_calls = []

    def refill_runtime_frontier_queue(self, session, *, min_size):
        self.refill_calls.append((session, min_size))
        return {"queue_size_after": min_size}


class _Session:
    def __init__(self) -> None:
        self.closed = False
        self.rolled_back = False

    def close(self) -> None:
        self.closed = True

    def rollback(self) -> None:
        self.rolled_back = True
