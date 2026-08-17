from __future__ import annotations

from html import unescape as html_unescape
from html.parser import HTMLParser
import json
from pathlib import PurePosixPath
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from webarchiver.artifact_identity import ARTIFACT_HASH_BYTES
from webarchiver.capture_identity import capture_duration, capture_finished_at
from webarchiver.db.models import (
    FullDomain,
    GetCapture,
    GetUrl,
    GetUrlState,
)
from webarchiver.replay import capture_lookup
from webarchiver.replay.capture_lookup import ReplaySelection
from webarchiver.replay.render_interpretation import _decode_with_charset_detection
from webarchiver.site_ai.tool_queries_support import _bounded_int, _required_int
from webarchiver.url_identity import reconstruct_persisted_url

_SUMMARY_URL_LIMIT = 24
_SUMMARY_MEDIA_LIMIT = 24
_SUMMARY_API_LIMIT = 24
_SUMMARY_META_LIMIT = 32
_SUMMARY_ID_LIMIT = 16
_SUMMARY_SCRIPT_LIMIT = 6
_SUMMARY_STATE_CARRIER_LIMIT = 8
_SUMMARY_SCRIPT_BODY_LIMIT = 400_000
_SUMMARY_JSON_SCHEMA_LIMIT = 32
_SUMMARY_JSON_URL_LIMIT = 8
_SUMMARY_JSON_DEPTH_LIMIT = 10
_SUMMARY_NESTED_JSON_LIMIT = 4_000
_SENSITIVE_SUMMARY_KEY_RE = re.compile(
    r"(?:token|secret|password|passwd|cookie|credential|authorization|session|csrf|nonce|signature|useragent)",
    re.I,
)
_STATE_CARRIER_ID_RE = re.compile(
    r"(?:^|[_-])(?:next[_-]?data|initial[_-]?state|preloaded[_-]?state|"
    r"apollo[_-]?state|nuxt(?:[_-]?data)?|hydration|dehydrated|page[_-]?data)(?:$|[_-])",
    re.I,
)
_JSON_URL_HINT_RE = re.compile(
    r"^(?:https?:)?//|^/|(?:/api(?:/|$)|/ajax(?:/|$)|graphql|\.json(?:$|[?#]))",
    re.I,
)
_LOW_VALUE_URL_HINT_RE = re.compile(
    r"(?:^|[./_-])(?:ads?|analytics|tracking|pixel)(?:[./?&_-]|$)",
    re.I,
)


