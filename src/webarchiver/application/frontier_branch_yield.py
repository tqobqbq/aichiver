from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True, slots=True)
class BranchYieldMaps:
    by_host: dict[str, int]
    by_path_signature: dict[str, int]


def empty_maps() -> BranchYieldMaps:
    return BranchYieldMaps(by_host={}, by_path_signature={})


def path_signature(url: str) -> str:
    path = urlsplit(url).path or "/"
    return re.sub(r"/\d+(?=/|$)", "/:id", path)


def adjustment(
    branch_yield_maps: BranchYieldMaps,
    *,
    host_key: str | None,
    path_signature: str | None,
) -> int:
    raw = 0
    if host_key is not None:
        raw += branch_yield_maps.by_host.get(host_key, 0)
    if path_signature is not None:
        raw += branch_yield_maps.by_path_signature.get(path_signature, 0)
    return max(-10, min(10, round(raw / 8)))


def score(
    branch_yield_maps: BranchYieldMaps,
    *,
    host_key: str | None,
    path_signature: str | None,
) -> int | None:
    _ = path_signature
    if host_key is None:
        return None
    return branch_yield_maps.by_host.get(host_key)
