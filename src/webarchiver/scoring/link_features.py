from __future__ import annotations

from dataclasses import dataclass

from webarchiver.scoring.link_context import LinkDomContext


@dataclass(frozen=True, slots=True)
class LinkFeatures:
    """Evidence available before fetching a link target.

    This object deliberately contains no target URL data.  The target address
    is a fetch identity and safety concern, not a relevance signal.
    """

    anchor_text: str | None
    surrounding_text: str | None
    dom: LinkDomContext
    source_page_score: int


def compute_features(
    *,
    anchor_text: str | None = None,
    surrounding_text: str | None = None,
    dom: LinkDomContext | None = None,
    source_page_score: int = 0,
) -> LinkFeatures:
    return LinkFeatures(
        anchor_text=anchor_text,
        surrounding_text=surrounding_text,
        dom=dom or LinkDomContext(),
        source_page_score=source_page_score,
    )
