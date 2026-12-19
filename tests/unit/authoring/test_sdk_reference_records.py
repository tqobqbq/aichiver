"""Authoring experiment regression: module help includes usable record shapes."""
import json

import httpx

from aichiver.authoring.sdk_reference import sdk_help, sdk_reference
from aichiver.infra.http import DirectHttpClient
from tests.helpers.sdk_host import capabilities, sdk_call


def test_module_help_exposes_mapping_and_attribute_record_contracts():
    accounts = sdk_reference("auth")
    assert accounts["types"]["types.AccountInfo"].startswith("dict {")
    assert "name:" in accounts["types"]["types.AccountInfo"]
    assert "value['field']" in accounts["record_access"]
    periodic = sdk_reference("periodic")
    assert "enabled:" in periodic["types"]["types.PeriodicPlanView"]
    assert not periodic["types"]["types.PeriodicPlanView"].startswith("dict ")
    assert "value.field" in periodic["record_access"]


def test_qualified_help_only_includes_records_used_by_that_function():
    accounts = sdk_reference("auth.list_accounts")
    assert set(accounts["types"]) == {"types.AccountInfo"}
    assert "types.Credentials" in sdk_reference("auth")["types"]


def test_http_request_help_exposes_local_rules_and_shared_quota():
    help = sdk_help(["http.request"])
    assert "aisolver.Solver" in help["interfaces"]["http.request"]
    assert "types.FetchRequest" in help["interfaces"]
    assert "types.FetchedResponse.decoded_body" in help["interfaces"]
    result = help["interfaces"]["types.HttpResult"]
    assert "original: FetchedResponse" in result and "response: requests.Response" in result
    assert "_response" not in result
    guide = help["details"]["http.request"]
    for token in ("params=", "json=", "data=", "files=", "content=", "body=", "content_type=",
                  "headers=", "cookies=", "auth=", "proxy_route=", "proxy_url=", "timeout=",
                  "timeout_seconds=", "follow_redirects=True", "extensions", "delay_seconds=",
                  "challenge_provider", "permission_denied", "Solver()", "add_rule", "max_rounds"):
        assert token in guide
    assert "RateLimitDeferred" in help["quota"]


def test_http_help_shows_only_relevant_deployment_defaults(monkeypatch):
    setting = "AICHIVER_AUTHORING_VALIDATION_SETTINGS_JSON"
    monkeypatch.delenv(setting, raising=False)
    defaults = sdk_help(["http"])["http_defaults"]
    assert defaults["timeout_seconds_per_phase"] == 20
    assert defaults["apex_windows"] == ((30, 30), (3600, 500), (86400, 1500))
    assert defaults["request_costs"] == {"document_or_extensionless": 10, "known_asset_extension": 1}
    monkeypatch.setenv(setting, json.dumps({
        "default_request_timeout_seconds": 7.5,
        "crawl_apex_rate_limit_windows": [[60, 200]],
        "site_ai_package_store_root": "private-path-sentinel",
    }))
    reference = sdk_help(["http.request"])
    assert reference["http_defaults"]["timeout_seconds_per_phase"] == 7.5
    assert reference["http_defaults"]["apex_windows"] == [[60, 200]]
    assert "private-path-sentinel" not in json.dumps(reference)
    assert "http_defaults" not in sdk_help(["db"])


def test_http_help_example_keeps_original_and_charges_each_sdk_request():
    reference = sdk_help(["http"], detail=True)
    example = reference["details"]["http.request"].split("```python\n")[1].split("```")[0]
    namespace = {}
    exec(example, namespace)  # noqa: S102 - the SDK's own static example
    url, index = "https://example.org/", "https://example.org/index.json"
    charged = []

    def respond(request):
        for key, value in reference["http_defaults"]["headers"].items():
            assert request.headers[key] == value
        if str(request.url) == url:
            return httpx.Response(200, headers={"X-Index": "v2"}, stream=httpx.ByteStream(b"listing"))
        return httpx.Response(200, headers={"Content-Type": "application/json"},
                              stream=httpx.ByteStream(b'{"page": 1}'))

    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as raw,
        DirectHttpClient(raw).operation(None, reserve_request=charged.append) as client,
        sdk_call(capabilities(http=client)),
    ):
        result = namespace["read_index"](url, index)
    assert charged == [url, index + "?page=1"]
    assert result.original.body == b"listing"
    assert result.response.json() == {"page": 1}


def test_all_public_records_can_be_described_including_builtin_exception_constructors():
    from aichiver.authoring.sdk_reference import _record_types

    for name in _record_types():
        reference = sdk_reference(f"types.{name}")
        assert f"types.{name}" in reference["interfaces"]
    assert sdk_reference("types.ContentDecodingError")["interfaces"]["types.ContentDecodingError"] == "(*args)"


def test_testing_help_exposes_operations_without_host_setup():
    reference=sdk_reference('testing')
    assert 'testing.sandbox' in reference['interfaces']
    assert 'packfile_bytes' in reference['details']['testing.Sandbox.storage_stats']
    assert 'scheduler' in reference['details']['testing.Sandbox.call']
    assert 'application data' in reference['semantics']
    assert set(sdk_reference('testing.Sandbox.frontend')['interfaces'])=={'testing.Sandbox.frontend'}


def test_compact_help_keeps_delay_ranges_and_reentry_tools():
    help = sdk_help(["site", "periodic", "testing"])
    assert "retry_after_seconds is a float" in help["quota"]
    assert "math.ceil" in help["quota"] and "testing.Sandbox.defer_http" in help["quota"]
    assert "testing.Sandbox.defer_http" in help["interfaces"]
    for record, limit in (("ProcessUrlResult", 86400), ("PeriodicResult", 2147483647)):
        name = f"types.{record}.deferred"
        assert "*, retry_after_seconds:" in help["interfaces"][name]
        assert f"1..{limit} seconds" in help["details"][name]
    assert "quota" not in sdk_help(["db"])
    assert "testing.Sandbox.sql" not in sdk_help(["testing.Sandbox.defer_http"])["interfaces"]
    assert "testing.sandbox" not in help["details"]
    example = sdk_help(["testing.sandbox"])["details"]["testing.sandbox"]
    assert "with test.defer_http(" in example and "test.restart()" in example