class _CaptureEvidenceParser(HTMLParser):
    """Collect small, site-neutral structure hints without returning raw HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.language = ""
        self.canonical = ""
        self.meta: dict[str, str] = {}
        self.meta_truncated = False
        self.urls: list[str] = []
        self.media_urls: list[str] = []
        self.form_actions: list[str] = []
        self.scripts: list[dict[str, object]] = []
        self.state_carriers: list[dict[str, object]] = []
        self.script_count = 0
        self.state_carrier_count = 0
        self._title_depth = 0
        self._script: dict[str, object] | None = None
        self._script_parts: list[str] = []
        self._script_chars = 0
        self._script_observed_chars = 0

    @staticmethod
    def _attrs(attrs: list[tuple[str, str | None]]) -> dict[str, str]:
        return {
            str(key).casefold(): str(value or "").strip()
            for key, value in attrs
            if str(key).strip()
        }

    @staticmethod
    def _append(values: list[str], value: str, limit: int = 120) -> None:
        normalized = html_unescape(str(value or "")).strip().strip("\"'")
        if normalized and normalized not in values and len(values) < limit:
            values.append(normalized)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        name = str(tag).casefold()
        values = self._attrs(attrs)
        if name == "html" and values.get("lang"):
            self.language = values["lang"][:40]
        if name == "title":
            self._title_depth += 1
        if name == "meta":
            key = values.get("name") or values.get("property") or values.get("itemprop")
            content = values.get("content")
            if key and content and not _SENSITIVE_SUMMARY_KEY_RE.search(key):
                normalized_key = key[:80]
                if normalized_key not in self.meta:
                    if len(self.meta) < _SUMMARY_META_LIMIT:
                        self.meta[normalized_key] = content[:500]
                    else:
                        self.meta_truncated = True
        if name == "link" and "canonical" in values.get("rel", "").casefold():
            self.canonical = values.get("href", "")[:500]
        if name == "form" and values.get("action"):
            self._append(self.form_actions, values["action"])
        for attr in (
            "href",
            "src",
            "action",
            "poster",
            "data-src",
            "data-url",
            "data-href",
        ):
            if values.get(attr):
                if not (name == "script" and attr == "src"):
                    self._append(self.urls, values[attr])
                if name in {"img", "video", "audio", "source", "track", "picture"}:
                    self._append(self.media_urls, values[attr])
        if values.get("srcset"):
            for candidate in values["srcset"].split(","):
                self._append(self.media_urls, candidate.strip().split()[0])
        if name == "script":
            self._script = {
                "type": values.get("type") or None,
                "id": values.get("id") or None,
                "src": values.get("src") or None,
            }
            self._script_parts = []
            self._script_chars = 0
            self._script_observed_chars = 0

    def handle_endtag(self, tag: str) -> None:
        name = str(tag).casefold()
        if name == "title" and self._title_depth:
            self._title_depth -= 1
        if name != "script" or self._script is None:
            return
        body = "".join(self._script_parts)
        item = dict(self._script)
        item["chars"] = self._script_chars
        if self._script_observed_chars > self._script_chars:
            item["observed_chars"] = self._script_observed_chars
            item["body_truncated"] = True
        compact_json = _compact_json_script(
            body,
            item.get("type"),
            item.get("id"),
            body_truncated=bool(item.get("body_truncated")),
        )
        carrier_key = _state_carrier_key(item.get("type"), item.get("id"))
        is_carrier = compact_json is not None or carrier_key is not None
        self.script_count += 1
        if is_carrier:
            self.state_carrier_count += 1
            item["carrier_key"] = carrier_key or "inline-json"
            if compact_json is not None:
                item["json"] = compact_json
            if len(self.state_carriers) < _SUMMARY_STATE_CARRIER_LIMIT:
                self.state_carriers.append(item)
        elif len(self.scripts) < _SUMMARY_SCRIPT_LIMIT:
            self.scripts.append(item)
        self._script = None
        self._script_parts = []
        self._script_chars = 0
        self._script_observed_chars = 0

    def handle_data(self, data: str) -> None:
        if self._title_depth:
            self.title = (self.title + " " + str(data)).strip()[:500]
        if self._script is not None:
            self._script_observed_chars += len(str(data))
            remaining = _SUMMARY_SCRIPT_BODY_LIMIT - self._script_chars
            if remaining > 0:
                chunk = str(data)[:remaining]
                self._script_parts.append(chunk)
                self._script_chars += len(chunk)


def _state_carrier_key(script_type: object, script_id: object) -> str | None:
    identifier = str(script_id or "").strip()
    media_type = str(script_type or "").strip()
    if identifier and _STATE_CARRIER_ID_RE.search(identifier):
        return identifier[:120]
    if "json" in media_type.casefold():
        return identifier[:120] or media_type[:120]
    return None


def _compact_json_script(
    body: str,
    script_type: object,
    script_id: object,
    *,
    body_truncated: bool = False,
) -> dict[str, object] | None:
    normalized = body.strip()
    carrier_key = _state_carrier_key(script_type, script_id)
    if not normalized:
        return None
    candidate = normalized
    if carrier_key is None:
        match = re.search(r"(?:=|:)\s*([\[{].*[\]}])\s*;?\s*$", normalized, re.S)
        if match:
            candidate = match.group(1)
    try:
        value = json.loads(html_unescape(candidate))
    except Exception:
        if carrier_key is None:
            return None
        return {
            "parse_status": "body_truncated" if body_truncated else "invalid_json",
        }
    return _compact_json_value(value)


def _compact_json_value(value: object) -> dict[str, object]:
    schema_candidates: set[str] = set()
    url_candidates: set[str] = set()

    def kind(item: object) -> str:
        if isinstance(item, dict):
            return "object"
        if isinstance(item, list):
            return "array"
        if item is None:
            return "null"
        if isinstance(item, bool):
            return "boolean"
        if isinstance(item, (int, float)):
            return "number"
        return "string"

    def visit(item: object, path: str, depth: int) -> None:
        if depth > _SUMMARY_JSON_DEPTH_LIMIT:
            return
        if isinstance(item, dict):
            for raw_key, child in item.items():
                key = str(raw_key)
                if _SENSITIVE_SUMMARY_KEY_RE.search(key):
                    continue
                child_path = f"{path}.{key}" if path else key
                descriptor = f"{child_path}:{kind(child)}"
                schema_candidates.add(descriptor[:240])
                visit(child, child_path, depth + 1)
            return
        if isinstance(item, list):
            for child in item[:8]:
                visit(child, f"{path}[]", depth + 1)
            return
        if not isinstance(item, str):
            return
        stripped = item.strip()
        if (
            stripped.startswith(("[", "{"))
            and len(stripped) <= _SUMMARY_NESTED_JSON_LIMIT
        ):
            try:
                nested = json.loads(stripped)
            except Exception:
                pass
            else:
                visit(nested, f"{path}.$json", depth + 1)
                return
        if not _JSON_URL_HINT_RE.search(stripped):
            return
        if not stripped.startswith(("http://", "https://", "//", "/")):
            match = re.search(
                r"https?://[^\"'\\\s<>]+|/(?:api|ajax)/[^\"'\\\s<>\],}]+|/graphql(?:[^\"'\\\s<>\],}]*)",
                stripped,
                re.I,
            )
            if match is None:
                return
            stripped = match.group(0)
        if _LOW_VALUE_URL_HINT_RE.search(stripped):
            return
        url_candidates.add(stripped[:400])

    visit(value, "", 0)
    semantic_tokens = re.compile(
        r"(?:^|[._])(?:data|items?|results?|entries|records?|list|body|content|"
        r"title|description|caption|text|tags?|ids?|urls?|pages?|media|images?|"
        r"novels?|illusts?|manga|series|users?|authors?|created?|updated?)(?:[._:]|$)",
        re.I,
    )
    noise_tokens = re.compile(
        r"(?:^|[._])(?:meta|ogp|twitter|gauserdata|theme|login|campaign|"
        r"translation|experiment|termsToBeAgreedList)(?:[._:]|$)",
        re.I,
    )

    def schema_rank(descriptor: str) -> tuple[int, int, int, str]:
        semantic = len(semantic_tokens.findall(descriptor))
        noise = len(noise_tokens.findall(descriptor))
        structural = (
            2
            if descriptor.endswith(":array")
            else 1 if descriptor.endswith(":object") else 0
        )
        depth = descriptor.count(".")
        return (
            semantic * 5 + structural * 2 - noise * 4,
            depth,
            -len(descriptor),
            descriptor,
        )

    schema_paths = sorted(schema_candidates, key=schema_rank, reverse=True)[
        :_SUMMARY_JSON_SCHEMA_LIMIT
    ]

    def url_rank(value: str) -> tuple[int, int, str]:
        api = bool(
            re.search(
                r"(?:/api(?:/|$)|/ajax(?:/|$)|graphql|\.json(?:$|[?#]))",
                value,
                re.I,
            )
        )
        entity = bool(
            re.search(
                r"(?:novels?|manga|illusts?|artworks?|items?|entries|detail|show|users?)(?:/|\.|\?|$)",
                value,
                re.I,
            )
        )
        media = bool(
            re.search(r"\.(?:jpe?g|png|gif|webp|avif|svg)(?:$|[?#])", value, re.I)
        )
        return (int(api) * 8 + int(entity) * 5 - int(media) * 3, -len(value), value)

    url_hints = sorted(url_candidates, key=url_rank, reverse=True)[
        :_SUMMARY_JSON_URL_LIMIT
    ]
    result: dict[str, object] = {
        "parse_status": "ok",
        "top_level_kind": kind(value),
        "schema_paths": schema_paths,
        "schema_path_count": len(schema_candidates),
        "schema_paths_truncated": len(schema_candidates) > len(schema_paths),
    }
    if isinstance(value, dict):
        result["top_level_keys"] = [
            str(key)[:80]
            for key in value
            if not _SENSITIVE_SUMMARY_KEY_RE.search(str(key))
        ][:_SUMMARY_JSON_SCHEMA_LIMIT]
        result["top_level_count"] = len(value)
    elif isinstance(value, list):
        result["item_count"] = len(value)
    if url_hints:
        result["url_hints"] = url_hints
        result["url_hint_count"] = len(url_candidates)
        result["url_hints_truncated"] = len(url_candidates) > len(url_hints)
    return result


def _normalize_summary_url(value: object, base_url: str) -> str | None:
    raw = html_unescape(str(value or "")).strip().strip("\"'").replace("\\/", "/")
    if not raw or raw.startswith(("#", "javascript:", "data:", "mailto:")):
        return None
    candidate = urljoin(base_url, raw)
    parsed = urlsplit(candidate)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    safe_query = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if not _SENSITIVE_SUMMARY_KEY_RE.search(key)
    ]
    return urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urlencode(safe_query), "")
    )[:600]


def _dedupe_summary_meta(
    meta: dict[str, str], *, title: str
) -> tuple[dict[str, str], dict[str, list[str]]]:
    compact: dict[str, str] = {}
    aliases: dict[str, list[str]] = {}
    owners: dict[str, str] = {}
    if title.strip():
        owners[" ".join(title.split())] = "title"
    for key, value in meta.items():
        fingerprint = " ".join(str(value).split())
        owner = owners.get(fingerprint)
        if owner is None:
            owners[fingerprint] = key
            compact[key] = value
            continue
        aliases.setdefault(owner, []).append(key)
    return compact, aliases


def _capture_structure_summary(text: str, *, base_url: str) -> dict[str, object]:
    parser = _CaptureEvidenceParser()
    try:
        parser.feed(text)
        parser.close()
    except Exception:
        pass

    def urls(values: list[str], limit: int) -> list[str]:
        out: list[str] = []
        for value in values:
            normalized = _normalize_summary_url(value, base_url)
            if normalized and normalized not in out:
                out.append(normalized)
            if len(out) >= limit:
                break
        return out

    selected_scripts = [*parser.state_carriers, *parser.scripts]
    carrier_url_hints: list[str] = []
    for script in parser.state_carriers:
        compact_json = script.get("json")
        if not isinstance(compact_json, dict):
            continue
        raw_hints = compact_json.get("url_hints")
        normalized_hints = urls(
            [str(value) for value in raw_hints] if isinstance(raw_hints, list) else [],
            _SUMMARY_JSON_URL_LIMIT,
        )
        if normalized_hints:
            compact_json["url_hints"] = normalized_hints
            for value in normalized_hints:
                if value not in carrier_url_hints:
                    carrier_url_hints.append(value)

    all_urls = urls(parser.urls, _SUMMARY_URL_LIMIT)
    media_urls = urls(parser.media_urls, _SUMMARY_MEDIA_LIMIT)
    # URL-like strings embedded in JSON/script text are useful discovery hints
    # even when the DOM has no corresponding href. Keep only public URLs and
    # never return values under credential-like keys.
    embedded_urls = [
        match.group(0) for match in re.finditer(r"https?://[^\"'\\\s<>]+", text)
    ]
    for value in urls(embedded_urls, _SUMMARY_URL_LIMIT):
        if len(all_urls) >= _SUMMARY_URL_LIMIT:
            break
        if value not in all_urls:
            all_urls.append(value)
    for value in carrier_url_hints:
        if len(all_urls) >= _SUMMARY_URL_LIMIT:
            break
        if value not in all_urls:
            all_urls.append(value)
    api_urls: list[str] = []
    for value in [*carrier_url_hints, *all_urls]:
        if not re.search(
            r"(?:/api(?:/|$)|/ajax(?:/|$)|graphql|\.json(?:$|[?#]))",
            value,
            re.I,
        ):
            continue
        if value not in api_urls:
            api_urls.append(value)
        if len(api_urls) >= _SUMMARY_API_LIMIT:
            break
    numeric_ids = []
    for value in re.findall(r"(?<![A-Za-z0-9])[0-9]{5,}(?![A-Za-z0-9])", text):
        if value not in numeric_ids:
            numeric_ids.append(value)
        if len(numeric_ids) >= _SUMMARY_ID_LIMIT:
            break
    compact_meta, meta_aliases = _dedupe_summary_meta(
        parser.meta,
        title=parser.title,
    )
    return {
        "title": parser.title or None,
        "language": parser.language or None,
        "canonical_url": (
            _normalize_summary_url(parser.canonical, base_url)
            if parser.canonical
            else None
        ),
        "meta": compact_meta,
        "meta_aliases": meta_aliases,
        "links": all_urls,
        "media_urls": media_urls,
        "api_candidates": api_urls,
        "form_actions": urls(parser.form_actions, 12),
        "numeric_identifier_samples": numeric_ids,
        "scripts": selected_scripts,
        "script_summary": {
            "total": parser.script_count,
            "returned": len(selected_scripts),
            "state_carrier_total": parser.state_carrier_count,
            "state_carrier_returned": len(parser.state_carriers),
            "ordinary_returned": len(parser.scripts),
        },
        "truncated": {
            "links": len(parser.urls) > len(all_urls),
            "media_urls": len(parser.media_urls) > len(media_urls),
            "meta": parser.meta_truncated,
            "scripts": (
                parser.state_carrier_count > len(parser.state_carriers)
                or parser.script_count - parser.state_carrier_count
                > len(parser.scripts)
            ),
        },
    }


def _query_apex_urls(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    limit = _bounded_int(arguments.get("limit"), default=25, minimum=1, maximum=100)
    offset = _bounded_int(arguments.get("offset"), default=0, maximum=100_000)
    rows = (
        context.db.query(GetUrl, GetUrlState, FullDomain)
        .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id)
        .order_by(GetUrl.id.asc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    total = (
        context.db.query(GetUrl)
        .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id)
        .count()
    )
    return {
        "status": "ok",
        "items": [
            {
                "url_id": row.id,
                "url": _persisted_url(context, row, full_domain),
                "last_http_status": state.last_http_status,
                "last_error_kind": state.last_error_kind,
                "consecutive_failures": state.consecutive_failures,
                "has_success": state.last_success_at is not None,
            }
            for row, state, full_domain in rows
        ],
        "limit": limit,
        "offset": offset,
        "total": total,
    }


def _count_apex_evidence(context: Any) -> dict[str, object]:
    url_count = (
        context.db.query(GetUrl)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id)
        .count()
    )
    capture_count = (
        context.db.query(GetCapture)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id)
        .count()
    )
    successful_capture_count = (
        context.db.query(GetCapture)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(
            FullDomain.apex_domain_id == context.apex_domain_id,
            GetCapture.http_status >= 200,
            GetCapture.http_status < 300,
        )
        .count()
    )
    return {
        "status": "ok",
        "apex_hostname": context.apex_hostname,
        "url_count": url_count,
        "capture_count": capture_count,
        "successful_capture_count": successful_capture_count,
    }


def _query_captures(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    limit = _bounded_int(arguments.get("limit"), default=10, minimum=1, maximum=50)
    offset = _bounded_int(arguments.get("offset"), default=0, maximum=100_000)
    selections = _apex_capture_page(
        context,
        limit=limit,
        offset=offset,
    )
    return {
        "status": "ok",
        "items": [
            {
                "capture_id": selection.capture.id,
                "url": selection.capture.final_url_override
                or selection.original_url,
                "http_status": selection.capture.http_status,
                "content_type": selection.response_content_type,
                "has_artifact": True,
                "started_at": (
                    capture_finished_at(int(selection.capture.id))
                    - capture_duration(int(selection.capture.id))
                ).isoformat(),
                "finished_at": capture_finished_at(
                    int(selection.capture.id)
                ).isoformat(),
            }
            for selection in selections
        ],
        "limit": limit,
        "offset": offset,
    }


def _query_artifacts(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    limit = _bounded_int(arguments.get("limit"), default=10, minimum=1, maximum=50)
    offset = _bounded_int(arguments.get("offset"), default=0, maximum=100_000)
    selections = _apex_capture_page(
        context,
        limit=limit,
        offset=offset,
    )
    return {
        "status": "ok",
        "items": [
            {
                "capture_kind": "get",
                "capture_id": selection.capture.id,
                "url": selection.capture.final_url_override
                or selection.original_url,
                "artifact_id": selection.artifact.id,
                "storage_path": selection.artifact.storage_path,
                "size_bytes": selection.artifact.size_bytes,
                "content_hash": _content_hash_hex(selection.artifact.content_hash),
            }
            for selection in selections
        ],
        "limit": limit,
        "offset": offset,
    }


def _fetch_capture_summary(
    context: Any, arguments: dict[str, object]
) -> dict[str, object]:
    capture_id = _required_int(arguments.get("capture_id"), "capture_id")
    selection = capture_lookup.capture_selection(
        context.db,
        capture_kind="get",
        capture_id=capture_id,
    )
    if selection is None or not _selection_belongs_to_apex(context, selection):
        return {"status": "not_found", "capture_id": capture_id}
    if context.storage is None:
        return {
            "status": "unavailable",
            "reason": "artifact_storage_not_configured",
            "capture_id": capture_id,
        }
    capture = selection.capture
    content_type = selection.response_content_type
    original_url = selection.original_url
    finished_at = capture_finished_at(int(capture.id))
    summary: dict[str, object] = {
        "status": "ok",
        "capture_id": capture.id,
        "url": capture.final_url_override or original_url,
        "http_status": capture.http_status,
        "content_type": content_type,
        "started_at": (finished_at - capture_duration(int(capture.id))).isoformat(),
        "finished_at": finished_at.isoformat(),
    }
    raw = capture_lookup.read_selection_bytes(selection)
    decoded, decoded_ok, _ = _decode_with_charset_detection(
        raw, content_type=content_type
    )
    text = decoded if decoded_ok and decoded is not None else ""
    summary["artifact_summary"] = {
        "available": True,
        "size_bytes": len(raw),
        "text_chars": len(text),
        "preview": " ".join(text.split())[:400],
        "structure": _capture_structure_summary(
            text,
            base_url=str(capture.final_url_override or original_url),
        ),
    }
    return summary


def _apex_capture_page(
    context: Any,
    *,
    limit: int,
    offset: int,
) -> list[ReplaySelection]:
    capture_ids = [
        int(capture_id)
        for (capture_id,) in (
            context.db.query(GetCapture.id)
            .join(GetUrl, GetUrl.id == GetCapture.url_id)
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .filter(FullDomain.apex_domain_id == int(context.apex_domain_id))
            .order_by(GetCapture.id.asc())
            .offset(offset)
            .limit(limit)
            .all()
        )
    ]
    if not capture_ids:
        return []
    selections = capture_lookup.capture_selections(
        context.db,
        capture_kind="get",
        capture_ids=capture_ids,
    )
    full_domain_ids = {int(selection.url.full_domain_id) for selection in selections}
    owned_full_domain_ids = {
        int(full_domain_id)
        for (full_domain_id,) in (
            context.db.query(FullDomain.id)
            .filter(
                FullDomain.id.in_(full_domain_ids),
                FullDomain.apex_domain_id == int(context.apex_domain_id),
            )
            .limit(limit)
            .all()
        )
    }
    if owned_full_domain_ids != full_domain_ids:
        raise capture_lookup.ReplayGraphError(
            "a Capture changed apex ownership during verification"
        )
    return selections


def _selection_belongs_to_apex(
    context: Any,
    selection: ReplaySelection,
) -> bool:
    return (
        context.db.query(FullDomain.id)
        .filter(
            FullDomain.id == int(selection.url.full_domain_id),
            FullDomain.apex_domain_id == int(context.apex_domain_id),
        )
        .limit(1)
        .first()
        is not None
    )


def _persisted_url(context: Any, url: GetUrl, full_domain: FullDomain) -> str:
    return reconstruct_persisted_url(
        apex_hostname=str(context.apex_hostname),
        subdomain=full_domain.subdomain,
        is_https=bool(url.is_https),
        path=str(url.path),
    )


def _read_notes(context: Any) -> dict[str, object]:
    """Return the approved knowledge entrypoint."""

    from webarchiver.site_ai.review_assets import read_global_knowledge

    return {
        "status": "ok",
        "knowledge_index": read_global_knowledge(
            "index.md",
            approved_snapshot=getattr(context, "approved_knowledge_snapshot", None),
        ),
    }


def _list_knowledge(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    from webarchiver.site_ai.review_assets import (
        current_session_candidate_paths,
        list_global_knowledge,
    )

    scope = str(arguments.get("scope") or "approved").strip().lower()
    prefix = str(arguments.get("prefix") or "").strip()
    if scope not in {"approved", "candidate", "all"}:
        return {
            "status": "error",
            "error": "invalid_knowledge_scope",
            "message": "knowledge scope must be approved, candidate, or all",
        }
    limit = _bounded_int(arguments.get("limit"), default=50, minimum=1, maximum=200)
    offset = _bounded_int(arguments.get("offset"), default=0, maximum=100_000)
    try:
        rows = list_global_knowledge(
            scope=scope,
            candidate_apex_domain_id=int(context.apex_domain_id),
            candidate_scope_id=getattr(context, "candidate_knowledge_scope_id", None),
            prefix=prefix,
            approved_snapshot=getattr(context, "approved_knowledge_snapshot", None),
        )
        visible_candidates = (
            current_session_candidate_paths(
                apex_domain_id=int(context.apex_domain_id),
                candidate_scope_id=getattr(
                    context, "candidate_knowledge_scope_id", None
                ),
                baseline=getattr(context, "candidate_knowledge_baseline", None),
            )
            if scope in {"candidate", "all"}
            else frozenset()
        )
        rows = [
            row
            for row in rows
            if row.get("scope") != "candidate"
            or str(row.get("path") or "") in visible_candidates
        ]
    except ValueError as exc:
        return {
            "status": "error",
            "error": "invalid_knowledge_request",
            "message": str(exc),
        }
    return {
        "status": "ok",
        "scope": scope,
        "prefix": prefix,
        "items": rows[offset : offset + limit],
        "limit": limit,
        "offset": offset,
        "total": len(rows),
    }


def _read_knowledge(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    from webarchiver.site_ai.review_assets import (
        current_session_candidate_paths,
        read_global_knowledge,
    )

    path = str(arguments.get("path") or "index.md").strip()
    try:
        normalized_path = PurePosixPath(path).as_posix()
        if PurePosixPath(normalized_path).parts[:1] == (
            "candidate",
        ) and normalized_path not in current_session_candidate_paths(
            apex_domain_id=int(context.apex_domain_id),
            candidate_scope_id=getattr(context, "candidate_knowledge_scope_id", None),
            baseline=getattr(context, "candidate_knowledge_baseline", None),
        ):
            return {
                "status": "error",
                "error": "knowledge_not_found",
                "message": "candidate topic is unavailable in this session",
            }
        offset = int(arguments.get("offset") or 0)
        max_chars = int(arguments.get("max_chars") or 12_000)
        payload = read_global_knowledge(
            path,
            offset=offset,
            max_chars=max_chars,
            candidate_apex_domain_id=int(context.apex_domain_id),
            candidate_scope_id=getattr(context, "candidate_knowledge_scope_id", None),
            approved_snapshot=getattr(context, "approved_knowledge_snapshot", None),
        )
    except (TypeError, ValueError) as exc:
        return {
            "status": "error",
            "error": "invalid_knowledge_request",
            "message": str(exc)[:300],
        }
    return {"status": "ok", **payload}


def _update_notes(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    """Replace one apex-private candidate topic within bounded host quotas."""
    import hashlib

    from webarchiver.site_ai.review_assets import (
        CandidateKnowledgeBudgetError,
        CandidateKnowledgeNoiseError,
        write_candidate_knowledge,
    )

    content = arguments.get("content")
    if not isinstance(content, str) or not content.strip():
        return {"status": "error", "error": "content_required"}
    raw_path = arguments.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return {"status": "error", "error": "path_required"}
    relative = raw_path.strip()
    encoded = content.encode("utf-8")
    try:
        write_candidate_knowledge(
            relative,
            content,
            apex_domain_id=int(context.apex_domain_id),
            candidate_scope_id=getattr(context, "candidate_knowledge_scope_id", None),
            forbidden_terms=_candidate_knowledge_forbidden_terms(context),
        )
    except CandidateKnowledgeNoiseError as exc:
        return {
            "status": "error",
            "error": "candidate_knowledge_noise",
            "issues": list(exc.issues),
            "message": str(exc)[:300],
        }
    except CandidateKnowledgeBudgetError as exc:
        return {
            "status": "error",
            "error": "candidate_knowledge_budget",
            "message": str(exc)[:300],
        }
    except ValueError as exc:
        return {
            "status": "error",
            "error": "invalid_knowledge_path",
            "message": str(exc)[:300],
        }
    return {
        "status": "ok",
        "asset": "candidate_knowledge",
        "path": relative,
        "bytes": len(encoded),
        "sha256": hashlib.sha256(encoded).hexdigest(),
    }


_GENERIC_HOST_LABELS = frozenset(
    {
        "api",
        "app",
        "blog",
        "co",
        "com",
        "example",
        "forum",
        "forums",
        "io",
        "localhost",
        "net",
        "news",
        "org",
        "search",
        "shop",
        "site",
        "store",
        "test",
        "web",
        "www",
    }
)


def _candidate_knowledge_forbidden_terms(context: Any) -> tuple[str, ...]:
    """Return current-site terms for leak checks without exposing them in errors."""

    hostname = (
        str(getattr(context, "apex_hostname", "") or "").strip().casefold().strip(".")
    )
    terms = {hostname} if hostname else set()
    for label in hostname.split("."):
        normalized = label.strip()
        if len(normalized) >= 4 and normalized not in _GENERIC_HOST_LABELS:
            terms.add(normalized)

    db = getattr(context, "db", None)
    getter = getattr(db, "get", None)
    if callable(getter):
        try:
            from webarchiver.db.models import ApexDomain

            apex = getter(ApexDomain, int(context.apex_domain_id))
            notes = (
                apex.notes_json
                if apex is not None and isinstance(apex.notes_json, dict)
                else {}
            )
            subject = notes.get("site_ai_subject_term")
            if isinstance(subject, str) and subject.strip():
                terms.add(subject.strip().casefold())
        except Exception:
            # This check is defense in depth; a missing/read-only test database
            # must not turn candidate storage into an unrelated DB dependency.
            pass
    return tuple(sorted(terms))


def _content_hash_hex(value: object) -> str:
    if (
        isinstance(value, (bytes, bytearray, memoryview))
        and len(value) == ARTIFACT_HASH_BYTES
    ):
        return bytes(value).hex()
    raise TypeError(
        f"Artifact content_hash must be {ARTIFACT_HASH_BYTES}-byte binary data"
    )
