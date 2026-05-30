from __future__ import annotations

import gzip
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import PurePosixPath
from urllib.parse import urlsplit
from xml.etree import ElementTree


@dataclass(frozen=True, slots=True)
class SitemapUrlEntry:
    url: str
    lastmod: datetime | None = None
    changefreq: str | None = None
    revisit_hint: str | None = None
    priority: float | None = None
    priority_hint: int | None = None


@dataclass(frozen=True, slots=True)
class ParsedSitemap:
    kind: str
    urls: list[SitemapUrlEntry]
    sitemap_urls: list[SitemapUrlEntry]
    warnings: list[str]


def parse_sitemap(sitemap_url: str, body: bytes | str, *, content_type: str | None = None) -> ParsedSitemap:
    try:
        text = _decode_sitemap_body(sitemap_url, body, content_type=content_type)
    except (OSError, EOFError) as exc:
        return ParsedSitemap(kind="invalid", urls=[], sitemap_urls=[], warnings=[f"invalid gzip sitemap body: {exc}"])
    text = text.removeprefix("\ufeff")
    if _is_text_sitemap(sitemap_url=sitemap_url, content_type=content_type, text=text):
        return _parse_text_sitemap(sitemap_url, text)
    return _parse_xml_sitemap(sitemap_url, text)


def parse_robots_sitemaps(robots_url: str, body: bytes | str) -> ParsedSitemap:
    text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else body
    sitemap_urls: list[SitemapUrlEntry] = []
    warnings: list[str] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        name, separator, value = line.partition(":")
        if not separator or name.strip().lower() != "sitemap":
            continue
        sitemap_url = _strip_inline_comment(value).strip()
        if not sitemap_url:
            warnings.append("ignored empty robots Sitemap directive")
            continue
        if not _is_absolute_http_url(sitemap_url):
            warnings.append(f"ignored non-absolute robots Sitemap URL: {sitemap_url}")
            continue
        if sitemap_url in seen:
            continue
        seen.add(sitemap_url)
        sitemap_urls.append(SitemapUrlEntry(url=sitemap_url))
    return ParsedSitemap(kind="robots", urls=[], sitemap_urls=sitemap_urls, warnings=warnings)


def _strip_inline_comment(value: str) -> str:
    for index, char in enumerate(value):
        if char == "#" and index > 0 and value[index - 1].isspace():
            return value[:index]
    return value


def _decode_sitemap_body(sitemap_url: str, body: bytes | str, *, content_type: str | None) -> str:
    if isinstance(body, str):
        return body
    payload = body
    if _is_gzip_sitemap_body(sitemap_url=sitemap_url, content_type=content_type, body=body):
        payload = gzip.decompress(body)
    return payload.decode("utf-8", errors="replace")


def _is_gzip_sitemap_body(*, sitemap_url: str, content_type: str | None, body: bytes) -> bool:
    if body.startswith(b"\x1f\x8b"):
        return True
    if urlsplit(sitemap_url).path.lower().endswith(".gz"):
        return True
    return bool(content_type and "gzip" in content_type.lower())


def _is_text_sitemap(*, sitemap_url: str, content_type: str | None, text: str) -> bool:
    if content_type and "text/plain" in content_type.lower():
        return True
    if urlsplit(sitemap_url).path.lower().endswith(".txt"):
        return True
    return not text.lstrip().startswith("<")


def _parse_text_sitemap(sitemap_url: str, text: str) -> ParsedSitemap:
    urls: list[SitemapUrlEntry] = []
    warnings: list[str] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if not _is_absolute_http_url(line):
            warnings.append(f"ignored non-absolute sitemap URL: {line}")
            continue
        if not _in_sitemap_scope(line, sitemap_url):
            warnings.append(f"dropped out-of-scope sitemap URL: {line}")
            continue
        if line in seen:
            continue
        seen.add(line)
        urls.append(SitemapUrlEntry(url=line))
    return ParsedSitemap(kind="text", urls=urls, sitemap_urls=[], warnings=warnings)


