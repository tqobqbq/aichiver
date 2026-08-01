from __future__ import annotations

from datetime import UTC, datetime
from ipaddress import ip_address
from pathlib import Path

import pytest
from sqlalchemy import inspect as sqlalchemy_inspect

from webarchiver.capture.base import CaptureResult
from webarchiver.db.models import Artifact, CrawlPlan, CrawlerScript, GetCapture, GetUrl
from webarchiver.db.session import Base, build_session_factory
from webarchiver.script_runtime.custom_tables import SQLITE_EVALUATION_ENV_FLAG
from webarchiver.settings import get_settings
from webarchiver.site_ai import draft_plan_gate
from webarchiver.site_ai.agent_supervisor import _DRAFT_PLAN_ISSUE_CODES
from webarchiver.site_ai.draft_plan_gate import run_draft_plan_gate


@pytest.fixture()
def plan_db(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "WEBARCHIVER_LOCAL_ARTIFACT_ROOT",
        str(tmp_path / "artifacts"),
    )
    get_settings.cache_clear()
    engine, factory = build_session_factory(
        f"sqlite+pysqlite:///{tmp_path}/draft-plan.sqlite3"
    )
    Base.metadata.create_all(engine)
    db = factory()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()
        get_settings.cache_clear()


def _write_draft(
    root: Path,
    plan_source: str,
    *,
    crawler_source: str | None = None,
) -> Path:
    root.mkdir()
    (root / "plans.py").write_text(plan_source, encoding="utf-8")
    if crawler_source is None:
        (root / "router.py").write_text(
            "def route_url(url):\n    return ''\n",
            encoding="utf-8",
        )
    else:
        (root / "router.py").write_text(
            "def route_url(url):\n    return '0.py'\n",
            encoding="utf-8",
        )
        (root / "0.py").write_text(crawler_source, encoding="utf-8")
    return root


def _run(plan_db, root: Path, *, declaration: object = None):
    return run_draft_plan_gate(
        plan_db,
        draft_root=root,
        plans={"plans.py:incremental": declaration},
        apex_hostname="example.com",
    )


def _install_public_dns(monkeypatch) -> None:
    monkeypatch.setattr(
        "webarchiver.capture.network_policy._resolve_host_addresses",
        lambda _host, _port: (ip_address("93.184.216.34"),),
    )


def test_no_declared_plans_is_a_successful_skip(plan_db, tmp_path) -> None:
    report = run_draft_plan_gate(
        plan_db,
        draft_root=tmp_path / "unused",
        plans={},
        apex_hostname="example.com",
    )

    assert report["status"] == "skipped"
    assert report["passed"] is True
    assert report["plans"] == []


def test_supervisor_issue_allowlist_exactly_matches_gate_codes() -> None:
    assert _DRAFT_PLAN_ISSUE_CODES == draft_plan_gate.GATE_ISSUE_CODES


def test_normal_return_without_effective_progress_fails(plan_db, tmp_path) -> None:
    root = _write_draft(
        tmp_path / "draft",
        "def incremental(ctx):\n    ctx.plan_progress('cursor')\n",
    )

    report = _run(plan_db, root)

    assert report["passed"] is False
    assert report["plans"][0]["status"] == "no_effective_progress"
    assert report["plans"][0]["issues"] == ["no_effective_progress"]


def test_exception_is_low_cardinality_and_rolls_back(plan_db, tmp_path) -> None:
    root = _write_draft(
        tmp_path / "draft",
        "def incremental(ctx):\n"
        "    raise RuntimeError('secret https://example.com/private')\n",
    )

    report = _run(plan_db, root)

    assert report["passed"] is False
    assert report["plans"][0]["status"] == "failed"
    assert report["plans"][0]["issues"] == ["execution_failed"]
    assert report["plans"][0]["execution_error_kind"] == "runtime_error"
    assert report["plans"][0]["failure_phase"] == "initial"
    assert "secret" not in str(report)
    assert plan_db.query(CrawlPlan).count() == 0
    assert plan_db.query(CrawlerScript).count() == 0


def test_budget_exhaustion_uses_real_planrunner_continuation_semantics(
    plan_db,
    tmp_path,
    monkeypatch,
) -> None:
    _install_public_dns(monkeypatch)
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_DRAFT_PLAN_MAX_FETCHES_PER_PLAN", "1")
    from webarchiver.script_runtime import gateway

    monkeypatch.setattr(
        gateway,
        "request_url",
        lambda url, **_kwargs: CaptureResult(
            request_url=url,
            final_url=url,
            status_code=200,
            content_type="application/json",
            raw_bytes=b"{}",
        ),
    )
    root = _write_draft(
        tmp_path / "draft",
        "from webarchiver.script_api import fetch_http\n"
        "def incremental(ctx):\n"
        "    fetch_http('https://example.com/one.json')\n"
        "    fetch_http('https://example.com/two.json')\n",
    )

    report = _run(plan_db, root)

    item = report["plans"][0]
    assert item["budget_exhausted"] is True
    assert item["fetches"] == 2
    assert item["slice_count"] == 2
    assert item["status"] == "no_effective_progress"
    assert item["issues"] == ["no_effective_progress"]


