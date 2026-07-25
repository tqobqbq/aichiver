from pathlib import Path

from webarchiver.script_runtime.loader import clear_script_module_cache, load_script_module


def test_can_load_domain_script_module() -> None:
    path = Path(__file__).resolve().parents[2] / "scripts" / "domain" / "example_com.py"
    module = load_script_module(str(path))
    assert hasattr(module, 'capture_url')
    assert hasattr(module, 'render_view')
    assert hasattr(module, 'render_capture')
    report = module.__webarchiver_contract_report__
    assert report["status"] == "valid"
    assert report["contract_kind"] == "crawler_script"
    assert report["hooks"]["capture_url"] is True
    assert report["hooks"]["render_view"] is True
    assert report["hooks"]["render_capture"] is True
    assert "capture_url" in report["callable_hooks"]
    assert report["missing_required_hooks"] == []
    assert report["entrypoints"]["schema"] == {"simulate_schema": True, "apply_schema": True}
    assert report["entrypoints"]["capture"] == {"capture_url": True, "analyze_html": True}
    assert report["render"]["primary_hook"] == "render_capture"
    assert report["ddl"] == {
        "declared_tables": ["example_com_records"],
        "simulate_schema_hook": True,
        "apply_schema_hook": True,
        "intent": "review_gated_custom_schema",
    }


def test_load_script_module_attaches_invalid_contract_report_for_non_script(tmp_path) -> None:
    script = tmp_path / "not_a_script.py"
    script.write_text("VALUE = 1\n", encoding="utf-8")

    module = load_script_module(str(script))

    assert module.__webarchiver_contract_report__ == {
        "profile": "webarchiver-script-contract-report-v2",
        "status": "invalid",
        "contract_kind": "unknown",
        "path": str(script.resolve(strict=False)),
        "hooks": {
            "run": False,
            "simulate_schema": False,
            "apply_schema": False,
            "capture_url": False,
            "analyze_html": False,
            "render_view": False,
            "render_capture": False,
            "render": False,
            "render_url": False,
            "get_record_by_url": False,
            "discover_urls": False,
            "receive_url": False,
            "route_url": False,
        },
        "callable_hooks": [],
        "required_hooks": [],
        "missing_required_hooks": [],
        "entrypoints": {
            "schema": {"simulate_schema": False, "apply_schema": False},
            "capture": {"capture_url": False, "analyze_html": False},
            "render": {
                "render_capture": False,
                "render_view": False,
                "render": False,
                "render_url": False,
                "get_record_by_url": False,
            },
            "discovery": {"discover_urls": False, "receive_url": False},
            "router": {"route_url": False},
        },
        "capabilities": {
            "policy_present": False,
            "policy_status": None,
            "requested": [],
            "runtime_mode": None,
            "runtime_decision": None,
            "failures": [],
        },
        "capability_policy_present": False,
        "requested_capabilities": [],
        "ddl": {
            "declared_tables": [],
            "simulate_schema_hook": False,
            "apply_schema_hook": False,
            "intent": "none_declared",
        },
        "render": {
            "primary_hook": None,
            "available_hooks": [],
            "storage_backed_required": False,
        },
        "issues": ["no known WebArchiver hooks are callable"],
    }


def test_script_contract_report_accepts_route_package_router(tmp_path) -> None:
    script = tmp_path / "router.py"
    script.write_text("def route_url(url):\n    return '0.py'\n", encoding="utf-8")

    module = load_script_module(str(script))
    report = module.__webarchiver_contract_report__

    assert report["status"] == "valid"
    assert report["contract_kind"] == "route_package_router"
    assert report["required_hooks"] == ["route_url"]
    assert report["missing_required_hooks"] == []
    assert report["entrypoints"]["router"] == {"route_url": True}


def test_script_contract_report_rejects_partial_crawler_contract(tmp_path) -> None:
    script = tmp_path / "partial.py"
    script.write_text("def capture_url(script_id, url):\n    return {}\n", encoding="utf-8")

    module = load_script_module(str(script))
    report = module.__webarchiver_contract_report__

    assert report["status"] == "invalid"
    assert report["contract_kind"] == "crawler_script"
    assert report["missing_required_hooks"] == [
        "simulate_schema",
        "apply_schema",
        "analyze_html",
        "render_capture",
    ]
    assert "missing required crawler_script hooks: simulate_schema, apply_schema, analyze_html, render_capture" in report["issues"]


def test_script_contract_report_rejects_legacy_capture_transport(tmp_path) -> None:
    script = tmp_path / "legacy_transport.py"
    script.write_text(
        "class Script:\n"
        "    def capture_transport(self, url):\n"
        "        return url\n"
        "_SCRIPT = Script()\n"
        "def simulate_schema(script_id): return {}\n"
        "def apply_schema(script_id): return {}\n"
        "def capture_url(script_id, url): return {}\n"
        "def analyze_html(script_id, capture_kind, capture_id): return {}\n"
        "def render_capture(capture_kind, capture_id): return ''\n",
        encoding="utf-8",
    )

    report = load_script_module(str(script)).__webarchiver_contract_report__

    assert report["status"] == "invalid"
    assert report["issues"] == [
        "capture_transport is unsupported; override typed request_transport instead"
    ]


def test_script_contract_requires_kind_aware_render_capture(tmp_path) -> None:
    script = tmp_path / "get_only_render.py"
    script.write_text(
        "def simulate_schema(script_id):\n    return {}\n"
        "def apply_schema(script_id):\n    return {}\n"
        "def capture_url(script_id, url):\n    return {}\n"
        "def analyze_html(script_id, capture_kind, capture_id):\n    return {}\n"
        "def render_view(capture_id):\n    return '<html></html>'\n",
        encoding="utf-8",
    )

    report = load_script_module(str(script)).__webarchiver_contract_report__

    assert report["status"] == "invalid"
    assert report["missing_required_hooks"] == ["render_capture"]


