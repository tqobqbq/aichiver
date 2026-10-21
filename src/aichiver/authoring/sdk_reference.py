"""Focused authoring help from current SDK records and host call signatures."""
from __future__ import annotations

import inspect
from dataclasses import is_dataclass
from typing import get_args, get_type_hints, is_typeddict

import site_package_sdk as sdk
from aichiver.packages import rpc
from aichiver.packages.frontend.materialize import (
    FrontendRegistrationIdentity,
    materialize_frontend,
)
from site_package_sdk import current
from site_package_sdk.rpc import RemoteFunction

# Semantics of topics that are not SDK modules; a module topic shows its docstring.
_DETAILS = {
    "types": "SDK inputs and public result records, with fields/constructors and factory methods. Use keyword arguments for SDK inputs. types.NAME is a help topic, not an import module; host-defined result records expose attributes without importing host code. They do not inherit third-party HTTP response conveniences.",
    "lifecycle": "lifecycle.py supplies prepare() and trial(), synchronous or async, returning None. prepare installs package-owned schema, rate limits and periodic plans idempotently. Validation imports every fixed entry, then runs prepare followed by trial in a one-shot Cell; activation runs prepare again. Transaction and rollback behavior is defined by --api db. Files, network and quota effects remain external effects. Trial coverage and fixture selection follow the supplied script design principles; --validate is an authoring check, not an activation.",
    "frontend": "frontend.json: {name: stable URL segment, static_root: package-relative directory containing index.html}. In committed HTML/CSS/JS use __SITE_AI_FRONTEND_BASE__/ as the revision-bound base. GET BASE_read/<path>?key=value invokes frontend.read(path=..., query={str:str}); repeated query keys keep the last value. Return RenderResult.html/json or RenderResult(bytes, media_type) for local business data/media, with 404 for missing data. read only reads retained data, without mutations or network, and may run beside other calls. POST BASE_action with same-origin application/json {action: 'function_name', payload: ...} invokes frontend.function_name(payload=...); read is reserved for the GET entry. It returns JSON or FrontendActionResult; writes commit by SDK stage; use db.transaction() for related SQL. No inline JS: put it in local .js files. CSP permits same-origin requests/assets, data/blob images, and local/blob media, but not eval: Playwright checks that evaluate string expressions (page.wait_for_function) need a browser context created with bypass_csp=True, or wait for selectors instead. Registration and static assets publish with the exact package revision; obsolete dynamic revision returns 409, unavailable package 503. Frontend 5xx does not prove a write failed: inspect state before retrying. See --api types.RenderResult and --api types.FrontendActionResult.",
}
_COMMON_RECORDS = (
    "ProcessUrlRequest", "FetchedResponse", "UrlCandidate", "UrlSubmissionResult",
    "ProcessUrlResult", "PeriodicResult", "FrontendActionResult", "RenderResult",
    "CaptureRef", "RateLimitDeferred", "FetchError",
)


def _signature(function):
    signature = inspect.signature(function)
    parameters = list(signature.parameters.values())
    if parameters and parameters[0].name in {"self", "context"}:
        parameters = parameters[1:]
    return str(signature.replace(parameters=parameters))


def _implementation(method):
    if not isinstance(method, RemoteFunction):
        return method
    return inspect.unwrap(rpc.ENDPOINTS[method.name])


def _public_functions(owner):
    module = getattr(sdk, owner)
    return {
        name: _implementation(method)
        for name in module.__all__
        if isinstance(method := getattr(module, name), RemoteFunction) or inspect.isfunction(method)
    }


def _record_types():
    records = {name: value for name in sdk.__all__ if inspect.isclass(value := getattr(sdk, name))}

    def include(annotation):
        if inspect.isclass(annotation) and (is_dataclass(annotation) or is_typeddict(annotation)):
            records[annotation.__name__] = annotation
        for argument in get_args(annotation):
            include(argument)

    # The SDK also returns host-owned records. Describe the actual declared
    # results instead of making authors inspect implementation modules.
    for method in rpc.ENDPOINTS.values():
        include(get_type_hints(inspect.unwrap(method)).get("return"))
    return records


