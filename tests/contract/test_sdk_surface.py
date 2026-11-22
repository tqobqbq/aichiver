from __future__ import annotations

import json
import inspect
from pathlib import Path
import subprocess
import sys

import site_package_sdk as sdk


ROOT = Path(__file__).resolve().parents[2]


def _loaded_modules(import_statement):
    result = subprocess.run(
        [sys.executable, "-c", f"import sys, json; {import_statement}; print(json.dumps(sorted(sys.modules)))"],
        cwd=ROOT, check=True, capture_output=True, text=True,
    )
    return set(json.loads(result.stdout))


def test_sdk_import_defers_all_runtime_and_parsing_dependencies():
    loaded = _loaded_modules("import site_package_sdk")
    assert not any(name.startswith(("aichiver.", "selectolax.", "playwright.", "sqlalchemy.")) for name in loaded)
    assert "site_package_sdk.site" not in loaded
    assert "site_package_sdk.state" not in loaded


def test_default_script_import_defers_optional_features_and_pipeline_construction():
    loaded = _loaded_modules("from site_package_sdk import DefaultSiteScript")
    assert not any(name.startswith((
        "site_package_sdk.template_tree", "playwright", "aichiver.parsing",
        "aichiver.learning.model", "aichiver.learning.discovery",
        "aichiver.packages.frontend",
    )) for name in loaded)
    assert "site_package_sdk.pipelines.process_url" not in loaded


def test_every_declared_sdk_export_is_available():
    assert len(sdk.__all__) == len(set(sdk.__all__))
    for name in sdk.__all__:
        assert name in dir(sdk)
        assert getattr(sdk, name) is not None
    assert {
        "DefaultSiteScript", "archive", "browser", "current", "db", "http",
        "learning", "packages", "periodic", "urls",
        "ProcessUrlResult", "CaptureRef", "HookChain", "template_tree",
        "parse_html", "strict_json_loads", "readable_text_preview",
        "normalize_request_identity",
    } <= set(sdk.__all__)
    # Host capabilities are module functions of the current call; there is no ctx.
    assert not {
        "Archive", "HttpClient", "BrowserClient", "Urls", "Learning",
        "PeriodicControl", "PackageRegistry", "readable_text_and_signal", "LearningFamilyLineage",
        "normalize_http_body_identity", "render_http_content_type", "url_blacklist",
    } & set(sdk.__all__)


def test_async_modules_expose_all_sync_public_functions():
    from site_package_sdk import aio
    from site_package_sdk.rpc import RemoteFunction

    for name in aio.__all__:
        sync = getattr(sdk, name)
        async_module = getattr(aio, name)
        functions = {
            key for key in sync.__all__
            if isinstance(getattr(sync, key), RemoteFunction) or inspect.isfunction(getattr(sync, key))
        }
        assert functions == set(vars(async_module)), name


def test_sdk_exposes_reusable_parsing_identity_and_template_tree_tools():
    html = "<article><h1>Example</h1><p>Hello</p></article>"
    assert sdk.parse_html(html).css_first("h1").text() == "Example"
    assert sdk.readable_text_preview(html) == "Example Hello"
    assert sdk.strict_json_loads('{"items":[1,2]}') == {"items": [1, 2]}
    assert sdk.canonical_wire_url("https://EXAMPLE.com/") == "https://example.com/"
    tree = sdk.template_tree
    template = tree.Template(parts=["<p>", tree.Hole(field="body"), "</p>"])
    page = tree.render(template, {"body": "example"})
    assert tree.extract(template, page) == {"body": "example"}
