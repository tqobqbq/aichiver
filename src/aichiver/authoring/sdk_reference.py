"""Focused authoring help from current SDK records and host call signatures."""
from __future__ import annotations

import inspect
import json
import os
from dataclasses import is_dataclass
from functools import cache
from typing import get_args, get_type_hints, is_typeddict

import site_package_sdk as sdk
from aichiver.capture.request_cost import DOCUMENT_REQUEST_COST, OTHER_REQUEST_COST
from aichiver.config import Settings
from aichiver.infra.http import DEFAULT_REQUEST_HEADERS
from aichiver.packages import rpc
from aichiver.packages.sdk_checks import implementation, public_signature
from site_package_sdk import current
from site_package_sdk.rpc import RemoteFunction

# Semantics of topics that are not SDK modules; a module topic shows its docstring.
_DETAILS = {
    "testing": """Import sandbox from aichiver.authoring.testing only in standalone evidence scripts.
Keep this host tool out of generated packages. By default sandbox(apexes={1: 'example.com'}) starts
fresh local PostgreSQL, copies no application data and runs prepare on the current candidate.
Ordinary calls commit. lifecycle validate rolls back business SQL only. restart() keeps committed data.
Replay fixtures and inject failures here at external I/O boundaries only. Network and quotas are real
unless controlled. Use defer_http() for quota exhaustion, sql() for readback, storage_stats() for
Artifact and file bytes, frontend() for Playwright. No automatic scheduling or publication.
Edit only between contexts. Save evidence before exit. See --api testing.sandbox for an example.""",
    "types": "SDK inputs and public result records, with fields/constructors and factory methods. Use keyword arguments for SDK inputs. A dict record uses value['field']; other records expose value.field. types.NAME is a help topic, not an import module; consume host-defined results without importing host code. They do not inherit third-party HTTP response conveniences.",
    "lifecycle": "lifecycle.py supplies prepare() and trial(), synchronous or async, returning None. prepare installs package-owned schema, rate limits and periodic plans idempotently. Validation imports every fixed entry, then runs prepare followed by trial in a one-shot Cell; activation runs prepare again. Transaction and rollback behavior is defined by --api db. The optional CLI --validate rolls back business SQL only; files, network, domain identity registration and quota reservations remain independent effects. Final submission validation commits prepare and trial in a writable snapshot before automatic publication of the validated commit. Snapshot data is discarded and never merged into production. External network effects are still real. Against the application database, trial uses genuine live or retained source evidence without SDK/transport replacement, artificial responses, fault injection or counter probes. Fixture replay and injected scenarios belong in the disposable --api testing sandbox. Trial coverage and fixture selection follow the supplied script design principles. --validate checks the rollback lifecycle; it does not activate a package or establish committed-call persistence and scheduler reentry. Keep those unverified when only this check has run.",
    "frontend": "frontend.json: {name: stable URL segment, static_root: package-relative directory containing index.html}. Publication replaces __SITE_AI_FRONTEND_BASE__/ only in committed HTML/CSS/JS with the revision-bound base. Dynamic JSON/HTML is not rewritten. Return package-relative paths in JSON; resolve them in the browser against this base (with shared ui.js: new URL(path, location.origin + base)). GET BASE_read/<path>?key=value invokes frontend.read(path=..., query={str:str}); repeated query keys keep the last value. Return RenderResult.html/json or RenderResult(bytes, media_type) for local business data/media, with 404 for missing data. read only reads retained data, without mutations or network, and may run beside other calls. POST BASE_action with same-origin application/json {action: 'function_name', payload: ...} invokes frontend.function_name(payload=...); read is reserved for the GET entry. It returns JSON or FrontendActionResult; writes commit by SDK stage; use db.transaction() for related SQL. No inline JS: put it in local .js files. CSP permits same-origin requests/assets, data/blob images, and local/blob media, but not eval. Registration and static assets publish with the exact package revision; obsolete dynamic revision returns 409, unavailable package 503. Frontend 5xx does not prove a write failed: inspect state before retrying. See --api types.RenderResult and --api types.FrontendActionResult.",
    "submission": "For creation or reuse, submit may declare bind_apexes: additional hostnames to route to this package. The host normalizes them to registrable domains, ignores duplicates, the job's own apex and domains already bound to this package, and rejects invalid names, public suffixes, IPs, blacklisted domains and active authoring conflicts. Submission registers missing apex identities using package 0 and stores only apex/package IDs in the binding plan. These identities exist before validation and remain if the candidate is rejected; registration does not change routing. The validated bindings take effect only after prepare in the activation transaction. Entries whose routing or eligibility changed after submission are skipped with an explanation in the job resolution. Repairs, including Package 0, cannot request additional bindings. The current turn supplies the allowed terminal actions and exact JSON protocol.",
}
_COMMON_RECORDS = (
    "ProcessUrlRequest", "FetchedResponse", "UrlCandidate", "UrlSubmissionResult",
    "ProcessUrlResult", "PeriodicResult", "FrontendActionResult", "RenderResult",
    "CaptureRef", "RateLimitDeferred", "FetchError",
)

