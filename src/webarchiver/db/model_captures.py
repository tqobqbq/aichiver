from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Index,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PostgreSQLUUID
from sqlalchemy.orm import Mapped, mapped_column

from webarchiver.artifact_identity import (
    artifact_content_hash,
    artifact_size_bytes,
)
from webarchiver.artifact_locator import artifact_file_id, artifact_offset
from webarchiver.db.model_base import (
    Base,
    PROJECT_SECOND_NOW_SQL,
    ProjectSecond,
    SignedInt16,
    SignedInt32,
    SignedInt64,
)


class ArtifactFile(Base):
    __tablename__ = "artifact_files"

    written_bytes: Mapped[int] = mapped_column(SignedInt64, default=0, nullable=False)
    id: Mapped[int] = mapped_column(SignedInt32, primary_key=True)


class Artifact(Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        UniqueConstraint("content_key", name="uq_artifacts_content_key"),
    )

    id: Mapped[int] = mapped_column(
        SignedInt64,
        primary_key=True,
        autoincrement=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    content_key: Mapped[UUID] = mapped_column(
        PostgreSQLUUID(as_uuid=True),
        nullable=False,
    )

    @property
    def file_id(self) -> int:
        return artifact_file_id(self.id)

    @property
    def offset(self) -> int:
        return artifact_offset(self.id)

    @property
    def size_bytes(self) -> int:
        return artifact_size_bytes(self.content_key)

    @property
    def content_hash(self) -> bytes:
        return artifact_content_hash(self.content_key)

    @property
    def storage_path(self) -> str:
        return f"artifact-pack://{self.file_id}/{self.offset}/{self.size_bytes}"


class GetCapture(Base):
    __tablename__ = "get_captures"
    __table_args__ = (
        Index("ix_get_captures_artifact_id_id", "artifact_id", "id"),
        Index("ix_get_captures_url_id", "url_id", "id"),
    )

    id: Mapped[int] = mapped_column(
        SignedInt64,
        primary_key=True,
        autoincrement=False,
    )
    artifact_id: Mapped[int] = mapped_column(
        SignedInt64,
        nullable=False,
    )
    url_id: Mapped[int] = mapped_column(
        SignedInt32,
        nullable=False,
    )
    content_type_code: Mapped[int] = mapped_column(
        SignedInt32,
        nullable=False,
    )
    proxy_endpoint_id: Mapped[int | None] = mapped_column(
        SignedInt16,
        nullable=True,
    )
    http_status: Mapped[int | None] = mapped_column(SignedInt16, nullable=True)
    final_url_override: Mapped[str | None] = mapped_column(Text, nullable=True)


class PostCapture(Base):
    """One fire-once POST invocation: endpoint + the exact request body sent."""

    __tablename__ = "post_captures"
    __table_args__ = (
        Index("ix_post_captures_url_id", "url_id", "id"),
        Index(
            "ix_post_captures_request_artifact_url",
            "request_artifact_id",
            "url_id",
            "id",
        ),
        Index(
            "ix_post_captures_response_artifact_id_id",
            "response_artifact_id",
            "id",
        ),
    )

    id: Mapped[int] = mapped_column(
        SignedInt64,
        primary_key=True,
        autoincrement=False,
    )
    request_artifact_id: Mapped[int] = mapped_column(
        SignedInt64,
        nullable=False,
    )
    response_artifact_id: Mapped[int] = mapped_column(
        SignedInt64,
        nullable=False,
    )
    url_id: Mapped[int] = mapped_column(
        SignedInt32,
        nullable=False,
    )
    content_type_code: Mapped[int] = mapped_column(
        SignedInt32,
        nullable=False,
    )
    proxy_endpoint_id: Mapped[int | None] = mapped_column(
        SignedInt16,
        nullable=True,
    )
    http_status: Mapped[int | None] = mapped_column(SignedInt16, nullable=True)
    final_url_override: Mapped[str | None] = mapped_column(Text, nullable=True)
