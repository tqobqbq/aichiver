"""End-to-end live-fixture pipeline smoke: scripted agent, real pixiv fetches.

Drives run_agent_generation with WEBARCHIVER_SITE_AI_LIVE_EXPLORE=1 against one
scripted autonomous build turn. The turn explores through the real MCP tool
executor (live fetches through the 10808 proxy land real captures), authors the
codec/package/plan in the host-granted draft, and returns one build envelope.
The harness then evaluates staging and runs the live execution stage.

Run inside the repo:  python3 scripts/dev_live_smoke.py
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO))

from webarchiver.runtime_safety import disable_sqlalchemy_cext_runtime

disable_sqlalchemy_cext_runtime(os.environ)

WORKSPACE = Path("/tmp/wa-live-smoke")
PROXY = "http://127.0.0.1:10808"
ENTRIES = [
    "https://www.pixiv.net/novel/show.php?id=28452591",
    "https://www.pixiv.net/novel/show.php?id=24842095",
]


def main() -> int:
    if WORKSPACE.exists():
        shutil.rmtree(WORKSPACE)
    WORKSPACE.mkdir(parents=True)
    scripts_root = WORKSPACE / "scripts"
    os.environ.update(
        {
            "WEBARCHIVER_DATABASE_URL": f"sqlite+pysqlite:///{WORKSPACE}/smoke.sqlite3",
            "WEBARCHIVER_LOCAL_ARTIFACT_ROOT": str(WORKSPACE / "artifacts"),
            "WEBARCHIVER_SCRIPTS_ROOT": str(scripts_root),
            "WEBARCHIVER_GENERATED_SCRIPTS_DIR": str(scripts_root / "generated"),
            "WEBARCHIVER_SITE_AI_RUN_ROOT": str(WORKSPACE / "agent-runs"),
            "WEBARCHIVER_SITE_AI_LIVE_EXPLORE": "1",
            "WEBARCHIVER_SITE_AI_LIVE_MAX_FETCHES": "8",
            "WEBARCHIVER_SITE_AI_LIVE_MIN_INTERVAL_SECONDS": "1.5",
            "WEBARCHIVER_PROXY_POOL_ENABLED": "true",
            "WEBARCHIVER_DEFAULT_PLAYWRIGHT_TIMEOUT_SECONDS": "90",
            "HTTP_PROXY": PROXY,
            "HTTPS_PROXY": PROXY,
            "http_proxy": PROXY,
            "https_proxy": PROXY,
        }
    )
    from webarchiver.settings import get_settings

    get_settings.cache_clear()

    from webarchiver.db.enums import ScriptStatus
    from webarchiver.db.models import ApexDomain, CrawlerScript, GetCapture, GetUrl, ProxyEndpoint
    from webarchiver.db.session import Base, build_session_factory
    from webarchiver.storage.shared import get_or_create_url
    from webarchiver.site_ai.agent_lease import ControlEnvelope, FinishArtifacts
    from webarchiver.site_ai.contracts import LiveCheck, TemplateContract
    from webarchiver.site_ai.codec_governance import prepare_codec_template
    from webarchiver.site_ai.template_tree.codec import from_codec_html
    from webarchiver.site_ai.agent_supervisor import AgentTurnResult
    from webarchiver.site_ai.mcp_meta import SiteAiMetaTools, dispatch_meta_tool
    from webarchiver.site_ai.tools import SiteAiToolContext
    from webarchiver.storage.factory import build_artifact_storage

    engine, factory = build_session_factory(os.environ["WEBARCHIVER_DATABASE_URL"])
    Base.metadata.create_all(engine)
    db = factory()
    db.add(
        CrawlerScript(
            id=0,
            script_path=str(REPO / "scripts/system/baseline_script_base.py"),
            status=ScriptStatus.ACTIVE,
            is_active=True,
        )
    )
    db.add(
        ProxyEndpoint(
            proxy_url=PROXY,
            label="smoke-route",
            enabled=True,
            health="unknown",
        )
    )
    db.flush()
    for url in ENTRIES:
        get_or_create_url(db, url)
    apex = db.query(ApexDomain).filter(ApexDomain.apex_hostname == "pixiv.net").one()
    db.commit()
    apex_id = int(apex.id)
    print(f"seeded apex pixiv.net id={apex_id}")

    turn_log: list[str] = []

    def scripted_agent_turn(
        *,
        phase: str,
        sandbox: str,
        cwd,
        resume_session,
        prompt: str,
        output_schema,
        add_dirs=None,
        mcp_env=None,
        timeout=None,
        model=None,
    ) -> AgentTurnResult:
        turn_log.append(phase)
        if resume_session:
            print(f"  RESUME issues prompt: {str(prompt)[:2000]}")
        if phase != "build":
            raise RuntimeError(f"autonomous smoke expected build, got {phase!r}")
        meta = SiteAiMetaTools(
            SiteAiToolContext(
                db=db,
                apex_domain_id=apex_id,
                apex_hostname="pixiv.net",
                phase="build",
                storage=build_artifact_storage(),
            )
        )
        tool_counts: dict[str, int] = {"list_fetch_routes": 1}
        routes = dispatch_meta_tool(meta, "list_fetch_routes", {})
        if routes.get("status") != "ok":
            raise RuntimeError(f"route listing failed: {routes}")
        route_id = str(routes.get("default_route_id") or "direct")
        for url in ENTRIES:
            result = dispatch_meta_tool(
                meta,
                "fetch_live_url",
                {"url": url, "transport": "http", "route_id": route_id},
            )
            if result.get("status") != "ok" and route_id != "direct":
                routes = dispatch_meta_tool(meta, "list_fetch_routes", {})
                tool_counts["list_fetch_routes"] += 1
                route_id = "direct"
                result = dispatch_meta_tool(
                    meta,
                    "fetch_live_url",
                    {"url": url, "transport": "http", "route_id": route_id},
                )
                tool_counts["fetch_live_url"] = tool_counts.get("fetch_live_url", 0) + 1
            print(f"  explore http {result.get('http_status')} capture={result.get('capture_id')} {url[:80]}")
            tool_counts["fetch_live_url"] = tool_counts.get("fetch_live_url", 0) + 1
            if result.get("status") != "ok":
                raise RuntimeError(f"live fetch failed: {result}")
        notes = dispatch_meta_tool(
            meta,
            "update_notes",
            {"content": "# Smoke notes\n- pixiv tag pages are Next.js; ajax JSON carries content."},
        )
        print(f"  notes -> {notes.get('status')} {notes.get('path')}")
        tool_counts["update_notes"] = 1

        # The host has already granted the isolated draft. Continue in this
        # same autonomous build turn through codec induction and authoring.
        lease_root = None
        run_root = Path(os.environ["WEBARCHIVER_SITE_AI_RUN_ROOT"])
        for candidate in sorted(run_root.glob("*/drafts/*")):
            if candidate.is_dir():
                lease_root = candidate
        if lease_root is None:
            raise RuntimeError("no draft root found")
        write_meta = SiteAiMetaTools(
            SiteAiToolContext(
                db=db,
                apex_domain_id=apex_id,
                apex_hostname="pixiv.net",
                phase="build",
                storage=build_artifact_storage(),
                package_path=str(lease_root),
            )
        )
        evidence = dispatch_meta_tool(write_meta, "inspect_apex_evidence", {})
        if evidence.get("status") != "ok" or not evidence.get("ready_for_induction"):
            raise RuntimeError(f"build evidence not ready: {evidence}")
        capture_ids = [int(item) for item in evidence["html_capture_ids"]]
        number = "0"
        if not (lease_root / f"{number}.codec.html").is_file():
            induced = dispatch_meta_tool(
                write_meta,
                "induce_page_codec",
                {"capture_ids": capture_ids, "output_path": f"{number}.codec.html"},
            )
            print(f"  induced codec status={induced.get('status')} chars={induced.get('codec_chars')} captures={capture_ids}")
            if induced.get("status") != "ok":
                raise RuntimeError(f"induction failed: {json.dumps(induced)[:500]}")
        validated = dispatch_meta_tool(
            write_meta,
            "validate_codec",
            {"codec_path": f"{number}.codec.html", "capture_ids": capture_ids},
        )
        print(f"  validate status={validated.get('status')}")
        # A real model renames fields from evidence; the deterministic smoke
        # sets the minimal semantic contract through the same structured tool.
        semantic = dispatch_meta_tool(
            write_meta,
            "edit_codec_contract",
            {
                "codec_path": f"{number}.codec.html",
                "page_type": "novel-page",
                "contract": {
                    "record_schema": {
                        "record_type": "novel-page",
                        "required_fields": ["source_url", "title"],
                        "optional_fields": [],
                        "key_fields": ["source_url"],
                    },
                    "semantic_policy": {"useful_data": ["title"]},
                },
            },
        )
        print(f"  semantic contract status={semantic.get('status')} page_type={semantic.get('page_type')}")
        if semantic.get("status") != "ok":
            print("  semantic error:", json.dumps(semantic, ensure_ascii=False)[:1200])
            raise RuntimeError("semantic contract edit failed")
        validated = dispatch_meta_tool(
            write_meta,
            "validate_codec",
            {"codec_path": f"{number}.codec.html", "capture_ids": capture_ids},
        )
        print(f"  revalidate status={validated.get('status')}")
        # Deterministic stand-in for the model's semantic pass: keep title as
        # the useful leaf and mark every other reviewable generic leaf as
        # confirmed boilerplate (non-stored) through the structured tool.
        artifacts_decl = {
            "scripts": [f"{number}.py"],
            "codecs": [f"{number}.codec.html"],
            "router": "router.py",
            "supersedes": {},
            "plans": {},
            "live_checks": [
                {
                    "url": ENTRIES[0],
                    "page_type": "novel-page",
                    "page_role": "other",
                    "crawler": f"{number}.py",
                    "source_capture_ids": capture_ids,
                    "record_types": ["novel-page"],
                    "required_fields": ["source_url", "title"],
                }
            ],
            "knowledge": {"updated_topics": ["candidate/general.md"]},
        }
        for _repair_round in range(6):
            draft_report = dispatch_meta_tool(
                write_meta, "validate_draft", {"artifacts": artifacts_decl}
            )
            targets = draft_report.get("semantic_review_targets") or {}
            flagged = {
                str(field)
                for names in targets.values()
                for field in (names or [])
                if str(field) != "title"
            }
            if draft_report.get("status") == "ok" or not flagged:
                break
            # Hole numbering is positional and shifts after each edit, so
            # resolve exact paths from the current codec text each round and
            # opaque every flagged leaf in one atomic call.
            current = from_codec_html(
                (lease_root / f"{number}.codec.html").read_text(encoding="utf-8")
            )

            def hole_paths(template):
                out = []

                def visit(node, prefix):
                    for part in node.parts:
                        if isinstance(part, str):
                            continue
                        path = f"{prefix}/{part.field}" if prefix else part.field
                        out.append((path, part))
                        for child in (part.item, part.separator, part.body):
                            if child is not None:
                                visit(child, path)
                        for arm_name, arm in part.arms or ():
                            visit(arm, f"{path}/{arm_name}")

                visit(template, "")
                return out

            actions = []
            for path, hole in hole_paths(current):
                leaf = path.rsplit("/", 1)[-1]
                base = leaf.rsplit("_", 1)[0] if leaf.rsplit("_", 1)[-1].isdigit() else leaf
                if (
                    hole.stored
                    and not hole.opaque
                    and hole.field != "title"
                    and (leaf in flagged or base in {f.rsplit("_", 1)[0] for f in flagged} or leaf.startswith(("meta_content", "link_href", "a_href", "script", "sc-")))
                ):
                    actions.append({"action": "opaque", "field": path})
            if not actions:
                break
            edited = dispatch_meta_tool(
                write_meta,
                "edit_codec_contract",
                {
                    "codec_path": f"{number}.codec.html",
                    "field_actions": actions[:64],
                },
            )
            print(
                f"  boilerplate pass: {len(actions[:64])} holes -> {edited.get('status')}"
            )
            if edited.get("status") != "ok":
                print("  edit error:", json.dumps(edited, ensure_ascii=False)[:400])
                break
        scaffold = (
            "from pathlib import Path as _Path\n"
            "from scripts.system.site_script_base import SiteScript\n"
            "class Crawler(SiteScript):\n"
            "    package_dir = str(_Path(__file__).resolve().parent)\n"
            "    script_provenance_path = str(_Path(__file__).resolve())\n"
            "    codec_records = True\n"
            "_SCRIPT = Crawler()\n"
            "simulate_schema = _SCRIPT.simulate_schema\n"
            "apply_schema = _SCRIPT.apply_schema\n"
            "receive_url = _SCRIPT.receive_url\n"
            "capture_url = _SCRIPT.capture_url\n"
            "analyze_html = _SCRIPT.analyze_html\n"
            "render_url = _SCRIPT.render_url\n"
            "render_capture = _SCRIPT.render_capture\n"
        )
        (lease_root / f"{number}.py").write_text(scaffold, encoding="utf-8")
        # The codec compiler is authoritative for the generated record schema.
        # Build the live check from that contract instead of assuming a site or
        # crawler-specific record type/field set.
        template = prepare_codec_template(
            from_codec_html(
                (lease_root / f"{number}.codec.html").read_text(encoding="utf-8")
            ),
            apex_hostname=apex.apex_hostname,
        )
        contract = TemplateContract.from_template(template)
        schema = contract.record_schema
        if hasattr(schema, "record_type"):
            record_types = [str(schema.record_type)]
            required_fields = [str(field) for field in schema.required_fields]
            page_type = str(schema.record_type)
        else:
            forms = getattr(schema, "oneof_forms", {})
            record_types = sorted(str(name) for name in forms)
            required_sets = [set(str(field) for field in item.required_fields) for item in forms.values()]
            common_required = set.intersection(*required_sets) if required_sets else set()
            required_fields = sorted(common_required) or ["source_url"]
            page_type = "record"
        print(
            f"generated contract record_types={record_types} "
            f"required_fields={required_fields}"
        )
        router = (
            "from urllib.parse import urlsplit\n"
            "def route_url(url):\n"
            "    parts = urlsplit(url)\n"
            "    host = (parts.hostname or '').lower()\n"
            "    if parts.scheme not in ('http', 'https'):\n"
            "        return ''\n"
            "    if host not in ('www.pixiv.net', 'pixiv.net'):\n"
            "        return ''\n"
            "    if parts.path == '/novel/show.php':\n"
            f"        return '{number}.py'\n"
            "    return ''\n"
        )
        (lease_root / "router.py").write_text(router, encoding="utf-8")
        plans = (
            "import json\n"
            "from datetime import datetime, timezone\n"
            "from webarchiver.script_api import fetch_http, plan_progress, reserve_rate_limit, store_artifact, submit_urls, table_ensure, table_insert, table_select\n"
            "TAG = '\\u30de\\u30ea\\u30a2\\u69d8\\u304c\\u307f\\u3066\\u308b'\n"
            "API = 'https://www.pixiv.net/ajax/search/novels/' + TAG + '?word=' + TAG + '&order=date_d&mode=all&p=1&s_mode=s_tag_full&lang=ja'\n"
            "def refresh_novels(ctx):\n"
            "    decision = reserve_rate_limit(API)\n"
            "    if not decision.allowed:\n"
            "        return {'status': 'rate_limited'}\n"
            "    response = fetch_http(API, headers={'Referer': 'https://www.pixiv.net/'})\n"
            "    plan_progress()\n"
            "    payload = json.loads(response.body.decode('utf-8'))\n"
            "    items = ((payload.get('body') or {}).get('novel') or {}).get('data') or []\n"
            "    now = datetime.now(timezone.utc).isoformat()\n"
            "    artifact_id = store_artifact(\n"
            "        json.dumps({'fetched_at': now, 'items': items[:10]}, ensure_ascii=False).encode('utf-8'),\n"
            "        'application/json; charset=utf-8',\n"
            "    )\n"
            "    table_ensure('novel_seen', [('novel_id', 'text'), ('seen_at', 'text')])\n"
            "    known = {row.get('novel_id') for row in table_select('novel_seen', limit=1000)}\n"
            "    fresh = [str(item.get('id')) for item in items[:10] if str(item.get('id')) not in known]\n"
            "    if fresh:\n"
            "        table_insert('novel_seen', [{'novel_id': novel_id, 'seen_at': now} for novel_id in fresh])\n"
            "    submitted = submit_urls(\n"
            "        ['https://www.pixiv.net/novel/show.php?id=' + novel_id for novel_id in fresh[:5]]\n"
            "    )\n"
            "    return {'status': 'ok', 'artifact_id': artifact_id, 'new_ids': len(fresh), 'submitted': len(submitted), 'total_seen': len(items)}\n"
        )
        (lease_root / "plans.py").write_text(plans, encoding="utf-8")
        envelope = ControlEnvelope(
            phase="build",
            action="finish",
            reason="smoke: authored scaffold crawler, router, and JSON-API plan",
            artifacts=FinishArtifacts(
                scripts=[f"{number}.py"],
                codecs=[f"{number}.codec.html"],
                router="router.py",
                supersedes={},
                plans={"plans.py:refresh_novels": 3600},
                live_checks=[
                    LiveCheck(
                        url=ENTRIES[0],
                        page_type=page_type,
                        crawler=f"{number}.py",
                        source_capture_ids=capture_ids,
                        record_types=record_types,
                        required_fields=required_fields,
                        min_records=1,
                        reason="representative generated-contract detail capture",
                    )
                ],
                knowledge={"updated_topics": ["candidate/general.md"]},
            ),
        )
        return AgentTurnResult(
            envelope=envelope,
            session_id="smoke-build",
            metrics={
                "phase": "build",
                "tool_call_count": sum(tool_counts.values()) + 4,
                "tool_name_counts": {
                    **tool_counts,
                    "inspect_apex_evidence": 1,
                    "induce_page_codec": 1,
                    "validate_codec": 1,
                    "file_change": 1,
                },
                "usage": {"input_tokens": 0, "output_tokens": 0},
            },
        )

    from webarchiver.site_ai.agent_generation import run_agent_generation

    def scripted_generation(inner_db, **kwargs):
        kwargs.pop("agent_turn", None)
        return run_agent_generation(
            inner_db,
            agent_turn=scripted_agent_turn,
            **kwargs,
        )

    from webarchiver.site_ai.service import SiteAiCrawlerGenerationService

    started = time.perf_counter()
    service = SiteAiCrawlerGenerationService(agent_generation_fn=scripted_generation)
    try:
        service_result = service.request_generation_for_apex(db, apex_hostname="pixiv.net")
    except Exception as exc:
        print(f"GENERATION FAILED after {time.perf_counter() - started:.1f}s: {type(exc).__name__}: {exc}")
        raise
    print(
        f"service status={service_result.get('status')} in {time.perf_counter() - started:.1f}s; "
        f"turns={turn_log} package={service_result.get('site_package_id')}"
    )
    if service_result.get("status") != "staging":
        print(json.dumps({k: str(v)[:300] for k, v in service_result.items()}, indent=2, ensure_ascii=False))
        return 1

    # Live execution stage: run the staged package + plans against real pixiv.
    sys.path.insert(0, str(REPO / "scripts"))
    import argparse

    import benchmark_site_ai_codex as benchmark

    exec_args = argparse.Namespace(proxy=PROXY, live_execution_url=[])
    live_execution = benchmark.run_live_execution(
        db,
        paths=None,
        apex_hostname="pixiv.net",
        service_result=service_result,
        args=exec_args,
        passive_entry_capture_ids=(),
    )
    print("live_execution:")
    print(
        json.dumps(
            {
                k: live_execution.get(k)
                for k in (
                    "status",
                    "passed",
                    "reason",
                    "issues",
                    "error_kind",
                    "message",
                    "execution_urls",
                    "captures",
                    "plan_runs",
                    "live_check_coverage",
                    "crawl_plans",
                    "stored_record_count",
                    "records_have_timestamps",
                )
            },
            indent=2,
            ensure_ascii=False,
            default=str,
        )
    )
    sample = live_execution.get("sample_record")
    if isinstance(sample, dict):
        compact = json.dumps(sample, ensure_ascii=False)[:600]
        print(f"sample_record: {compact}")
    return 0 if live_execution.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
