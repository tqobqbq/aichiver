from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from webarchiver.db.models import BranchYieldMetric
from webarchiver.scoring.topic_link_scorer import TOPIC_LINK_SCORER_VERSION


@dataclass(frozen=True, slots=True)
class BranchYieldMaps:
    by_host: dict[str, int]
    by_path_signature: dict[str, int]


def empty_maps() -> BranchYieldMaps:
    return BranchYieldMaps(by_host={}, by_path_signature={})


def load_maps(db: object, scorer_version: str = TOPIC_LINK_SCORER_VERSION) -> BranchYieldMaps:
    try:
        rows = (
            db.query(BranchYieldMetric)
            .filter(
                BranchYieldMetric.scorer_version == scorer_version,
            )
            .order_by(BranchYieldMetric.scope_type.asc(), BranchYieldMetric.scope_key.asc())
            .limit(2000)
            .all()
        )
        by_host = {
            str(row.scope_key): int(row.yield_score)
            for row in rows
            if getattr(row, "scope_type", None) == "host" and getattr(row, "scope_key", None)
        }
        by_path_signature = {
            str(row.scope_key): int(row.yield_score)
            for row in rows
            if getattr(row, "scope_type", None) == "path_signature" and getattr(row, "scope_key", None)
        }
        return BranchYieldMaps(by_host=by_host, by_path_signature=by_path_signature)
    except (AttributeError, TypeError):
        return empty_maps()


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
