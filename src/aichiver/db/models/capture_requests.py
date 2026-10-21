"""Durable explicit capture requests; POST endpoints themselves are not a queue."""
from datetime import datetime

from sqlalchemy import Index, LargeBinary, String, Text, text
from sqlalchemy.dialects.postgresql import DOUBLE_PRECISION, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from aichiver.db.models.base import Base, ProjectSecond, SignedInt32, PROJECT_SECOND_NOW_SQL, surrogate_id


class CaptureRequest(Base):
    __tablename__ = "capture_requests"
    __table_args__ = (
        Index("ix_capture_requests_pending", "next_attempt_at", "id", postgresql_where=text("state = 'pending'")),
        Index("ix_capture_requests_get_pending", "url_id", postgresql_where=text("method = 'GET' AND state IN ('pending', 'running')")),
    )

    id: Mapped[int] = surrogate_id(SignedInt32)
    created_at: Mapped[datetime] = mapped_column(ProjectSecond, server_default=text(PROJECT_SECOND_NOW_SQL))
    full_domain_id: Mapped[int] = mapped_column(SignedInt32)
    url_id: Mapped[int] = mapped_column(SignedInt32)
    url: Mapped[str] = mapped_column(Text)
    method: Mapped[str] = mapped_column(String(4))
    body: Mapped[bytes] = mapped_column(LargeBinary)
    content_type: Mapped[str | None] = mapped_column(Text)
    proxy_url: Mapped[str | None] = mapped_column(Text)
    max_seconds: Mapped[float] = mapped_column(DOUBLE_PRECISION)
    next_attempt_at: Mapped[datetime | None] = mapped_column(ProjectSecond)
    state: Mapped[str] = mapped_column(String(16), default="pending")
    result: Mapped[dict | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
