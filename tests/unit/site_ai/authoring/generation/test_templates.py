from __future__ import annotations

from aichiver.site_ai.authoring.generation.templates import TEMPLATE_NAMES, load_template


def test_all_package_templates_use_the_route_contract() -> None:
    expected = {
        "minimal": {"router.py", "lifecycle.py", "site.py"},
        "standard": {
            "router.py",
            "lifecycle.py",
            "default_site.py",
            "no_fetch_site.py",
        },
    }
    for name in TEMPLATE_NAMES:
        tree = load_template(name)
        paths = {entry.path for entry in tree.entries}
        assert {"router.py", "lifecycle.py"} <= paths
        assert b"def route(ctx, url" in tree.get("router.py").data
        assert b"def run(" not in tree.get("router.py").data
        assert b"LIMITS" not in tree.get("lifecycle.py").data
        if name in expected:
            assert paths == expected[name]


def test_full_template_contains_optional_runtime_surfaces() -> None:
    tree = load_template("full")
    paths = {entry.path for entry in tree.entries}
    assert {
        "periodic.py",
        "frontend.py",
        "frontend/index.html",
        "handlers/default_site.py",
        "jobs/refresh.py",
    } <= paths
    assert b"TASKS" in tree.get("periodic.py").data
    assert b"__SITE_AI_FRONTEND_BASE__/" in tree.get("frontend/index.html").data