def _parse_xml_sitemap(sitemap_url: str, text: str) -> ParsedSitemap:
    warnings: list[str] = []
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        return ParsedSitemap(kind="invalid", urls=[], sitemap_urls=[], warnings=[f"invalid sitemap XML: {exc}"])

    root_name = _local_name(root.tag)
    if root_name == "urlset":
        urls = _parse_xml_entries(root, sitemap_url=sitemap_url, entry_name="url", warnings=warnings)
        return ParsedSitemap(kind="urlset", urls=urls, sitemap_urls=[], warnings=warnings)
    if root_name == "sitemapindex":
        sitemap_urls = _parse_xml_entries(root, sitemap_url=sitemap_url, entry_name="sitemap", warnings=warnings)
        return ParsedSitemap(kind="sitemapindex", urls=[], sitemap_urls=sitemap_urls, warnings=warnings)
    if root_name == "rss":
        urls = _parse_rss_entries(root, sitemap_url=sitemap_url, warnings=warnings)
        return ParsedSitemap(kind="rss", urls=urls, sitemap_urls=[], warnings=warnings)
    if root_name == "feed":
        urls = _parse_atom_entries(root, sitemap_url=sitemap_url, warnings=warnings)
        return ParsedSitemap(kind="atom", urls=urls, sitemap_urls=[], warnings=warnings)
    return ParsedSitemap(kind="unknown", urls=[], sitemap_urls=[], warnings=[f"unknown sitemap root: {root_name}"])


def _parse_xml_entries(
    root: ElementTree.Element,
    *,
    sitemap_url: str,
    entry_name: str,
    warnings: list[str],
) -> list[SitemapUrlEntry]:
    entries: list[SitemapUrlEntry] = []
    seen: set[str] = set()
    for child in root:
        if _local_name(child.tag) != entry_name:
            continue
        loc = _child_text(child, "loc")
        if not loc:
            if entry_name == "url":
                warnings.append("ignored sitemap url entry without loc")
            elif entry_name == "sitemap":
                warnings.append("ignored sitemap index entry without loc")
            continue
        if not _is_absolute_http_url(loc):
            warnings.append(f"ignored non-absolute sitemap URL: {loc}")
            continue
        if entry_name == "sitemap":
            in_scope = _in_sitemap_index_scope(loc, sitemap_url)
        else:
            in_scope = _in_sitemap_scope(loc, sitemap_url)
        if not in_scope:
            warnings.append(f"dropped out-of-scope sitemap URL: {loc}")
            continue
        if loc in seen:
            continue
        seen.add(loc)
        if entry_name == "sitemap":
            changefreq = _child_text(child, "changefreq")
            if changefreq:
                warnings.append(f"ignored sitemap index changefreq for {loc}: {changefreq}")
            priority = _child_text(child, "priority")
            if priority:
                warnings.append(f"ignored sitemap index priority for {loc}: {priority}")
            entries.append(
                SitemapUrlEntry(
                    url=loc,
                    lastmod=_parse_lastmod(_child_text(child, "lastmod"), loc=loc, warnings=warnings),
                )
            )
            continue
        changefreq = _normalize_changefreq(_child_text(child, "changefreq"), loc=loc, warnings=warnings)
        priority = _parse_priority(_child_text(child, "priority"), loc=loc, warnings=warnings)
        entries.append(
            SitemapUrlEntry(
                url=loc,
                lastmod=_parse_lastmod(_child_text(child, "lastmod"), loc=loc, warnings=warnings),
                changefreq=changefreq,
                revisit_hint=_revisit_hint(changefreq),
                priority=priority,
                priority_hint=_priority_hint(priority),
            )
        )
    return entries


def _parse_rss_entries(
    root: ElementTree.Element,
    *,
    sitemap_url: str,
    warnings: list[str],
) -> list[SitemapUrlEntry]:
    entries: list[SitemapUrlEntry] = []
    seen: set[str] = set()
    for item in root.iter():
        if _local_name(item.tag) != "item":
            continue
        loc = _child_text(item, "link")
        if not loc:
            warnings.append("ignored RSS sitemap item without link")
            continue
        if not _is_absolute_http_url(loc):
            warnings.append(f"ignored non-absolute sitemap URL: {loc}")
            continue
        if not _in_sitemap_scope(loc, sitemap_url):
            warnings.append(f"dropped out-of-scope sitemap URL: {loc}")
            continue
        if loc in seen:
            continue
        seen.add(loc)
        entries.append(
            SitemapUrlEntry(
                url=loc,
                lastmod=_parse_lastmod(_child_text(item, "pubDate"), loc=loc, warnings=warnings),
            )
        )
    return entries


