from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from webarchiver.db.enums import CaptureStatus, TriggerType
from webarchiver.db.model_base import Base, BigIntPk, CreatedOnlyMixin, SoftDeleteMixin, TimestampMixin


def _enum_values(enum_cls: type) -> list[str]:
    return [member.value for member in enum_cls]


class ArtifactFile(Base):
    __tablename__ = "artifact_files"

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    written_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)


class Artifact(CreatedOnlyMixin, SoftDeleteMixin, Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        UniqueConstraint("size_bytes", "content_hash", name="uq_artifacts_size_hash"),
        Index("ix_artifacts_file_offset", "file_id", "offset"),
    )

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("artifact_files.id"), index=True, nullable=False)
    offset: Mapped[int] = mapped_column(BigInteger, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(32), index=True, nullable=False)

    @property
    def storage_path(self) -> str:
        return f"artifact-pack://{self.file_id}/{self.offset}/{self.size_bytes}"


class RequestBody(Base):
    __tablename__ = "request_bodies"
    __table_args__ = (
        UniqueConstraint(
            "artifact_id",
            "request_content_type_code",
            name="uq_request_bodies_artifact_content_type",
        ),
    )

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    artifact_id: Mapped[int] = mapped_column(ForeignKey("artifacts.id"), nullable=False)
    request_content_type_code: Mapped[int] = mapped_column(
        ForeignKey("content_type_codes.id"),
        nullable=False,
    )


class GetCapture(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "get_captures"

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("get_urls.id"), index=True)
    script_id: Mapped[int] = mapped_column(ForeignKey("crawler_scripts.id"), index=True)
    artifact_id: Mapped[int | None] = mapped_column(ForeignKey("artifacts.id"), nullable=True)
    artifact_processor_script_id: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    proxy_endpoint_id: Mapped[int | None] = mapped_column(ForeignKey("proxy_endpoints.id"), nullable=True)
    trigger_type: Mapped[TriggerType] = mapped_column(
        Enum(TriggerType, name="trigger_type", values_callable=_enum_values),
        default=TriggerType.SEED,
    )
    status: Mapped[CaptureStatus] = mapped_column(
        Enum(CaptureStatus, name="capture_status", values_callable=_enum_values),
        default=CaptureStatus.PENDING,
    )
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_type_code: Mapped[int | None] = mapped_column(ForeignKey("content_type_codes.id"), nullable=True)
    final_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PostCapture(TimestampMixin, SoftDeleteMixin, Base):
    """One fire-once POST invocation: endpoint + the exact request body sent."""

    __tablename__ = "post_captures"
    __table_args__ = (
        Index("ix_post_captures_request_body_url", "request_body_id", "url_id"),
    )

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("post_urls.id"), index=True)
    script_id: Mapped[int] = mapped_column(ForeignKey("crawler_scripts.id"), index=True)
    request_body_id: Mapped[int] = mapped_column(ForeignKey("request_bodies.id"), nullable=False)
    response_artifact_id: Mapped[int | None] = mapped_column(ForeignKey("artifacts.id"), nullable=True)
    artifact_processor_script_id: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    proxy_endpoint_id: Mapped[int | None] = mapped_column(ForeignKey("proxy_endpoints.id"), nullable=True)
    trigger_type: Mapped[TriggerType] = mapped_column(
        Enum(TriggerType, name="trigger_type", values_callable=_enum_values),
        default=TriggerType.SEED,
    )
    status: Mapped[CaptureStatus] = mapped_column(
        Enum(CaptureStatus, name="capture_status", values_callable=_enum_values),
        default=CaptureStatus.PENDING,
    )
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_type_code: Mapped[int | None] = mapped_column(ForeignKey("content_type_codes.id"), nullable=True)
    final_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ReplayUrlkeyCaptureIndex(TimestampMixin, Base):
    __tablename__ = "replay_urlkey_capture_index"
    __table_args__ = (
        UniqueConstraint("capture_kind", "capture_id", name="uq_replay_urlkey_capture_index_capture"),
        Index("ix_replay_urlkey_capture_index_lookup", "urlkey_hash_prefix", "urlkey", "timestamp", "capture_kind", "capture_id"),
        Index("ix_replay_urlkey_capture_index_capture_datetime", "capture_datetime"),
    )

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    urlkey_hash_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    urlkey: Mapped[str] = mapped_column(Text, nullable=False)
    timestamp: Mapped[str] = mapped_column(String(14), nullable=False)
    capture_datetime: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    capture_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    capture_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # get/post capture ids live in different tables; the polymorphic pair
    # (capture_kind, capture_id) cannot carry a single FK, and neither can a
    # url id that may point at either get_urls or post_urls.
    url_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mime: Mapped[str | None] = mapped_column(String(255), nullable=True)
    digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
