from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from webarchiver.db.enums import DdlMode, ScriptStatus
from webarchiver.db.model_base import Base, CreatedOnlyMixin, JSONB


def _enum_values(enum_cls: type) -> list[str]:
    return [member.value for member in enum_cls]


class SchemeCode(CreatedOnlyMixin, Base):
    __tablename__ = "scheme_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(32), unique=True, index=True)


class RequestMethodCode(CreatedOnlyMixin, Base):
    __tablename__ = "request_method_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(32), unique=True, index=True)


class ContentTypeCode(CreatedOnlyMixin, Base):
    __tablename__ = "content_type_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Response Content-Type headers are remote data and can legitimately exceed
    # the request-side 255-character validation bound.
    name: Mapped[str] = mapped_column(Text, unique=True, index=True)


class CrawlerScript(CreatedOnlyMixin, Base):
    __tablename__ = "crawler_scripts"

    id: Mapped[int] = mapped_column(primary_key=True)
    script_path: Mapped[str] = mapped_column(Text, unique=True, index=True)
    status: Mapped[ScriptStatus] = mapped_column(
        Enum(ScriptStatus, name="script_status", values_callable=_enum_values),
        default=ScriptStatus.DRAFT,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class ScriptTrial(CreatedOnlyMixin, Base):
    __tablename__ = "script_trials"

    id: Mapped[int] = mapped_column(primary_key=True)
    script_id: Mapped[int] = mapped_column(ForeignKey("crawler_scripts.id"), index=True)
    capture_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    capture_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ddl_mode: Mapped[DdlMode] = mapped_column(
        Enum(DdlMode, name="ddl_mode", values_callable=_enum_values),
        default=DdlMode.SIMULATE,
    )
    success: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    self_validation_passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    validation_report_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