def _parse_atom_entries(
    root: ElementTree.Element,
    *,
    sitemap_url: str,
    warnings: list[str],
) -> list[SitemapUrlEntry]:
    entries: list[SitemapUrlEntry] = []
    seen: set[str] = set()
    for entry in root:
        if _local_name(entry.tag) != "entry":
            continue
        loc = _atom_entry_link(entry)
        if not loc:
            warnings.append("ignored Atom sitemap entry without link")
            continue
        if not _is_absolute_http_url(loc):
            warnings.append(f"ignored non-absolute sitemap URL: {loc}")
            continue
        if not _in_sitemap_scope(loc, sitemap_url):
            warnings.append(f"dropped out-of-scope sitemap URL: {loc}")
            continue
        if loc in seen:
            continue
        seen.add(loc)
        entries.append(
            SitemapUrlEntry(
                url=loc,
                lastmod=_parse_lastmod(
                    _child_text(entry, "updated") or _child_text(entry, "published"),
                    loc=loc,
                    warnings=warnings,
                ),
            )
        )
    return entries


def _atom_entry_link(entry: ElementTree.Element) -> str | None:
    fallback: str | None = None
    for child in entry:
        if _local_name(child.tag) != "link":
            continue
        href = child.attrib.get("href")
        if not href:
            continue
        href = href.strip()
        if not href:
            continue
        rel = child.attrib.get("rel")
        if rel is None or rel.strip().lower() == "alternate":
            return href
        if fallback is None:
            fallback = href
    return fallback


def _child_text(element: ElementTree.Element, child_name: str) -> str | None:
    for child in element:
        if _local_name(child.tag) == child_name and child.text:
            text = child.text.strip()
            if text:
                return text
    return None


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _is_absolute_http_url(url: str) -> bool:
    parsed = urlsplit(url)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _in_sitemap_scope(candidate_url: str, sitemap_url: str) -> bool:
    candidate = urlsplit(candidate_url)
    sitemap = urlsplit(sitemap_url)
    if candidate.scheme != sitemap.scheme or candidate.netloc.lower() != sitemap.netloc.lower():
        return False
    scope_path = _sitemap_scope_path(sitemap.path)
    return candidate.path.startswith(scope_path)


def _in_sitemap_index_scope(candidate_url: str, sitemap_url: str) -> bool:
    candidate = urlsplit(candidate_url)
    sitemap = urlsplit(sitemap_url)
    return candidate.scheme == sitemap.scheme and candidate.netloc.lower() == sitemap.netloc.lower()


def _sitemap_scope_path(path: str) -> str:
    if not path or path == "/":
        return "/"
    parent = PurePosixPath(path).parent.as_posix()
    if parent == ".":
        return "/"
    return parent.rstrip("/") + "/"


def _parse_lastmod(value: str | None, *, loc: str | None = None, warnings: list[str] | None = None) -> datetime | None:
    if not value:
        return None
    normalized = value.strip()
    if not normalized:
        return None
    try:
        if normalized.endswith("Z"):
            parsed = datetime.fromisoformat(normalized[:-1] + "+00:00")
        else:
            parsed = datetime.fromisoformat(normalized)
    except ValueError:
        try:
            parsed = parsedate_to_datetime(normalized)
        except (TypeError, ValueError):
            if loc is not None and warnings is not None:
                warnings.append(f"ignored invalid sitemap lastmod for {loc}: {normalized}")
            return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _normalize_changefreq(value: str | None, *, loc: str, warnings: list[str]) -> str | None:
    if not value:
        return None
    normalized = value.strip().lower()
    if not normalized:
        return None
    if normalized not in {"always", "hourly", "daily", "weekly", "monthly", "yearly", "never"}:
        warnings.append(f"ignored invalid sitemap changefreq for {loc}: {value.strip()}")
        return None
    return normalized


def _revisit_hint(changefreq: str | None) -> str | None:
    if changefreq in {"always", "hourly"}:
        return "rapid"
    if changefreq in {"daily", "weekly"}:
        return "normal"
    if changefreq in {"monthly", "yearly"}:
        return "slow"
    if changefreq == "never":
        return "rare"
    return None


def _parse_priority(value: str | None, *, loc: str, warnings: list[str]) -> float | None:
    if value is None:
        return None
    try:
        priority = float(value)
    except ValueError:
        warnings.append(f"ignored invalid sitemap priority for {loc}: {value.strip()}")
        return None
    if not math.isfinite(priority) or priority < 0 or priority > 1:
        warnings.append(f"ignored invalid sitemap priority for {loc}: {value.strip()}")
        return None
    return priority


def _priority_hint(priority: float | None) -> int | None:
    if priority is None:
        return None
    return round(priority * 100)