_SANDBOX_EXAMPLE = """# Supply retained GET fixtures keyed by URL, including dependencies.
# Preserve actual status, encoding headers and raw bytes from the evidence tool.
from unittest.mock import patch
import httpx
from aichiver.authoring.testing import sandbox
from site_package_sdk import ProcessUrlRequest

def verify(fixtures):
    def transport(client, request):
        assert request.method == 'GET'
        status, headers, raw = fixtures[str(request.url)]
        return httpx.Response(status, headers=headers, stream=httpx.ByteStream(raw), request=request)

    with patch.object(httpx.HTTPTransport, 'handle_request', autospec=True, side_effect=transport) as probe:
        with sandbox(apexes={1: 'example.com'}) as test:
            request = ProcessUrlRequest(url='https://example.com/item/1', url_id=0, apex_domain_id=1, apex_hostname='example.com')
            with test.defer_http('example.com'):
                first = test.process(request)
                assert first.outcome == 'deferred', first
            test.restart()
            resumed = test.process(request)
            assert resumed.outcome == 'completed', resumed
            # Add independent business readback with test.sql() before exit.
            return dict(http_calls=probe.call_count, **test.storage_stats())
"""


def _signature(function):
    try:
        signature = public_signature(function)
    except (TypeError, ValueError):
        # Exception subclasses can inherit a C constructor without a signature.
        if inspect.isclass(function) and issubclass(function, BaseException):
            return "(*args)"
        raise
    return ("async " if inspect.iscoroutinefunction(function) else "") + str(signature)


def _public_functions(owner):
    module = getattr(sdk, owner)
    return {
        name: method
        for name in module.__all__
        if isinstance(method := getattr(module, name), RemoteFunction) or inspect.isfunction(method)
    }


def _annotation_records(annotation):
    if inspect.isclass(annotation) and (is_dataclass(annotation) or is_typeddict(annotation)):
        yield annotation
    for argument in annotation if isinstance(annotation, (list, tuple)) else get_args(annotation):
        yield from _annotation_records(argument)


@cache
def _record_types():
    records = {name: value for name in sdk.__all__ if inspect.isclass(value := getattr(sdk, name))}

    # The SDK also returns host-owned records. Describe the actual declared
    # results instead of making authors inspect implementation modules.
    for method in rpc.ENDPOINTS.values():
        for annotation in get_type_hints(inspect.unwrap(method)).values():
            records.update((record.__name__, record) for record in _annotation_records(annotation))
    return records


def _record_interface(record):
    if is_typeddict(record):
        label, fields = "dict", get_type_hints(record)
    elif is_dataclass(record) and any(name.startswith("_") for name in record.__annotations__):
        # Describe public fields and properties of records with private storage.
        label = "attributes"
        fields = {k: v for k, v in inspect.get_annotations(record).items() if not k.startswith("_")}
        fields.update({
            k: inspect.signature(v.fget).return_annotation
            for k, v in vars(record).items() if isinstance(v, property) and not k.startswith("_")
        })
    else:
        return _signature(record)
    return label + " {" + ", ".join(f"{key}: {value}" for key, value in fields.items()) + "}"