def _records(names):
    records = _record_types()
    entries = {}
    for name in names:
        if name not in records:
            raise ValueError(f"Unknown API record: {name}; available: {', '.join(sorted(records))}")
        record = records[name]
        entries[f"types.{name}"] = (
            "{" + ", ".join(f"{key}: {value}" for key, value in get_type_hints(record).items()) + "}"
            if is_typeddict(record) else _signature(record)
        )
        for method, descriptor in vars(record).items():
            if not method.startswith("_") and (isinstance(descriptor, classmethod) or inspect.isfunction(descriptor)):
                entries[f"types.{name}.{method}"] = _signature(getattr(record, method))
    return entries


def sdk_reference(topic: str | None = None) -> dict:
    """Read signatures only; never construct or call database/network resources."""
    groups = sorted({name.split(".")[0] for name in rpc.ENDPOINTS
                     if name.split(".")[0] in sdk.__all__} | {"current", "types", "site", "lifecycle", "frontend"})
    if not topic:
        return {"topics": groups, "usage": "Choose a topic, qualified function (http.get), or SDK record (types.FetchedResponse). No candidate or running package is required."}
    owner = topic.split(".")[0]
    entries = {}
    documentation = {}
    if owner == "current":
        entries = {f"current.{name}": _signature(getattr(current, name)) for name in current.__all__}
    elif owner == "types":
        entries = _records((topic.split(".")[1],) if "." in topic else _COMMON_RECORDS)
    elif owner == "site":
        entries = {f"site.{name}": _signature(getattr(sdk.DefaultSiteScript, name))
                   for name in dir(sdk.DefaultSiteScript)
                   if not name.startswith("_") and callable(getattr(sdk.DefaultSiteScript, name))}
    elif owner == "lifecycle":
        entries = {"lifecycle.prepare": "() -> None", "lifecycle.trial": "() -> None"}
    elif owner == "frontend":
        entries = {
            "frontend.read": "(*, path: str, query: dict[str, str]) -> RenderResult",
            "frontend.ACTION_NAME": "(*, payload: JsonValue) -> JsonValue | FrontendActionResult",
            "frontend.materialize_frontend": _signature(materialize_frontend),
            "frontend.FrontendRegistrationIdentity": _signature(FrontendRegistrationIdentity),
        }
        documentation["frontend.materialize_frontend"] = (
            "Authoring-check helper, not a frontend RPC or SDK capability. Import "
            "materialize_frontend and FrontendRegistrationIdentity from "
            "aichiver.packages.frontend.materialize. Pass pathlib.Path values, the "
            "registration read from frontend.json, a test revision string, and an empty "
            "scratch destination. It copies static_root and substitutes the real revision "
            "base in text assets. Serve that directory at /frontend/NAME/_rev/REVISION/ "
            "when testing browser behavior. It does not activate a package, serve HTTP, "
            "or implement read/action dispatch; a substitute server cannot certify those "
            "production boundaries. Use the actual published route after activation."
        )
    elif owner in groups:
        for name, method in sorted(_public_functions(owner).items()):
            qualified = f"{owner}.{name}"
            entries[qualified] = _signature(method)
            doc = inspect.getdoc(method)
            if doc:
                documentation[qualified] = doc
    if "." in topic:
        entries = {name: value for name, value in entries.items()
                   if name == topic or (owner == "types" and name.startswith(topic + "."))}
    if not entries:
        raise ValueError(f"Unknown API topic: {topic}; available: {', '.join(groups)}")
    module = getattr(sdk, owner, None)
    semantics = _DETAILS.get(owner) or (inspect.getdoc(module) if inspect.ismodule(module) else "")
    return {"topic": topic, "interfaces": entries,
            "semantics": semantics,
            "async_usage": "See --api site for coroutine invocation and --api db for async transactions.",
            "details": {name: doc for name, doc in documentation.items() if name in entries}}


__all__ = ["sdk_reference"]
