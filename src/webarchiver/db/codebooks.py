from __future__ import annotations

from collections.abc import Callable

from sqlalchemy.orm import Session

from webarchiver.db.concurrency import add_or_get_on_conflict
from webarchiver.db.models import ContentTypeCode, RequestMethodCode, SchemeCode
from webarchiver.http_content_type import normalize_content_type_header


class BidirectionalCodebook:
    def __init__(self, model, *, normalize: Callable[[object], str | None] | None = None) -> None:
        self.model = model
        self._normalize = normalize or _normalize_token

    def get_or_create(self, db: Session, name: str) -> int:
        normalized_name = self._normalize(name)
        if not normalized_name:
            raise ValueError("codebook name must not be empty")

        def lookup():
            return db.query(self.model).filter(self.model.name == normalized_name).one_or_none()

        row = lookup()
        if row is None:
            row = add_or_get_on_conflict(
                db,
                self.model(name=normalized_name),
                lookup,
            )
        return row.id


def _normalize_token(value: object) -> str | None:
    normalized = str(value or "").strip().lower()
    return normalized or None


scheme_codes = BidirectionalCodebook(SchemeCode)
request_method_codes = BidirectionalCodebook(RequestMethodCode)
content_type_codes = BidirectionalCodebook(
    ContentTypeCode,
    normalize=normalize_content_type_header,
)