def test_periodic_plan_restarts_after_terminal_settlement(
    plan_db,
    tmp_path,
    monkeypatch,
) -> None:
    _install_public_dns(monkeypatch)
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    from webarchiver.script_runtime import gateway

    requested: list[str] = []

    def request(url, **_kwargs):
        requested.append(url)
        return CaptureResult(
            request_url=url,
            final_url=url,
            status_code=200,
            content_type="application/json",
            raw_bytes=b"{}",
        )

    monkeypatch.setattr(gateway, "request_url", request)
    root = _write_draft(
        tmp_path / "draft",
        "from webarchiver.script_api import fetch_http\n"
        "def incremental(ctx):\n"
        "    ctx.ensure_custom_table('state', {'scan': 'int', 'terminal': 'int'})\n"
        "    ctx.ensure_custom_table('entities', "
        "{'entity_id': 'text', 'fetched_at': 'int', 'title': 'text'})\n"
        "    state = ctx.select_custom_rows('state', limit=1)\n"
        "    scan = state[0]['scan'] + 1 if state else 0\n"
        "    fetch_http(f'https://example.com/listing/{scan}.json')\n"
        "    ctx.write_custom_rows('entities', "
        "[{'entity_id': str(scan), 'fetched_at': 1_753_401_600, "
        "'title': f'Item {scan}'}])\n"
        "    if state:\n"
        "        ctx.update_custom_rows('state', values={'scan': scan, 'terminal': 1}, "
        "where={'id': state[0]['id']})\n"
        "    else:\n"
        "        ctx.write_custom_rows('state', [{'scan': scan, 'terminal': 1}])\n",
    )

    report = _run(plan_db, root, declaration={"interval_seconds": 60})

    item = report["plans"][0]
    assert item["passed"] is True
    assert item["status"] == "completed"
    assert item["slice_count"] == 2
    assert item["fetches"] == 2
    assert item["periodic_restart_required"] is True
    assert item["periodic_restart_checked"] is True
    assert item["periodic_restart_passed"] is True
    assert item["periodic_restart_fetches"] == 1
    assert requested == [
        "https://example.com/listing/0.json",
        "https://example.com/listing/1.json",
    ]


