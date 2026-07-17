"""Loader for the official CMU WebKB ILP data.

The original WebKB distribution is a small, old-fashioned FOIL corpus.  It is
still unusually useful for the G2 frontier because it contains the complete
captured page bodies, a labelled page directory, a link graph, and per-link
anchor/neighbourhood snippets.  This module keeps those facts intact and does
not read the predicted ``page-classes`` relations.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import gzip
import hashlib
from pathlib import Path
import re
from typing import Iterable


UNIVERSITIES = ("cornell", "texas", "washington", "wisconsin")
PAGE_LABELS = (
    "course",
    "department",
    "faculty",
    "other",
    "research.project",
    "staff",
    "student",
)

_LINK_LINE = re.compile(
    r"^(G\d+),\s*(.+?),\s*(.+?),\s*(UP|DOWN|UPDOWN|LATERAL|OFFSITE)\s*$"
)


@dataclass(frozen=True, slots=True)
class WebKBPage:
    """One page body and its directory-derived gold label."""

    url: str
    university: str
    label: str
    html: str
    source_path: str


@dataclass(frozen=True, slots=True)
class WebKBLink:
    """A labelled graph edge plus the archived context around its anchor."""

    link_id: str
    university: str
    source_url: str
    target_url: str
    link_tag: str
    anchor_text: str
    neighborhood_text: str


@dataclass(slots=True)
class WebKBDataset:
    pages: tuple[WebKBPage, ...]
    links: tuple[WebKBLink, ...]
    pages_by_url: dict[str, WebKBPage] = field(init=False)
    links_by_source: dict[str, tuple[WebKBLink, ...]] = field(init=False)
    fingerprint_sha256: str = field(init=False)

    def __post_init__(self) -> None:
        self.pages_by_url = {page.url: page for page in self.pages}
        grouped: dict[str, list[WebKBLink]] = {}
        for link in self.links:
            grouped.setdefault(link.source_url, []).append(link)
        self.links_by_source = {url: tuple(rows) for url, rows in grouped.items()}
        digest = hashlib.sha256()
        for page in self.pages:
            digest.update(page.url.encode("utf-8", "replace"))
            digest.update(b"\0")
            digest.update(page.university.encode("ascii", "replace"))
            digest.update(b"\0")
            digest.update(page.label.encode("ascii", "replace"))
            digest.update(b"\0")
        for link in self.links:
            digest.update(link.link_id.encode("ascii", "replace"))
            digest.update(b"\0")
            digest.update(link.source_url.encode("utf-8", "replace"))
            digest.update(b"\0")
            digest.update(link.target_url.encode("utf-8", "replace"))
            digest.update(b"\0")
        self.fingerprint_sha256 = digest.hexdigest()

    @property
    def universities(self) -> tuple[str, ...]:
        return tuple(sorted({page.university for page in self.pages}))

    @property
    def labels(self) -> tuple[str, ...]:
        return tuple(sorted({page.label for page in self.pages}))

    def pages_for_university(self, university: str) -> tuple[WebKBPage, ...]:
        return tuple(page for page in self.pages if page.university == university)

    def pages_for_label(self, label: str) -> tuple[WebKBPage, ...]:
        return tuple(page for page in self.pages if page.label == label)


def decode_webkb_identifier(value: str) -> str:
    """Decode the URL spelling used by WebKB filenames and FOIL relations."""

    text = value.strip().rstrip(",")
    # WebKB escapes punctuation for its Prolog-ish relation syntax.  Keep the
    # replacement deliberately narrow: a backslash can be meaningful in an
    # unusual URL path and should not be removed indiscriminately.
    text = re.sub(r"\\([\\.:%])", r"\1", text)
    return text.replace("^", "/")


def strip_mime_header(raw: str) -> str:
    """Discard the HTTP response header stored before each page body."""

    match = re.search(r"\r?\n\r?\n", raw)
    return raw[match.end() :] if match else raw


def load_webkb(
    root: str | Path,
    *,
    universities: Iterable[str] | None = None,
    labels: Iterable[str] | None = None,
    max_pages: int | None = None,
) -> WebKBDataset:
    """Load a WebKB ILP extraction from ``root``.

    ``root`` is the extracted ``ilp-data`` directory.  Selection is sorted by
    URL before applying ``max_pages`` so a capped run remains reproducible.
    Links are loaded from the complete graph; benchmark code can then choose
    a fold without silently changing the graph topology.
    """

    root = Path(root)
    page_root = root / "page-text"
    relation_root = root / "background-relations"
    anchor_root = root / "anchor-text"
    neighborhood_root = root / "neighborhood-text"
    if not page_root.is_dir() or not relation_root.is_dir():
        raise FileNotFoundError(
            f"WebKB ILP data is incomplete under {root}; expected page-text/ and background-relations/"
        )
    if max_pages is not None and max_pages < 0:
        raise ValueError("max_pages must be >= 0 or None")

    allowed_universities = _normalise_selection(universities, UNIVERSITIES, "university")
    allowed_labels = _normalise_selection(labels, PAGE_LABELS, "label")
    pages = _load_pages(
        page_root,
        allowed_universities=allowed_universities,
        allowed_labels=allowed_labels,
        max_pages=max_pages,
    )
    links = _load_links(
        relation_root / "common.gz",
        anchor_root,
        neighborhood_root,
        allowed_universities=allowed_universities,
    )
    return WebKBDataset(pages=tuple(pages), links=tuple(links))


def _normalise_selection(
    values: Iterable[str] | None,
    allowed: tuple[str, ...],
    kind: str,
) -> set[str]:
    if values is None:
        return set(allowed)
    selected = {str(value).strip().lower() for value in values if str(value).strip()}
    unknown = sorted(selected - set(allowed))
    if unknown:
        raise ValueError(f"unknown {kind}(s): {', '.join(unknown)}")
    return selected


def _load_pages(
    page_root: Path,
    *,
    allowed_universities: set[str],
    allowed_labels: set[str],
    max_pages: int | None,
) -> list[WebKBPage]:
    paths: list[tuple[str, Path, str, str]] = []
    for label_dir in sorted(page_root.iterdir()):
        if not label_dir.is_dir() or label_dir.name not in allowed_labels:
            continue
        for university_dir in sorted(label_dir.iterdir()):
            if not university_dir.is_dir() or university_dir.name not in allowed_universities:
                continue
            for path in university_dir.iterdir():
                if path.is_file():
                    url = decode_webkb_identifier(path.name.removesuffix(".gz"))
                    paths.append((url, path, university_dir.name, label_dir.name))
    paths.sort(key=lambda item: (item[0], item[3], item[2]))
    if max_pages is not None:
        paths = paths[:max_pages]

    pages: list[WebKBPage] = []
    for url, path, university, label in paths:
        try:
            raw = gzip.open(path, "rt", encoding="utf-8", errors="replace").read()
        except (OSError, UnicodeError):
            # A malformed individual capture should be visible to callers but
            # should not prevent the rest of the public corpus from loading.
            continue
        pages.append(
            WebKBPage(
                url=url,
                university=university,
                label=label,
                html=strip_mime_header(raw),
                source_path=str(path),
            )
        )
    return pages


def _load_links(
    common_path: Path,
    anchor_root: Path,
    neighborhood_root: Path,
    *,
    allowed_universities: set[str],
) -> list[WebKBLink]:
    if not common_path.is_file():
        return []
    try:
        relation_text = gzip.open(common_path, "rt", encoding="utf-8", errors="replace").read()
    except OSError:
        return []
    start = relation_text.find("^23link-to(")
    if start < 0:
        return []
    links: list[WebKBLink] = []
    for line in relation_text[start:].splitlines()[1:]:
        match = _LINK_LINE.match(line.strip())
        if match is None:
            continue
        link_id, source_raw, target_raw, link_tag = match.groups()
        source_url = decode_webkb_identifier(source_raw)
        target_url = decode_webkb_identifier(target_raw)
        university = _university_for_url(source_url)
        if university not in allowed_universities:
            continue
        links.append(
            WebKBLink(
                link_id=link_id,
                university=university,
                source_url=source_url,
                target_url=target_url,
                link_tag=link_tag.lower(),
                anchor_text=_read_context(anchor_root / university / link_id),
                neighborhood_text=_read_context(neighborhood_root / university / link_id),
            )
        )
    links.sort(key=lambda link: int(link.link_id[1:]))
    return links


def _read_context(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _university_for_url(url: str) -> str:
    lowered = url.lower()
    if "cornell" in lowered:
        return "cornell"
    if "utexas" in lowered or "texas.edu" in lowered:
        return "texas"
    if "washington" in lowered:
        return "washington"
    if "wisc" in lowered or "wisconsin" in lowered:
        return "wisconsin"
    # The complete relation includes external pages.  They are still useful
    # as off-site links, but no university-local anchor file can be associated
    # with them.  The caller can identify them by the empty context and URL.
    return "other"


__all__ = [
    "PAGE_LABELS",
    "UNIVERSITIES",
    "WebKBDataset",
    "WebKBLink",
    "WebKBPage",
    "decode_webkb_identifier",
    "load_webkb",
    "strip_mime_header",
]
