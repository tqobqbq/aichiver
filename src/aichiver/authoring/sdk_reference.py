"""Focused authoring help from current SDK records and host call signatures."""
from __future__ import annotations

import inspect
from dataclasses import is_dataclass
from typing import get_args, get_type_hints, is_typeddict

import site_package_sdk as sdk
from aichiver.packages import rpc
from site_package_sdk import current
from site_package_sdk.rpc import RemoteFunction

# Semantics of topics that are not SDK modules; a module topic shows its docstring.
_DETAILS = {
    "testing": "Host-side authoring support, imported from aichiver.authoring.testing in a standalone evidence script, never from generated package code. sandbox() starts a fresh local PostgreSQL deployment, commits the current candidate and runs prepare. Ordinary Runtime/SDK stages commit; lifecycle validate rolls back business SQL just like the candidate CLI. restart() retains committed data. No application data is copied. Fixture replay, mock responses and fault injection belong here, not in lifecycle.trial against the application database. Replace only external I/O, for example unittest.mock.patch.object(httpx.HTTPTransport, 'handle_request', transport); transport is a plain function receiving (client, httpx.Request) and returns an httpx.Response with a ByteStream. Keep real quotas or account for their deferrals. storage_stats() measures Artifact and physical file bytes without knowing host table encodings. sql() handles business readback. frontend() serves the actual materialized revision, CSP and action/read routes for Playwright. It does not run automatic scheduling or authoring review. Example:\nfrom aichiver.authoring.testing import sandbox\nfrom site_package_sdk import ProcessUrlRequest\nwith sandbox(apexes={1: 'example.com'}) as test:\n    request = ProcessUrlRequest(url='https://example.com/item/1', url_id=0, apex_domain_id=1, apex_hostname='example.com')\n    first = test.process(request)\n    test.restart()\n    resumed = test.process(request)\n    print(first, resumed, test.storage_stats())\n    with test.frontend() as url:\n        # Open url and exercise the candidate's controls using Playwright here.\n        print(url)\nThe URL exists only inside that context. No source edits while a sandbox is open; open a new one after edits. Save evidence before context exit, which removes the temporary deployment.",
    "types": "SDK inputs and public result records, with fields/constructors and factory methods. Use keyword arguments for SDK inputs. A dict record uses value['field']; other records expose value.field. types.NAME is a help topic, not an import module; consume host-defined results without importing host code. They do not inherit third-party HTTP response conveniences.",
    "lifecycle": "lifecycle.py supplies prepare() and trial(), synchronous or async, returning None. prepare installs package-owned schema, rate limits and periodic plans idempotently. Validation imports every fixed entry, then runs prepare followed by trial in a one-shot Cell; activation runs prepare again. Transaction and rollback behavior is defined by --api db. The optional CLI --validate rolls back business SQL only; files, network, domain identity registration and quota reservations remain independent effects. Final submission validation commits prepare and trial in a writable snapshot retained for interactive review; opening that frontend does not rerun lifecycle. Snapshot data is discarded after review, never merged into production. External network effects are still real. Against the application database, trial uses genuine live or retained source evidence without SDK/transport replacement, artificial responses, fault injection or counter probes. Fixture replay and injected scenarios belong in the disposable --api testing sandbox. Trial coverage and fixture selection follow the supplied script design principles. --validate checks the rollback lifecycle; it does not activate a package or establish committed-call persistence and scheduler reentry. Keep those unverified when only this check has run.",
    "frontend": "frontend.json: {name: stable URL segment, static_root: package-relative directory containing index.html}. Publication replaces __SITE_AI_FRONTEND_BASE__/ only in committed HTML/CSS/JS with the revision-bound base. Dynamic JSON/HTML is not rewritten. Return package-relative paths in JSON; resolve them in the browser against this base (with shared ui.js: new URL(path, location.origin + base)). GET BASE_read/<path>?key=value invokes frontend.read(path=..., query={str:str}); repeated query keys keep the last value. Return RenderResult.html/json or RenderResult(bytes, media_type) for local business data/media, with 404 for missing data. read only reads retained data, without mutations or network, and may run beside other calls. POST BASE_action with same-origin application/json {action: 'function_name', payload: ...} invokes frontend.function_name(payload=...); read is reserved for the GET entry. It returns JSON or FrontendActionResult; writes commit by SDK stage; use db.transaction() for related SQL. No inline JS: put it in local .js files. CSP permits same-origin requests/assets, data/blob images, and local/blob media, but not eval. Registration and static assets publish with the exact package revision; obsolete dynamic revision returns 409, unavailable package 503. Frontend 5xx does not prove a write failed: inspect state before retrying. See --api types.RenderResult and --api types.FrontendActionResult.",
    "submission": "For creation or reuse, submit may declare bind_apexes: additional hostnames to route to this package. The host normalizes them to registrable domains, ignores duplicates, the job's own apex and domains already bound to this package, and rejects invalid names, public suffixes, IPs, blacklisted domains and active authoring conflicts. Submission registers missing apex identities using package 0 and stores only apex/package IDs in the binding plan. These identities exist before validation and remain if the candidate is rejected; registration does not change routing. The reviewed bindings take effect only after prepare in the activation transaction. Moving a domain from another generated package requires human review. Entries whose routing or eligibility changed after submission are skipped with an explanation in the job resolution. Repairs, including Package 0, cannot request additional bindings. The current turn supplies the allowed terminal actions and exact JSON protocol.",
}
_COMMON_RECORDS = (
    "ProcessUrlRequest", "FetchedResponse", "UrlCandidate", "UrlSubmissionResult",
    "ProcessUrlResult", "PeriodicResult", "FrontendActionResult", "RenderResult",
    "CaptureRef", "RateLimitDeferred", "FetchError",
)

