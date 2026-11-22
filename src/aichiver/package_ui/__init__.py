"""Reusable package pages; import from aichiver.package_ui in frontend.py.

Generate assets once with the candidate tool's --init-ui NAME (default static root
web). It writes frontend.json and web/index.html, ui.js, ui.css without overwriting
existing files. These are candidate files, validated and published with its revision.

Frontend(root=Path(__file__).parent, title=..., home=HomePage(load=overview),
settings=SettingsPage(fields=[Field(...)], load=load_settings,
save_action='save_settings'), links=[Link('Library', 'library.html')]).
settings is optional. Loaders take no arguments, may be sync or async, only read
local data, and return JSON-safe values. Links are package-static relative URLs
(including queries/fragments), resolved against the revision root, not the page.

Home loader returns {summary?: str, metrics?: [{label: str, value: JSON scalar}],
sections?: [{title: str, text: str}], actions?: [{label: str, action: str,
payload?: JSON}]}. Actions are explicit POSTs to public frontend module functions.
Settings loader returns a flat {field_name: current_value} object. Fields support
text, password, integer, number, boolean, lines (list[str]) and select (string
values from options). Optional integer/number fields are null when left empty.
Labels/help are plain text. Save sends every declared field;
call ui.validate_settings(payload) in the save action, then persist/apply the values
in your business logic. Validation does not write or automatically reschedule work.
Actions return ordinary JSON/FrontendActionResult, optionally {message: str}.

Route the existing entry:
    async def read(*, path, query):
        response = await ui.read(path=path, query=query)
        if response is not None:
            return response
        # Serve your own local data/media/HTML routes here.
        return RenderResult.empty(status_code=404)

ui owns _ui/config, _ui/home, _ui/settings and _ui/operations beneath _read/;
it returns None for other paths. Its Operations navigation automatically displays
the UTF-8 OPERATIONS.md at package root as plain text. Write this operator guide;
do not implement a second viewer. Use #home, #settings and #operations on index.html.
Custom pages and public action functions keep the normal --api frontend contract;
they can import {read, action, base} from './ui.js' without starting the shared UI.
read(path, query={}) returns JSON; action(name,payload) returns JSON. Both throw on
HTTP errors; action never retries. For bytes/HTML use fetch(base+'_read/...').
Do not place call state or database writes in module globals or page constructors.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import inspect
import json
import math
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from site_package_sdk import RenderResult

OPERATIONS_FILENAME = "OPERATIONS.md"


@dataclass(frozen=True)
class Field:
    """Settings field; options are {value: string, label: string} dictionaries."""

    name: str
    label: str
    kind: str = "text"
    required: bool = False
    minimum: float | None = None
    maximum: float | None = None
    options: tuple[dict[str, str], ...] = ()
    help: str = ""

    def __post_init__(self):
        if self.kind not in {"text", "password", "integer", "number", "boolean", "lines", "select"}:
            raise ValueError(f"unknown settings field kind: {self.kind}")
        if not self.name:
            raise ValueError("settings field name is empty")


@dataclass(frozen=True)
class Link:
    """Navigation to a custom static page, relative to the package revision root."""

    label: str
    href: str

    def __post_init__(self):
        url = urlsplit(self.href)
        if url.scheme or url.netloc or self.href.startswith("/") or "\\" in self.href or ".." in url.path.split("/"):
            raise ValueError("custom page link must stay relative to the package frontend")


@dataclass(frozen=True)
class HomePage:
    """Read-only local overview callback, taking no arguments."""

    load: Callable[[], Any]


@dataclass(frozen=True)
class SettingsPage:
    """Flat form fields, no-argument loader and the public module action to save."""

    fields: tuple[Field, ...]
    load: Callable[[], Any]
    save_action: str
    description: str = ""

    def __post_init__(self):
        names = [item.name for item in self.fields]
        if len(names) != len(set(names)):
            raise ValueError("settings field names must be unique")


@dataclass(frozen=True)
class Frontend:
    """Shared presentation only. Construct once; every read loads current data."""

    root: Path
    title: str
    home: HomePage
    settings: SettingsPage | None = None
    links: tuple[Link, ...] = ()

    async def read(self, *, path: str, query: dict[str, str]) -> RenderResult | None:
        """Serve shared read paths; return None so the caller can handle custom paths."""
        if path == "_ui/config":
            return RenderResult.json({
                "title": self.title, "links": [asdict(item) for item in self.links],
                "settings": None if self.settings is None else {
                    "fields": [asdict(item) for item in self.settings.fields],
                    "save_action": self.settings.save_action,
                    "description": self.settings.description,
                },
            })
        if path == "_ui/operations":
            source = Path(self.root) / OPERATIONS_FILENAME
            if not source.is_file():
                return RenderResult.json({"error": f"{OPERATIONS_FILENAME} is missing"}, status_code=404)
            return RenderResult.json({"text": source.read_text(encoding="utf-8")})
        loader = self.home.load if path == "_ui/home" else (
            self.settings.load if path == "_ui/settings" and self.settings is not None else None
        )
        if loader is None:
            return None
        result = loader()
        return RenderResult.json(await result if inspect.isawaitable(result) else result)

    def validate_settings(self, payload: object) -> dict[str, Any]:
        """Validate a complete form; ValueError describes the field. No side effects."""
        if self.settings is None:
            raise ValueError("this frontend has no settings page")
        fields = self.settings.fields
        if not isinstance(payload, dict) or set(payload) != {item.name for item in fields}:
            raise ValueError("send exactly the declared settings fields")
        for item in fields:
            value = payload[item.name]
            if value is None and not item.required and item.kind in {"integer", "number"}:
                continue
            if item.kind == "boolean":
                valid = type(value) is bool
            elif item.kind in {"integer", "number"}:
                valid = type(value) is int if item.kind == "integer" else type(value) in {int, float}
                valid = valid and math.isfinite(value)
                valid = valid and (item.minimum is None or value >= item.minimum)
                valid = valid and (item.maximum is None or value <= item.maximum)
            elif item.kind == "lines":
                valid = isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value)
            else:
                valid = isinstance(value, str)
                if item.kind == "select":
                    valid = valid and value in {option["value"] for option in item.options}
            if item.required and (value is None or value == "" or value == []):
                valid = False
            if not valid:
                raise ValueError(f"invalid value for {item.name} ({item.kind})")
        return dict(payload)


def initialize(root: Path, *, name: str, static_root: str = "web") -> dict[str, str]:
    """Copy shared assets and descriptor once; preserve existing files.

    name is a stable URL segment, e.g. 'site-archive', not a display title.
    Set the visible title with Frontend(title=...). Authoring-only operation.
    """
    from aichiver.packages.frontend.materialize import FrontendRegistrationIdentity

    registration = FrontendRegistrationIdentity(name, static_root)
    root = Path(root)
    assets = Path(__file__).with_name("assets")
    files = {root / static_root / p.name: p.read_bytes() for p in assets.iterdir() if p.is_file()}
    files[root / "frontend.json"] = (json.dumps(asdict(registration), indent=2) + "\n").encode()
    conflicts = [str(path.relative_to(root)) for path in files if path.exists()]
    if conflicts:
        raise ValueError("UI initialization would overwrite: " + ", ".join(conflicts))
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return {"name": name, "static_root": static_root, "operations_file": OPERATIONS_FILENAME}


__all__ = ["Frontend", "HomePage", "SettingsPage", "Field", "Link", "initialize"]
