from __future__ import annotations

import hashlib
import html as html_lib
import re
from dataclasses import dataclass
from pathlib import Path

from webarchiver.site_ai.template_tree.lex import tokenize


_SWDE_VERTICALS = (
    "auto",
    "book",
    "camera",
    "job",
    "movie",
    "nbaplayer",
    "restaurant",
    "university",
)
_SWDE_SITE_RE = re.compile(r"^(?P<vertical>[a-z]+)-(?P<site>.+)\((?P<count>\d+)\)$")
_BASE_URL_RE = re.compile(r"<base\b[^>]*\bhref\s*=\s*([\"'])(.*?)\1", re.IGNORECASE | re.DOTALL)
_CORRECTED_COMMENT_MARKER = "!@#$%^&*()  COMMENTS"


@dataclass(frozen=True, slots=True)
class BenchmarkPage:
    dataset: str
    group: str
    page_id: str
    html: str
    url: str = ""
    gold_fields: dict[str, tuple[str, ...]] | None = None
    roles: dict[str, tuple[str, ...]] | None = None


@dataclass(frozen=True, slots=True)
class BenchmarkGroup:
    dataset: str
    name: str
    pages: tuple[BenchmarkPage, ...]
    attributes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DragnetSyntheticCase:
    source_id: str
    train_pages: tuple[BenchmarkPage, ...]
    test_pages: tuple[BenchmarkPage, ...]
    content_slot_count: int
    noise_slot_count: int


def load_swde_groups(
    root: str | Path,
    *,
    include_sites: tuple[str, ...] | list[str] | None = None,
    max_pages_per_site: int | None = None,
    seed: str = "webarchiver-codec-bench-v1",
) -> list[BenchmarkGroup]:
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(f"SWDE root does not exist: {root}")
    if max_pages_per_site is not None and max_pages_per_site < 0:
        raise ValueError("max_pages_per_site must be >= 0")
    included = {str(item).strip() for item in include_sites or () if str(item).strip()}
    matched_included: set[str] = set()
    groups: list[BenchmarkGroup] = []
    for vertical in _SWDE_VERTICALS:
        vertical_dir = root / vertical
        if not vertical_dir.is_dir():
            continue
        for site_dir in sorted(path for path in vertical_dir.iterdir() if path.is_dir()):
            matched = _SWDE_SITE_RE.match(site_dir.name)
            if matched is None:
                continue
            site = matched.group("site")
            group_name = f"{vertical}/{site}"
            aliases = {site, site_dir.name, group_name, f"{vertical}-{site}"}
            selected_aliases = aliases & included
            if included and not selected_aliases:
                continue
            matched_included.update(selected_aliases)
            gold_by_page, attributes = _load_swde_ground_truth(root, vertical=vertical, site=site)
            if not attributes:
                raise FileNotFoundError(
                    f"SWDE ground truth is missing for {group_name} under {root / 'groundtruth' / vertical}"
                )
            html_paths = sorted(site_dir.glob("*.htm"), key=lambda path: _stable_key(seed, group_name, path.stem))
            if max_pages_per_site is not None:
                html_paths = html_paths[:max(0, max_pages_per_site)]
            pages = []
            for html_path in html_paths:
                raw = html_path.read_bytes()
                page_html = raw.decode("utf-8-sig", errors="surrogateescape")
                gold_fields = gold_by_page.get(html_path.stem)
                missing_attributes = set(attributes) - set(gold_fields or {})
                if missing_attributes:
                    missing = ", ".join(sorted(missing_attributes))
                    raise ValueError(
                        f"SWDE ground truth for {group_name}/{html_path.stem} is missing attributes: {missing}"
                    )
                pages.append(BenchmarkPage(
                    dataset="swde",
                    group=group_name,
                    page_id=html_path.stem,
                    html=page_html,
                    url=_base_url(page_html),
                    gold_fields=gold_fields,
                ))
            if pages:
                groups.append(BenchmarkGroup(
                    dataset="swde",
                    name=group_name,
                    pages=tuple(pages),
                    attributes=tuple(attributes),
                ))
    unmatched = included - matched_included
    if unmatched:
        raise ValueError(f"SWDE site selectors matched no dataset directory: {', '.join(sorted(unmatched))}")
    return groups