def _signature(function):
    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError):
        # Exception subclasses can inherit a C constructor without a signature.
        if inspect.isclass(function) and issubclass(function, BaseException):
            return "(*args)"
        raise
    parameters = list(signature.parameters.values())
    if parameters and parameters[0].name in {"self", "context"}:
        parameters = parameters[1:]
    return ("async " if inspect.iscoroutinefunction(function) else "") + str(signature.replace(parameters=parameters))


def _implementation(method):
    if not isinstance(method, RemoteFunction):
        return method
    return inspect.unwrap(rpc.ENDPOINTS[method.name])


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


def _record_types():
    records = {name: value for name in sdk.__all__ if inspect.isclass(value := getattr(sdk, name))}

    # The SDK also returns host-owned records. Describe the actual declared
    # results instead of making authors inspect implementation modules.
    for method in rpc.ENDPOINTS.values():
        for annotation in get_type_hints(inspect.unwrap(method)).values():
            records.update((record.__name__, record) for record in _annotation_records(annotation))
    return records


def _record_reference(names) -> tuple[dict, dict]:
    """Read each record's signatures and documentation from its SDK home once."""
    records = _record_types()
    entries, documentation = {}, {}
    for name in names:
        if name not in records:
            raise ValueError(f"Unknown API record: {name}; available: {', '.join(sorted(records))}")
        record = records[name]
        entries[f"types.{name}"] = (
            "dict {" + ", ".join(f"{key}: {value}" for key, value in get_type_hints(record).items()) + "}"
            if is_typeddict(record) else _signature(record)
        )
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
        return {"topics": groups, "usage": "Choose one or more topics, qualified functions (http.get), or SDK records (types.FetchedResponse). No candidate or running package is required."}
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
        implementation = _implementation(method)
        entries[name] = _signature(implementation)
        doc = inspect.getdoc(method) or inspect.getdoc(implementation)
        if doc:
            documentation.setdefault(name, doc)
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
        for annotation in get_type_hints(_implementation(method)).values()
        for record in _annotation_records(annotation)
    }
    if related:
        result["types"], result["record_details"] = _record_reference(sorted(related))
        result["record_access"] = "dict records use value['field']; other records use value.field. No host imports are needed."
    if qualified:
        result["see_also"] = [owner, "site", "db"] if owner not in {"site", "db"} else ["site", "db"]
    return result


__all__ = ["sdk_reference"]