def test_periodic_failure_reports_only_phase_and_error_kind(
    plan_db,
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    root = _write_draft(
        tmp_path / "draft",
        "def incremental(ctx):\n"
        "    ctx.ensure_custom_table('state', {'scan': 'int'})\n"
        "    ctx.ensure_custom_table('entities', "
        "{'entity_id': 'text', 'fetched_at': 'int'})\n"
        "    state = ctx.select_custom_rows('state', limit=1)\n"
        "    if state:\n"
        "        {}['site-private-missing-key']\n"
        "    ctx.write_custom_rows('entities', "
        "[{'entity_id': 'first', 'fetched_at': 1_753_401_600}])\n"
        "    ctx.write_custom_rows('state', [{'scan': 1}])\n",
    )

    report = _run(plan_db, root, declaration={"interval_seconds": 60})

    item = report["plans"][0]
    assert item["passed"] is False
    assert item["issues"] == ["execution_failed"]
    assert item["custom_write_rows"] == 2
    assert item["execution_error_kind"] == "mapping_key_missing"
    assert item["failure_phase"] == "periodic_restart"
    assert "site-private-missing-key" not in str(report)


def test_periodic_and_continuation_cycles_share_the_bounded_fetch_budget(
    plan_db,
    tmp_path,
    monkeypatch,
) -> None:
    _install_public_dns(monkeypatch)
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_DRAFT_PLAN_MAX_FETCHES_PER_PLAN", "1")
    from webarchiver.script_runtime import gateway

    requested: list[str] = []

    def request(url, **_kwargs):
        requested.append(url)
        return CaptureResult(
            request_url=url,
            final_url=url,
            status_code=200,
            content_type="application/json",
            raw_bytes=b"{}",
        )

    monkeypatch.setattr(gateway, "request_url", request)
    root = _write_draft(
        tmp_path / "draft",
        "from webarchiver.script_api import fetch_http\n"
        "def incremental(ctx):\n"
        "    ctx.ensure_custom_table('state', {'cursor': 'int'})\n"
        "    ctx.ensure_custom_table('entities', "
        "{'entity_id': 'text', 'fetched_at': 'int', 'title': 'text'})\n"
        "    state = ctx.select_custom_rows('state', limit=1)\n"
        "    cursor = state[0]['cursor'] if state else 0\n"
        "    fetch_http(f'https://example.com/items/{cursor}.json')\n"
        "    ctx.write_custom_rows('entities', "
        "[{'entity_id': str(cursor), 'fetched_at': 1_753_401_600, "
        "'title': f'Item {cursor}'}])\n"
        "    if state:\n"
        "        ctx.update_custom_rows('state', values={'cursor': 1 - cursor}, "
        "where={'id': state[0]['id']})\n"
        "    else:\n"
        "        ctx.write_custom_rows('state', [{'cursor': 1}])\n"
        "    if cursor == 0:\n"
        "        fetch_http('https://example.com/continue.json')\n",
    )

    report = _run(plan_db, root, declaration={"interval_seconds": 60})

    item = report["plans"][0]
    assert item["passed"] is True
    assert item["status"] == "completed"
    assert item["slice_count"] == 4
    assert item["fetches"] == 4
    assert item["periodic_restart_checked"] is True
    assert item["periodic_restart_passed"] is True
    assert item["periodic_restart_fetches"] == 2
    assert report["budget"]["max_fetches_per_slice"] == 1
    assert report["budget"]["max_total_fetches_per_plan"] == 4
    assert requested == [
        "https://example.com/items/0.json",
        "https://example.com/items/1.json",
        "https://example.com/items/0.json",
        "https://example.com/items/1.json",
    ]


def test_periodic_plan_with_permanent_terminal_cursor_fails(
    plan_db,
    tmp_path,
    monkeypatch,
) -> None:
    _install_public_dns(monkeypatch)
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    from webarchiver.script_runtime import gateway

    requested: list[str] = []

    def request(url, **_kwargs):
        requested.append(url)
        return CaptureResult(
            request_url=url,
            final_url=url,
            status_code=200,
            content_type="application/json",
            raw_bytes=b"{}",
        )

    monkeypatch.setattr(gateway, "request_url", request)
    root = _write_draft(
        tmp_path / "draft",
        "from webarchiver.script_api import fetch_http\n"
        "def incremental(ctx):\n"
        "    ctx.ensure_custom_table('state', {'terminal': 'int'})\n"
        "    ctx.ensure_custom_table('entities', "
        "{'entity_id': 'text', 'fetched_at': 'int', 'title': 'text'})\n"
        "    state = ctx.select_custom_rows('state', limit=1)\n"
        "    if state and state[0]['terminal']:\n"
        "        return\n"
        "    fetch_http('https://example.com/listing.json')\n"
        "    ctx.write_custom_rows('entities', "
        "[{'entity_id': 'item-1', 'fetched_at': 1_753_401_600, "
        "'title': 'Item'}])\n"
        "    ctx.write_custom_rows('state', [{'terminal': 1}])\n",
    )

    report = _run(plan_db, root, declaration={"interval_seconds": 60})

    item = report["plans"][0]
    assert item["passed"] is False
    assert item["status"] == "no_effective_progress"
    assert item["issues"] == ["periodic_restart_failed"]
    assert item["slice_count"] == 2
    assert item["fetches"] == 1
    assert item["periodic_restart_required"] is True
    assert item["periodic_restart_checked"] is True
    assert item["periodic_restart_passed"] is False
    assert item["periodic_restart_fetches"] == 0
    assert requested == ["https://example.com/listing.json"]


def test_continued_plan_requires_and_accepts_durable_second_slice_progress(
    plan_db,
    tmp_path,
    monkeypatch,
) -> None:
    _install_public_dns(monkeypatch)
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_DRAFT_PLAN_MAX_FETCHES_PER_PLAN", "1")
    from webarchiver.script_runtime import gateway

    requested: list[str] = []

    def request(url, **_kwargs):
        requested.append(url)
        return CaptureResult(
            request_url=url,
            final_url=url,
            status_code=200,
            content_type="application/json",
            raw_bytes=b"{}",
        )

    monkeypatch.setattr(gateway, "request_url", request)
    root = _write_draft(
        tmp_path / "draft",
        "from webarchiver.script_api import fetch_http\n"
        "def incremental(ctx):\n"
        "    ctx.ensure_custom_table('entities', "
        "{'entity_id': 'text', 'fetched_at': 'int', 'title': 'text'})\n"
        "    ctx.ensure_custom_table('state', {'cursor': 'int'})\n"
        "    state = ctx.select_custom_rows('state', limit=1)\n"
        "    cursor = state[0]['cursor'] if state else 0\n"
        "    fetch_http(f'https://example.com/items/{cursor}.json')\n"
        "    ctx.write_custom_rows('entities', "
        "[{'entity_id': str(cursor), 'fetched_at': 1_753_401_600, "
        "'title': f'Item {cursor}'}])\n"
        "    if state:\n"
        "        ctx.update_custom_rows('state', values={'cursor': cursor + 1}, "
        "where={'id': state[0]['id']})\n"
        "    else:\n"
        "        ctx.write_custom_rows('state', [{'cursor': cursor + 1}])\n"
        "    fetch_http('https://example.com/continue.json')\n",
    )

    report = _run(plan_db, root)

    item = report["plans"][0]
    assert item["passed"] is True
    assert item["status"] == "continued"
    assert item["budget_exhausted"] is True
    assert item["slice_count"] == 2
    assert item["fetches"] == 2
    assert requested == [
        "https://example.com/items/0.json",
        "https://example.com/items/1.json",
    ]


def test_continued_plan_accepts_new_media_on_an_existing_entity(
    plan_db,
    tmp_path,
    monkeypatch,
) -> None:
    _install_public_dns(monkeypatch)
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_DRAFT_PLAN_MAX_FETCHES_PER_PLAN", "1")
    from webarchiver.script_runtime import gateway

    def request(url, **_kwargs):
        return CaptureResult(
            request_url=url,
            final_url=url,
            status_code=200,
            content_type="image/jpeg",
            raw_bytes=url.encode("utf-8"),
        )

    monkeypatch.setattr(gateway, "request_url", request)
    root = _write_draft(
        tmp_path / "draft",
        "from webarchiver.script_api import fetch_http, store_artifact\n"
        "def incremental(ctx):\n"
        "    ctx.ensure_custom_table('entities', "
        "{'entity_id': 'text', 'fetched_at': 'int', 'title': 'text', "
        "'media': 'jsonb', 'artifact_refs': 'jsonb'})\n"
        "    rows = ctx.select_custom_rows('entities', limit=1)\n"
        "    media = list(rows[0]['media']) if rows else []\n"
        "    refs = list(rows[0]['artifact_refs']) if rows else []\n"
        "    position = len(media)\n"
        "    url = f'https://example.com/media/{position}.jpg'\n"
        "    response = fetch_http(url)\n"
        "    artifact_id = store_artifact(response.body, response.content_type)\n"
        "    media.append({'url': url, 'artifact_id': artifact_id, "
        "'content_type': response.content_type})\n"
        "    refs.append(artifact_id)\n"
        "    values = {'entity_id': 'item-1', "
        "'fetched_at': 1_753_401_600, 'title': 'Item', "
        "'media': media, 'artifact_refs': refs}\n"
        "    if rows:\n"
        "        ctx.update_custom_rows('entities', values=values, "
        "where={'id': rows[0]['id']})\n"
        "    else:\n"
        "        ctx.write_custom_rows('entities', [values])\n"
        "    fetch_http('https://example.com/continue.json')\n",
    )

    report = _run(plan_db, root)

    item = report["plans"][0]
    assert item["passed"] is True
    assert item["status"] == "continued"
    assert item["slice_count"] == 2
    assert item["fetches"] == 2
    assert item["media_reference_count"] == 2
    assert item["media_valid_count"] == 2
    assert item["media_invalid_count"] == 0
    assert plan_db.query(Artifact).count() == 0


@pytest.mark.parametrize(
    ("payload", "content_type", "issue"),
    [
        (b"", "image/jpeg", "media_artifact_empty_or_unreadable"),
        (
            b"<!DOCTYPE html><html><body>blocked</body></html>",
            "image/jpeg",
            "media_artifact_is_html",
        ),
        (b"{}", "application/json", "media_content_type_invalid"),
        (b"binary", None, "media_content_type_invalid"),
    ],
)
def test_entity_media_requires_nonempty_non_html_media_artifact(
    plan_db,
    tmp_path,
    monkeypatch,
    payload: bytes,
    content_type: str | None,
    issue: str,
) -> None:
    _install_public_dns(monkeypatch)
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    from webarchiver.script_runtime import gateway

    monkeypatch.setattr(
        gateway,
        "request_url",
        lambda url, **_kwargs: CaptureResult(
            request_url=url,
            final_url=url,
            status_code=200,
            content_type=content_type,
            raw_bytes=payload,
        ),
    )
    root = _write_draft(
        tmp_path / "draft",
        "from webarchiver.script_api import fetch_http, store_artifact\n"
        "def incremental(ctx):\n"
        "    ctx.ensure_custom_table('entities', "
        "{'entity_id': 'text', 'fetched_at': 'int', 'title': 'text', "
        "'media': 'jsonb'})\n"
        "    response = fetch_http('https://example.com/media.bin')\n"
        "    artifact_id = store_artifact(response.body, response.content_type)\n"
        "    ctx.write_custom_rows('entities', [{'entity_id': 'item-1', "
        "'fetched_at': 1_753_401_600, 'title': 'Item', "
        "'media': [{'artifact_id': artifact_id, "
        "'content_type': response.content_type}]}])\n",
    )

    report = _run(plan_db, root)

    item = report["plans"][0]
    assert item["passed"] is False
    assert item["status"] == "no_effective_progress"
    assert item["issues"] == [issue]
    assert item["media_reference_count"] == 1
    assert item["media_valid_count"] == 0
    assert item["media_invalid_count"] == 1
    assert plan_db.query(Artifact).count() == 0


def test_entity_media_rejects_unstored_artifact_id(
    plan_db,
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    root = _write_draft(
        tmp_path / "draft",
        "def incremental(ctx):\n"
        "    ctx.ensure_custom_table('entities', "
        "{'entity_id': 'text', 'fetched_at': 'int', 'title': 'text', "
        "'media': 'jsonb'})\n"
        "    ctx.write_custom_rows('entities', [{'entity_id': 'item-1', "
        "'fetched_at': 1_753_401_600, 'title': 'Item', "
        "'media': [{'artifact_id': 987654321, "
        "'content_type': 'image/jpeg'}]}])\n",
    )

    report = _run(plan_db, root)

    item = report["plans"][0]
    assert item["passed"] is False
    assert item["status"] == "no_effective_progress"
    assert item["issues"] == ["media_artifact_missing"]
    assert item["media_reference_count"] == 1
    assert item["media_valid_count"] == 0
    assert item["media_invalid_count"] == 1


def test_continued_plan_repeating_entity_and_artifact_without_cursor_stalls(
    plan_db,
    tmp_path,
    monkeypatch,
) -> None:
    _install_public_dns(monkeypatch)
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_DRAFT_PLAN_MAX_FETCHES_PER_PLAN", "2")
    from webarchiver.script_runtime import gateway

    requested: list[str] = []

    def request(url, **_kwargs):
        requested.append(url)
        return CaptureResult(
            request_url=url,
            final_url=url,
            status_code=200,
            content_type="image/jpeg",
            raw_bytes=b"same-media-bytes",
        )

    monkeypatch.setattr(gateway, "request_url", request)
    root = _write_draft(
        tmp_path / "draft",
        "from webarchiver.script_api import fetch_http, store_artifact\n"
        "def incremental(ctx):\n"
        "    ctx.ensure_custom_table('entities', "
        "{'entity_id': 'text', 'fetched_at': 'int', 'title': 'text', "
        "'heartbeat_at': 'int', 'media': 'jsonb', 'artifact_refs': 'jsonb'})\n"
        "    media_url = 'https://example.com/media/repeated.jpg'\n"
        "    response = fetch_http(media_url)\n"
        "    artifact_id = store_artifact(response.body, response.content_type)\n"
        "    rows = ctx.select_custom_rows('entities', limit=1)\n"
        "    values = {'entity_id': 'item-1', "
        "'fetched_at': 1_753_401_600, 'title': 'Item', "
        "'heartbeat_at': rows[0]['heartbeat_at'] + 1 if rows else 1_753_401_600, "
        "'media': [{'url': media_url, 'artifact_id': artifact_id, "
        "'content_type': response.content_type}], "
        "'artifact_refs': [artifact_id]}\n"
        "    if rows:\n"
        "        ctx.update_custom_rows('entities', values=values, "
        "where={'id': rows[0]['id']})\n"
        "    else:\n"
        "        ctx.write_custom_rows('entities', [values])\n"
        "    fetch_http('https://example.com/detail.json')\n"
        "    fetch_http('https://example.com/next.json')\n",
    )

    report = _run(plan_db, root)

    item = report["plans"][0]
    assert item["passed"] is False
    assert item["status"] == "no_effective_progress"
    assert item["issues"] == ["no_effective_progress"]
    assert item["budget_exhausted"] is True
    assert item["slice_count"] == 2
    assert item["fetches"] == 4
    assert requested == [
        "https://example.com/media/repeated.jpg",
        "https://example.com/detail.json",
        "https://example.com/media/repeated.jpg",
        "https://example.com/detail.json",
    ]
    assert plan_db.query(Artifact).count() == 0


def test_continued_plan_repeating_blind_insert_with_new_ids_stalls(
    plan_db,
    tmp_path,
    monkeypatch,
) -> None:
    _install_public_dns(monkeypatch)
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_DRAFT_PLAN_MAX_FETCHES_PER_PLAN", "1")
    from webarchiver.script_runtime import gateway

    monkeypatch.setattr(
        gateway,
        "request_url",
        lambda url, **_kwargs: CaptureResult(
            request_url=url,
            final_url=url,
            status_code=200,
            content_type="application/json",
            raw_bytes=b"{}",
        ),
    )
    root = _write_draft(
        tmp_path / "draft",
        "from webarchiver.script_api import fetch_http\n"
        "def incremental(ctx):\n"
        "    ctx.ensure_custom_table('entities', "
        "{'entity_id': 'text', 'fetched_at': 'int', 'title': 'text'})\n"
        "    fetch_http('https://example.com/item.json')\n"
        "    ctx.write_custom_rows('entities', "
        "[{'entity_id': 'item-1', 'fetched_at': 1_753_401_600, "
        "'title': 'Same item'}])\n"
        "    fetch_http('https://example.com/continue.json')\n",
    )

    report = _run(plan_db, root)

    item = report["plans"][0]
    assert item["passed"] is False
    assert item["status"] == "no_effective_progress"
    assert item["issues"] == ["no_effective_progress"]
    assert item["slice_count"] == 2
    assert item["fetches"] == 2


def test_continued_plan_cursor_row_becoming_entity_is_meaningful(
    plan_db,
    tmp_path,
    monkeypatch,
) -> None:
    _install_public_dns(monkeypatch)
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_DRAFT_PLAN_MAX_FETCHES_PER_PLAN", "1")
    from webarchiver.script_runtime import gateway

    monkeypatch.setattr(
        gateway,
        "request_url",
        lambda url, **_kwargs: CaptureResult(
            request_url=url,
            final_url=url,
            status_code=200,
            content_type="application/json",
            raw_bytes=b"{}",
        ),
    )
    root = _write_draft(
        tmp_path / "draft",
        "from webarchiver.script_api import fetch_http\n"
        "def incremental(ctx):\n"
        "    ctx.ensure_custom_table('items', "
        "{'cursor': 'text', 'entity_id': 'text', 'fetched_at': 'int', "
        "'title': 'text'})\n"
        "    rows = ctx.select_custom_rows('items', limit=1)\n"
        "    if rows:\n"
        "        ctx.update_custom_rows('items', values={"
        "'entity_id': 'item-1', 'fetched_at': 1_753_401_600, "
        "'title': 'Item'}, where={'id': rows[0]['id']})\n"
        "    else:\n"
        "        ctx.write_custom_rows('items', [{'cursor': 'pending'}])\n"
        "    fetch_http('https://example.com/item.json')\n"
        "    fetch_http('https://example.com/continue.json')\n",
    )

    report = _run(plan_db, root)

    item = report["plans"][0]
    assert item["passed"] is True
    assert item["status"] == "continued"
    assert item["issues"] == []
    assert item["slice_count"] == 2
    assert item["fetches"] == 2


def test_url_only_progress_is_not_success(plan_db, tmp_path) -> None:
    crawler = (
        "from scripts.system.script_base import ScriptBase\n"
        "class GeneratedScript(ScriptBase):\n"
        "    codec_records = False\n"
        "_SCRIPT = GeneratedScript()\n"
        "receive_url = _SCRIPT.receive_url\n"
    )
    root = _write_draft(
        tmp_path / "draft",
        "from webarchiver.script_api import submit_url\n"
        "def incremental(ctx):\n"
        "    submit_url('https://example.com/discovered')\n",
        crawler_source=crawler,
    )

    report = _run(plan_db, root)

    item = report["plans"][0]
    assert item["url_count"] == 1
    assert item["passed"] is False
    assert item["issues"] == ["url_only_progress"]
    assert plan_db.query(GetUrl).count() == 0


def test_cursor_only_custom_write_fails(plan_db, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    root = _write_draft(
        tmp_path / "draft",
        "def incremental(ctx):\n"
        "    ctx.ensure_custom_table('state', {'cursor': 'text', 'fetched_at': 'int'})\n"
        "    ctx.write_custom_rows('state', "
        "[{'cursor': 'page-2', 'fetched_at': 1_753_401_600}])\n",
    )

    report = _run(plan_db, root)

    item = report["plans"][0]
    assert item["custom_write_rows"] == 1
    assert item["passed"] is False
    assert item["issues"] == ["cursor_only_progress"]


def test_periodic_plan_rejects_cursor_state_that_is_never_read(
    plan_db,
    tmp_path,
    monkeypatch,
) -> None:
    _install_public_dns(monkeypatch)
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    from webarchiver.script_runtime import gateway

    monkeypatch.setattr(
        gateway,
        "request_url",
        lambda url, **_kwargs: CaptureResult(
            request_url=url,
            final_url=url,
            status_code=200,
            content_type="application/json",
            raw_bytes=b"{}",
        ),
    )
    root = _write_draft(
        tmp_path / "draft",
        "from webarchiver.script_api import fetch_http\n"
        "def incremental(ctx):\n"
        "    ctx.ensure_custom_table('state', {'page_cursor': 'int'})\n"
        "    ctx.ensure_custom_table('entities', "
        "{'entity_id': 'text', 'fetched_at': 'int', 'title': 'text'})\n"
        "    ctx.select_custom_rows('entities', limit=1)\n"
        "    fetch_http('https://example.com/listing.json')\n"
        "    ctx.write_custom_rows('entities', "
        "[{'entity_id': 'item-1', 'fetched_at': 1_753_401_600, "
        "'title': 'Item'}])\n"
        "    ctx.write_custom_rows('state', [{'page_cursor': 1}])\n",
    )

    report = _run(plan_db, root, declaration={"interval_seconds": 60})

    item = report["plans"][0]
    assert item["passed"] is False
    assert item["status"] == "no_effective_progress"
    assert item["issues"] == ["durable_cursor_not_read"]
    assert item["periodic_restart_passed"] is True


def test_rate_limit_does_not_get_hidden_by_cursor_only_progress(
    plan_db,
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    root = _write_draft(
        tmp_path / "draft",
        "from webarchiver.script_api import RateLimitDecision, require_rate_limit\n"
        "def incremental(ctx):\n"
        "    ctx.ensure_custom_table('state', {'cursor': 'int'})\n"
        "    ctx.write_custom_rows('state', [{'cursor': 1}])\n"
        "    require_rate_limit(RateLimitDecision(1, False, False, 2.0, cost=1))\n",
    )

    report = _run(plan_db, root)

    item = report["plans"][0]
    assert item["passed"] is False
    assert item["status"] == "no_effective_progress"
    assert item["issues"] == [
        "cursor_only_progress",
        "rate_limited_without_progress",
    ]


def test_entity_custom_write_is_meaningful(plan_db, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    root = _write_draft(
        tmp_path / "draft",
        "def incremental(ctx):\n"
        "    ctx.ensure_custom_table('entities', "
        "{'entity_id': 'text', 'fetched_at': 'int', 'title': 'text'})\n"
        "    ctx.write_custom_rows('entities', "
        "[{'entity_id': 'item-1', 'fetched_at': 1_753_401_600, "
        "'title': 'Title'}])\n",
    )

    report = _run(plan_db, root)

    item = report["plans"][0]
    assert item["status"] == "completed"
    assert item["passed"] is True
    assert item["custom_write_rows"] == 1
    assert item["issues"] == []
    assert plan_db.query(CrawlPlan).count() == 0
    assert plan_db.query(CrawlerScript).count() == 0
    assert not any(
        table.startswith("wa_custom_")
        for table in sqlalchemy_inspect(plan_db.connection()).get_table_names()
    )


def test_rate_limit_without_prior_content_is_not_a_false_success(
    plan_db,
    tmp_path,
) -> None:
    root = _write_draft(
        tmp_path / "draft",
        "from webarchiver.script_api import RateLimitDecision, require_rate_limit\n"
        "def incremental(ctx):\n"
        "    require_rate_limit(RateLimitDecision(1, False, False, 2.0, cost=1))\n",
    )

    report = _run(plan_db, root)

    item = report["plans"][0]
    assert item["status"] == "no_effective_progress"
    assert item["issues"] == ["rate_limited_without_progress"]
    assert item["passed"] is False


def test_each_declared_entry_gets_a_clean_evidence_frame(
    plan_db,
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    root = _write_draft(
        tmp_path / "draft",
        "def first(ctx):\n"
        "    ctx.ensure_custom_table('entities', "
        "{'entity_id': 'text', 'fetched_at': 'int', 'title': 'text'})\n"
        "    ctx.write_custom_rows('entities', "
        "[{'entity_id': 'item-1', 'fetched_at': 1_753_401_600, "
        "'title': 'Title'}])\n"
        "def second(ctx):\n"
        "    return None\n",
    )

    report = run_draft_plan_gate(
        plan_db,
        draft_root=root,
        plans={"plans.py:first": None, "plans.py:second": None},
        apex_hostname="example.com",
    )

    first, second = report["plans"]
    assert first["passed"] is True
    assert second["passed"] is False
    assert second["custom_write_rows"] == 0
    assert second["issues"] == ["no_effective_progress"]


def test_routed_raw_capture_passes_and_leaves_no_rows_or_artifacts(
    plan_db,
    tmp_path,
    monkeypatch,
) -> None:
    _install_public_dns(monkeypatch)
    from scripts.system.script_base import ScriptBase

    monkeypatch.setattr(ScriptBase, "capture_providers", lambda self: ())
    monkeypatch.setattr(
        ScriptBase,
        "request_transport",
        lambda self, spec: CaptureResult(
            request_url=spec.url,
            final_url=spec.url,
            status_code=200,
            content_type="application/octet-stream",
            raw_bytes=b"binary",
        ),
    )
    crawler = (
        "from scripts.system.script_base import ScriptBase\n"
        "class GeneratedScript(ScriptBase):\n"
        "    codec_records = False\n"
        "_SCRIPT = GeneratedScript()\n"
        "capture_url = _SCRIPT.capture_url\n"
    )
    root = _write_draft(
        tmp_path / "draft",
        "from webarchiver.script_api import capture_routed_url\n"
        "def incremental(ctx):\n"
        "    capture_routed_url('https://example.com/archive.bin', force=True)\n",
        crawler_source=crawler,
    )

    report = _run(plan_db, root)

    item = report["plans"][0]
    assert item["passed"] is True
    assert item["capture_count"] == 1
    plan_db.expire_all()
    assert plan_db.query(GetCapture).count() == 0
    assert plan_db.query(Artifact).count() == 0
    trials = tmp_path / "artifacts" / "trials"
    assert not trials.exists() or not list(trials.iterdir())


def test_record_producing_routed_capture_keeps_production_nested_rejection(
    plan_db,
    tmp_path,
    monkeypatch,
) -> None:
    _install_public_dns(monkeypatch)
    from scripts.system.script_base import ScriptBase

    monkeypatch.setattr(ScriptBase, "capture_providers", lambda self: ())
    monkeypatch.setattr(
        ScriptBase,
        "request_transport",
        lambda self, spec: CaptureResult(
            request_url=spec.url,
            final_url=spec.url,
            status_code=200,
            content_type="application/octet-stream",
            raw_bytes=b"binary",
        ),
    )
    crawler = (
        "from scripts.system.script_base import ScriptBase\n"
        "class GeneratedScript(ScriptBase):\n"
        "    def site_ai_record_view(self, *, script_id, url, capture_result, artifact_id):\n"
        "        return {'source_url': url, 'title': 'Title'}\n"
        "_SCRIPT = GeneratedScript()\n"
        "capture_url = _SCRIPT.capture_url\n"
    )
    root = _write_draft(
        tmp_path / "draft",
        "from webarchiver.script_api import capture_routed_url\n"
        "def incremental(ctx):\n"
        "    capture_routed_url('https://example.com/item.bin', force=True)\n",
        crawler_source=crawler,
    )

    report = _run(plan_db, root)

    item = report["plans"][0]
    assert item["passed"] is False
    assert item["issues"] == ["nested_record_capture_unsupported"]
    assert plan_db.query(GetCapture).count() == 0


def test_non_cooperative_plan_times_out(plan_db, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_DRAFT_PLAN_TIMEOUT_SECONDS", "0.02")
    root = _write_draft(
        tmp_path / "draft",
        "def incremental(ctx):\n    while True:\n        pass\n",
    )

    report = _run(plan_db, root)

    assert report["plans"][0]["status"] == "timed_out"
    assert report["plans"][0]["issues"] == ["timed_out"]


def test_plan_fails_closed_when_hard_watchdog_is_unavailable(
    plan_db,
    tmp_path,
    monkeypatch,
) -> None:
    root = _write_draft(
        tmp_path / "draft",
        "def incremental(ctx):\n    return None\n",
    )
    monkeypatch.setattr(draft_plan_gate.threading, "current_thread", object)

    report = _run(plan_db, root)

    assert report["plans"][0]["status"] == "failed"
    assert report["plans"][0]["issues"] == ["sandbox_failed"]


def test_entity_observation_failure_is_a_sandbox_failure(
    plan_db,
    tmp_path,
    monkeypatch,
) -> None:
    root = _write_draft(
        tmp_path / "draft",
        "def incremental(ctx):\n    return None\n",
    )
    monkeypatch.setattr(
        draft_plan_gate,
        "sqlalchemy_inspect",
        lambda _connection: (_ for _ in ()).throw(RuntimeError("inspect failed")),
    )

    report = _run(plan_db, root)

    assert report["plans"][0]["status"] == "failed"
    assert report["plans"][0]["issues"] == ["sandbox_failed"]
    assert "inspect failed" not in str(report)


def test_postgres_plan_search_path_listener_restores_public_fallback() -> None:
    statements: list[str] = []

    class _Connection:
        def execute(self, statement) -> None:
            statements.append(str(statement))

    listener = draft_plan_gate._draft_plan_search_path_listener(
        "trial_draft_plan_0123456789abcdef"
    )
    connection = _Connection()
    listener(None, None, connection)
    listener(None, None, connection)

    assert statements == [
        "SET LOCAL search_path TO trial_draft_plan_0123456789abcdef, public",
        "SET LOCAL search_path TO trial_draft_plan_0123456789abcdef, public",
    ]


@pytest.mark.parametrize("value", [0, -1, 1_753_401_600])
def test_crawl_time_accepts_only_non_bool_integers(value) -> None:
    assert draft_plan_gate._is_crawl_time(value)


@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        1_753_401_600.0,
        "1753401600",
        "2026-07-26T00:00:00Z",
        datetime(2026, 7, 26, tzinfo=UTC),
        None,
    ],
)
def test_crawl_time_rejects_non_integer_values(value) -> None:
    assert not draft_plan_gate._is_crawl_time(value)


def test_entity_classifier_requires_authored_identity_and_crawl_time() -> None:
    assert draft_plan_gate._is_entity_row(
        {
            "entity_id": "1",
            "fetched_at": 1_753_401_600,
            "title": "Title",
        }
    )
    assert not draft_plan_gate._is_entity_row(
        {
            "id": 1,
            "fetched_at": 1_753_401_600,
            "title": "Title",
        }
    )
    assert not draft_plan_gate._is_entity_row(
        {"entity_id": "1", "published_at": "then", "title": "Title"}
    )
    assert not draft_plan_gate._is_entity_row(
        {"entity_id": "1", "fetched_at": "now", "title": "Title"}
    )
    assert not draft_plan_gate._is_entity_row(
        {
            "entity_id": "1",
            "fetched_at": "2026-07-26T00:00:00Z",
            "title": "Title",
        }
    )


def test_cleanup_failure_forces_gate_failure(plan_db, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(SQLITE_EVALUATION_ENV_FLAG, "1")
    root = _write_draft(
        tmp_path / "draft",
        "def incremental(ctx):\n"
        "    ctx.ensure_custom_table('entities', "
        "{'entity_id': 'text', 'fetched_at': 'int', 'title': 'text'})\n"
        "    ctx.write_custom_rows('entities', "
        "[{'entity_id': 'item-1', 'fetched_at': 1_753_401_600, "
        "'title': 'Title'}])\n",
    )
    monkeypatch.setattr(
        draft_plan_gate,
        "remove_trial_artifact_storage",
        lambda _schema: (_ for _ in ()).throw(RuntimeError("cleanup failed")),
    )

    report = _run(plan_db, root)

    assert report["passed"] is False
    assert "sandbox_failed" in report["issues"]