def _record_reference(names) -> tuple[dict, dict]:
    """Read each record's signatures and documentation from its SDK home once."""
    records = _record_types()
    entries, documentation = {}, {}
    for name in names:
        if name not in records:
            raise ValueError(f"Unknown API record: {name}; available: {', '.join(sorted(records))}")
        record = records[name]
        entries[f"types.{name}"] = _record_interface(record)
        doc = vars(record).get("__doc__")
        if doc and not doc.startswith(name + "("):
            documentation[f"types.{name}"] = inspect.cleandoc(doc)
        for method, descriptor in vars(record).items():
            if not method.startswith("_") and (isinstance(descriptor, classmethod) or inspect.isfunction(descriptor)):
                value = getattr(record, method)
                entries[f"types.{name}.{method}"] = _signature(value)
                if doc := inspect.getdoc(value):
                    documentation[f"types.{name}.{method}"] = doc
    return entries, documentation


def sdk_reference(topic: str | None = None) -> dict:
    """Read signatures only; never construct or call database/network resources."""
    groups = sorted({name.split(".")[0] for name in rpc.ENDPOINTS
                     if name.split(".")[0] in sdk.__all__} | {"current", "types", "site", "lifecycle", "frontend", "ui", "submission", "testing"})
    if not topic:
        return {"topics": groups, "usage": "Choose topics for signatures and contracts. Use a qualified symbol (http.get, types.FetchedResponse) or --detail for full help. No running package required."}
    owner = topic.split(".")[0]
    entries = {}
    documentation = {}
    functions = {}
    if owner == "ui":
        from aichiver import package_ui

        for name in package_ui.__all__:
            value = getattr(package_ui, name)
            entries[f"ui.{name}"] = _signature(value)
            documentation[f"ui.{name}"] = inspect.getdoc(value)
        for name in ("read", "validate_settings"):
            value = getattr(package_ui.Frontend, name)
            entries[f"ui.Frontend.{name}"] = _signature(value)
            documentation[f"ui.Frontend.{name}"] = inspect.getdoc(value)
    elif owner == "current":
        functions = {f"current.{name}": getattr(current, name) for name in current.__all__}
    elif owner == "testing":
        from aichiver.authoring.testing import Sandbox, frontend_diagnostics, sandbox

        functions = {"testing.sandbox": sandbox,
                     "testing.frontend_diagnostics": frontend_diagnostics, **{
            f"testing.Sandbox.{name}": getattr(Sandbox, name)
            for name in ("process", "call", "restart", "sql", "artifacts", "defer_http", "storage_stats", "frontend")
        }}
    elif owner == "types":
        names = (topic.split(".")[1],) if "." in topic else _COMMON_RECORDS
        entries, documentation = _record_reference(names)
    elif owner == "site":
        functions = {f"site.{name}": getattr(sdk.DefaultSiteScript, name)
                   for name in dir(sdk.DefaultSiteScript)
                   if not name.startswith("_") and callable(getattr(sdk.DefaultSiteScript, name))}
    elif owner == "lifecycle":
        entries = {"lifecycle.prepare": "() -> None", "lifecycle.trial": "() -> None"}
    elif owner == "submission":
        entries = {"submit.bind_apexes": "list[str]"}
    elif owner == "frontend":
        entries = {
            "frontend.read": "(*, path: str, query: dict[str, str]) -> RenderResult",
            "frontend.ACTION_NAME": "(*, payload: JsonValue) -> JsonValue | FrontendActionResult",
        }
    elif owner in groups:
        functions = {f"{owner}.{name}": method for name, method in sorted(_public_functions(owner).items())}
    for name, method in functions.items():
        target = implementation(method)
        entries[name] = _signature(target)
        doc = inspect.getdoc(method) or inspect.getdoc(target)
        if doc:
            documentation.setdefault(name, doc)
    if owner == "testing":
        documentation["testing.sandbox"] += "\n\n" + _SANDBOX_EXAMPLE
    if "." in topic:
        entries = {name: value for name, value in entries.items()
                   if name == topic or (owner == "types" and name.startswith(topic + "."))}
    if not entries:
        raise ValueError(f"Unknown API topic: {topic}; available: {', '.join(groups)}")
    module = getattr(sdk, owner, None)
    semantics = (inspect.getdoc(package_ui) if owner == "ui" else
                 _DETAILS.get(owner) or (inspect.getdoc(module) if inspect.ismodule(module) else ""))
    qualified = "." in topic and owner != "types"
    result = {"topic": topic, "interfaces": entries, "semantics": semantics,
              "details": {name: doc for name, doc in documentation.items() if name in entries}}
    related = {
        record.__name__
        for name, method in functions.items() if name in entries
        for annotation in get_type_hints(implementation(method)).values()
        for record in _annotation_records(annotation)
    }
    if "HttpResult" in related:
        related.add("FetchedResponse")  # result.original
    if related:
        result["types"], result["record_details"] = _record_reference(sorted(related))
        result["record_access"] = "dict records use value['field']; other records use value.field. No host imports are needed."
    if qualified:
        result["see_also"] = [owner, "site", "db"] if owner not in {"site", "db"} else ["site", "db"]
    return result