def test_load_script_module_caches_by_path_mtime_and_size(tmp_path) -> None:
    clear_script_module_cache()
    script = tmp_path / "cached.py"
    counter = tmp_path / "count.txt"
    script.write_text(
        "from pathlib import Path\n"
        f"p = Path({str(counter)!r})\n"
        "n = int(p.read_text() or '0') if p.exists() else 0\n"
        "p.write_text(str(n + 1))\n"
        "VALUE = n + 1\n",
        encoding="utf-8",
    )

    first = load_script_module(str(script))
    second = load_script_module(str(script))

    assert first is second
    assert first.VALUE == 1
    assert counter.read_text(encoding="utf-8") == "1"


def test_load_script_module_reloads_when_file_changes(tmp_path) -> None:
    clear_script_module_cache()
    script = tmp_path / "changing.py"
    base_ns = 1_700_000_000_000_000_000
    script.write_text("VALUE = 1\n", encoding="utf-8")
    script.touch()
    import os

    os.utime(script, ns=(base_ns, base_ns))
    first = load_script_module(str(script))

    script.write_text("VALUE = 2\n", encoding="utf-8")
    os.utime(script, ns=(base_ns + 1, base_ns + 1))
    second = load_script_module(str(script))

    assert first is not second
    assert first.VALUE == 1
    assert second.VALUE == 2


def test_router_atomic_replacement_is_visible_while_old_module_can_finish(tmp_path) -> None:
    import os

    from webarchiver.script_runtime.routing import RouteResolver

    clear_script_module_cache()
    package = tmp_path / "site_packages" / "7"
    package.mkdir(parents=True)
    router = package / "router.py"
    first_source = "def route_url(url):\n    return '1.py'\n"
    second_source = "def route_url(url):\n    return '2.py'\n"
    assert len(first_source) == len(second_source)
    fixed_ns = 1_700_000_000_000_000_000
    router.write_text(first_source, encoding="utf-8")
    os.utime(router, ns=(fixed_ns, fixed_ns))
    old_module = load_script_module(str(router))
    resolver = RouteResolver(tmp_path)

    assert resolver.resolve_path("https://example.com/one", 7).name == "1.py"

    replacement = package / ".router.py.new"
    replacement.write_text(second_source, encoding="utf-8")
    os.utime(replacement, ns=(fixed_ns, fixed_ns))
    os.replace(replacement, router)

    assert resolver.resolve_path("https://example.com/two", 7).name == "2.py"
    assert old_module.route_url("https://example.com/old-frame") == "1.py"


def test_new_router_selection_waits_for_publication_gate(tmp_path) -> None:
    import threading
    import time

    from webarchiver.application.plan_process import (
        begin_package_publication,
        finish_package_publication,
    )
    from webarchiver.script_runtime.routing import RouteResolver

    clear_script_module_cache()
    package = tmp_path / "site_packages" / "7"
    package.mkdir(parents=True)
    router = package / "router.py"
    router.write_text("def route_url(url):\n    return '1.py'\n", encoding="utf-8")
    resolver = RouteResolver(tmp_path)
    token = begin_package_publication(package, 7)
    selected: list[str] = []
    thread = threading.Thread(
        target=lambda: selected.append(
            resolver.resolve_path("https://example.com/new", 7).name
        )
    )
    try:
        thread.start()
        time.sleep(0.1)
        assert thread.is_alive()
        router.write_text("def route_url(url):\n    return '2.py'\n", encoding="utf-8")
    finally:
        finish_package_publication(package, 7, token)
    thread.join(timeout=2.0)

    assert not thread.is_alive()
    assert selected == ["2.py"]


def test_module_cache_evicts_least_recently_used_past_bound(tmp_path, monkeypatch) -> None:
    import sys
    from types import SimpleNamespace

    clear_script_module_cache()
    monkeypatch.setattr(
        "webarchiver.script_runtime.loader.get_settings",
        lambda: SimpleNamespace(script_module_cache_entries=2),
    )
    scripts = []
    for index in range(3):
        script = tmp_path / f"s{index}.py"
        script.write_text(f"VALUE = {index}\n", encoding="utf-8")
        scripts.append(script)

    first = load_script_module(str(scripts[0]))
    load_script_module(str(scripts[1]))
    load_script_module(str(scripts[0]))  # touch: s0 is now most recent, s1 is LRU
    load_script_module(str(scripts[2]))  # over capacity -> evicts s1

    assert load_script_module(str(scripts[0])) is first  # survived: recently used
    assert first.__name__ in sys.modules
    fresh_s1 = load_script_module(str(scripts[1]))  # was evicted -> re-executed module
    assert fresh_s1.VALUE == 1


def test_module_cache_eviction_releases_sys_modules_entry(tmp_path, monkeypatch) -> None:
    import sys
    from types import SimpleNamespace

    clear_script_module_cache()
    monkeypatch.setattr(
        "webarchiver.script_runtime.loader.get_settings",
        lambda: SimpleNamespace(script_module_cache_entries=1),
    )
    a = tmp_path / "a.py"
    a.write_text("VALUE = 'a'\n", encoding="utf-8")
    b = tmp_path / "b.py"
    b.write_text("VALUE = 'b'\n", encoding="utf-8")

    evicted = load_script_module(str(a))
    load_script_module(str(b))

    assert evicted.__name__ not in sys.modules