def split_group(
    group: BenchmarkGroup,
    *,
    induction_count: int,
    dev_count: int,
    test_count: int,
) -> tuple[tuple[BenchmarkPage, ...], tuple[BenchmarkPage, ...], tuple[BenchmarkPage, ...]]:
    if induction_count < 2:
        raise ValueError("induction_count must be >= 2")
    if dev_count < 0:
        raise ValueError("dev_count must be >= 0")
    if test_count < 0:
        raise ValueError("test_count must be >= 0")
    pages = group.pages
    required = induction_count + dev_count + test_count
    if len(pages) < required:
        raise ValueError(f"group {group.name} has {len(pages)} pages, requires {required}")
    induction = pages[:induction_count]
    dev = pages[induction_count:induction_count + dev_count]
    test = pages[induction_count + dev_count:required]
    return induction, dev, test


def build_dragnet_synthetic_cases(
    root: str | Path,
    *,
    split: str = "training",
    limit: int = 20,
    variants: int = 6,
    induction_variants: int = 4,
    content_token_limit: int = 12,
    noise_token_limit: int = 3,
    seed: str = "webarchiver-codec-bench-v1",
) -> list[DragnetSyntheticCase]:
    if limit <= 0:
        return []
    root = Path(root)
    html_dir = root / "HTML"
    corrected_dir = root / "Corrected"
    split_names = {
        "train": "training.txt",
        "training": "training.txt",
        "test": "test.txt",
        "testing": "test.txt",
    }
    try:
        split_name = split_names[split.casefold()]
    except KeyError as exc:
        raise ValueError("split must be one of: train, training, test, testing") from exc
    split_path = root / split_name
    if not html_dir.is_dir() or not corrected_dir.is_dir() or not split_path.is_file():
        raise FileNotFoundError(f"Dragnet data is incomplete under: {root}")
    if variants < 3 or not 2 <= induction_variants < variants:
        raise ValueError("variants must be >= 3 and induction_variants must leave a holdout")
    ids = [line.strip() for line in split_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    ids.sort(key=lambda page_id: _stable_key(seed, "dragnet", page_id))
    cases: list[DragnetSyntheticCase] = []
    for page_id in ids:
        html_path = html_dir / f"{page_id}.html"
        corrected_path = corrected_dir / f"{page_id}.html.corrected.txt"
        if not html_path.is_file() or not corrected_path.is_file():
            continue
        page_html = html_path.read_bytes().decode("utf-8", errors="surrogateescape")
        corrected = corrected_path.read_text(encoding="utf-8", errors="replace")
        case = _dragnet_case(
            page_id,
            page_html,
            corrected,
            variants=variants,
            induction_variants=induction_variants,
            content_token_limit=content_token_limit,
            noise_token_limit=noise_token_limit,
            seed=seed,
        )
        if case is not None:
            cases.append(case)
        if len(cases) >= limit:
            break
    return cases


def _load_swde_ground_truth(
    root: Path,
    *,
    vertical: str,
    site: str,
) -> tuple[dict[str, dict[str, tuple[str, ...]]], list[str]]:
    directory = root / "groundtruth" / vertical
    prefix = f"{vertical}-{site}-"
    by_page: dict[str, dict[str, tuple[str, ...]]] = {}
    attributes: list[str] = []
    for path in sorted(directory.glob(f"{prefix}*.txt")):
        attribute = path.stem[len(prefix):]
        attributes.append(attribute)
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        for line in lines[2:]:
            columns = line.split("\t")
            if len(columns) < 2:
                continue
            page_id = columns[0].strip()
            try:
                count = int(columns[1])
            except ValueError:
                continue
            values = tuple(value for value in columns[2:2 + count] if value and value != "<NULL>")
            by_page.setdefault(page_id, {})[attribute] = values
    return by_page, attributes


def _dragnet_case(
    page_id: str,
    page_html: str,
    corrected: str,
    *,
    variants: int,
    induction_variants: int,
    content_token_limit: int,
    noise_token_limit: int,
    seed: str,
) -> DragnetSyntheticCase | None:
    corrected_main, _, corrected_comments = corrected.partition(_CORRECTED_COMMENT_MARKER)
    corrected_text = _normal_text(corrected_main + " " + corrected_comments)
    tokens = tokenize(page_html)
    content_candidates: list[int] = []
    noise_candidates: list[int] = []
    for index, token in enumerate(tokens):
        if token.kind != "text":
            continue
        normalized = _normal_text(token.raw)
        if len(normalized) < 12 or not any(char.isalpha() for char in normalized):
            continue
        if normalized in corrected_text:
            content_candidates.append(index)
        elif len(normalized) <= 240:
            noise_candidates.append(index)
    content_indices = _stable_indices(content_candidates, page_id, "content", seed, content_token_limit)
    noise_indices = _stable_indices(noise_candidates, page_id, "noise", seed, noise_token_limit)
    if len(content_indices) < 2 or not noise_indices:
        return None
    pages: list[BenchmarkPage] = []
    content_bases = {
        index: _normal_text(tokens[index].raw)
        for index in content_indices
    }
    for variant in range(variants):
        content_values = {
            index: f"{content_bases[index]} Benchmark variant {variant} segment {slot}."
            for slot, index in enumerate(content_indices)
        }
        noise_values = {
            index: hashlib.sha256(f"{seed}|{page_id}|{variant}|noise|{slot}".encode()).hexdigest()[:24]
            for slot, index in enumerate(noise_indices)
        }
        variant_html = _dragnet_fragment(page_id, content_values, noise_values)
        pages.append(BenchmarkPage(
            dataset="dragnet-synthetic",
            group=f"dragnet/{page_id}",
            page_id=f"{page_id}-{variant}",
            html=variant_html,
            roles={
                "content": tuple(content_values.values()),
                "noise": tuple(noise_values.values()),
            },
        ))
    return DragnetSyntheticCase(
        source_id=page_id,
        train_pages=tuple(pages[:induction_variants]),
        test_pages=tuple(pages[induction_variants:]),
        content_slot_count=len(content_indices),
        noise_slot_count=len(noise_indices),
    )


def _dragnet_fragment(page_id: str, content_values: dict[int, str], noise_values: dict[int, str]) -> str:
    content = "".join(
        f'<section class="content-slot-{slot}">{html_lib.escape(value)}</section>'
        for slot, value in enumerate(content_values.values())
    )
    noise = "".join(
        f'<div class="noise-slot-{slot}">{html_lib.escape(value)}</div>'
        for slot, value in enumerate(noise_values.values())
    )
    return (
        "<!doctype html><html><head>"
        f"<title>Dragnet benchmark source {html_lib.escape(page_id)}</title>"
        "</head><body><header>Stable benchmark header</header>"
        f"<main><article>{content}</article></main>"
        f'<aside class="rotating-noise">{noise}</aside>'
        "<footer>Stable benchmark footer</footer></body></html>"
    )


def _stable_indices(values: list[int], page_id: str, role: str, seed: str, limit: int) -> tuple[int, ...]:
    ranked = sorted(values, key=lambda index: _stable_key(seed, page_id, role, str(index)))
    return tuple(sorted(ranked[:max(0, limit)]))


def _base_url(page_html: str) -> str:
    matched = _BASE_URL_RE.search(page_html[:8192])
    return html_lib.unescape(matched.group(2)).strip() if matched is not None else ""


def _normal_text(value: str) -> str:
    return " ".join(html_lib.unescape(value).casefold().split())


def _stable_key(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


__all__ = [
    "BenchmarkGroup",
    "BenchmarkPage",
    "DragnetSyntheticCase",
    "build_dragnet_synthetic_cases",
    "load_swde_groups",
    "split_group",
]