def _http_defaults() -> dict:
    """Expose just the HTTP defaults provided to authoring, without opening the application."""
    settings = json.loads(os.environ.get("AICHIVER_AUTHORING_VALIDATION_SETTINGS_JSON", "{}"))

    def value(name):
        return settings.get(name, Settings.model_fields[name].default)

    return {
        "headers": dict(DEFAULT_REQUEST_HEADERS),
        "timeout_seconds_per_phase": value("default_request_timeout_seconds"),
        "apex_windows": value("crawl_apex_rate_limit_windows"),
        "request_costs": {
            "document_or_extensionless": DOCUMENT_REQUEST_COST,
            "known_asset_extension": OTHER_REQUEST_COST,
        },
    }


def sdk_help(topics: list[str], *, detail: bool = False) -> dict:
    """Render one declaration per symbol and one shared contract per module."""
    if not topics:
        return sdk_reference()
    contracts, interfaces, docs = {}, {}, {}
    for topic in dict.fromkeys(topics):
        reference = sdk_reference(topic)
        owner = topic.partition(".")[0]
        contracts[owner] = reference["semantics"]
        interfaces.update(reference["interfaces"])
        interfaces.update(reference.get("types", {}))
        if detail or "." in topic:
            docs.update(reference["details"])
            docs.update(reference.get("record_details", {}))

    result = {
        "references": [{"topic": key, "semantics": doc} for key, doc in contracts.items()],
        "interfaces": interfaces,
    }
    if "http" in contracts:
        result["http_defaults"] = _http_defaults()
    if "types" not in contracts and any(key.startswith("types.") for key in interfaces):
        result["record_access"] = "Read dict records via value['field'] and others via value.field."
    if not detail and any("." not in topic for topic in topics):
        result["usage"] = "Use --api MODULE.NAME for one symbol or add --detail for all method and record docs."
    if "periodic" in topics or "testing" in topics:
        interfaces["types.PeriodicResult.deferred"] = _signature(sdk.PeriodicResult.deferred)
    if interfaces.keys() & {"types.ProcessUrlResult.deferred", "types.PeriodicResult.deferred",
                            "types.RateLimitDeferred", "http.get", "http.post", "http.request",
                            "testing.Sandbox.defer_http"}:
        result["quota"] = (
            "Let RateLimitDeferred propagate from process_url or periodic unless bookkeeping is needed. "
            "Its retry_after_seconds is a float. For an explicit deferred result use math.ceil within "
            "the result's integer bounds. Test via --api testing.Sandbox.defer_http."
        )
        for record in (sdk.ProcessUrlResult, sdk.PeriodicResult):
            name = f"types.{record.__name__}.deferred"
            if name in interfaces:
                docs.setdefault(name, inspect.getdoc(record.deferred).splitlines()[0])
    if docs:
        result["details"] = docs
    return result


__all__ = ["sdk_help", "sdk_reference"]
