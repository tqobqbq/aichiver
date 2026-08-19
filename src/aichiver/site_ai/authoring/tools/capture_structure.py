"""Bounded, credential-safe structure projection for captured HTML."""

from __future__ import annotations

from html import unescape as html_unescape
from html.parser import HTMLParser
import json
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit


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


def capture_structure_summary(text: str, *, base_url: str) -> dict[str, object]:
    """Project bounded discovery and schema hints from one captured HTML page."""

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
    meta: dict[str, str],
    *,
    title: str,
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


__all__ = ["capture_structure_summary"]
