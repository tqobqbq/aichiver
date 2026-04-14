from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.db.models import ContentTypeCode, RequestMethodCode, SchemeCode


class BidirectionalCodebook:
    def __init__(self, model) -> None:
        self.model = model

    def get_or_create(self, db: Session, name: str) -> int:
        name = (name or "").strip().lower()
        row = db.query(self.model).filter(self.model.name == name).one_or_none()
        if row is None:
            row = self.model(name=name)
            db.add(row)
            db.flush()
        return row.id


scheme_codes = BidirectionalCodebook(SchemeCode)
request_method_codes = BidirectionalCodebook(RequestMethodCode)
content_type_codes = BidirectionalCodebook(ContentTypeCode)
