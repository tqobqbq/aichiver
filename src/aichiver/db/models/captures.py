from __future__ import annotations

from uuid import UUID

from sqlalchemy import (
    Index,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID as PostgreSQLUUID
from sqlalchemy.orm import Mapped, mapped_column

from aichiver.artifact_identity import (
    artifact_content_hash,
    artifact_size_bytes,
)
from aichiver.artifact_locator import unpack_artifact_id
from aichiver.db.enums import GetUrlErrorKind, UrlKind
from aichiver.db.models.base import (
    Base,
    SignedInt16,
    SignedInt32,
    SignedInt64,
    SignedInt16Enum,
    surrogate_id,
)


class ArtifactFile(Base):
    __tablename__ = "artifact_files"

    written_bytes: Mapped[int] = mapped_column(SignedInt64, default=0, nullable=False)
    # File numbers are packed into non-negative Artifact locators. Bootstrap
    # inserts file 0; generated files count upward from 1.
    id: Mapped[int] = surrogate_id(SignedInt32, start=1)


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
    content_key: Mapped[UUID] = mapped_column(
        PostgreSQLUUID(as_uuid=True),
        nullable=False,
    )

    @property
    def file_id(self) -> int:
        return unpack_artifact_id(self.id)[0]

    @property
    def offset(self) -> int:
        return unpack_artifact_id(self.id)[1]

    @property
    def size_bytes(self) -> int:
        return artifact_size_bytes(self.content_key)

    @property
    def content_hash(self) -> bytes:
        return artifact_content_hash(self.content_key)


class _CaptureColumns:
    url_kind: Mapped[UrlKind | None] = mapped_column(SignedInt16Enum(UrlKind), nullable=True)
    id: Mapped[int] = mapped_column(
        SignedInt64,
        primary_key=True,
        autoincrement=False,
        sort_order=-10,
    )
    url_id: Mapped[int] = mapped_column(
        SignedInt32,
        nullable=False,
        sort_order=10,
    )
    content_type_code: Mapped[int] = mapped_column(SignedInt16, nullable=False, sort_order=20)
    http_status: Mapped[int | None] = mapped_column(SignedInt16, nullable=True, sort_order=30)
    final_url_override: Mapped[str | None] = mapped_column(Text, nullable=True, sort_order=40)
    error_kind: Mapped[GetUrlErrorKind | None] = mapped_column(SignedInt16Enum(GetUrlErrorKind), nullable=True, sort_order=50)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True, sort_order=60)


class GetCapture(_CaptureColumns, Base):
    __tablename__ = "get_captures"
    __table_args__ = (Index("ix_get_captures_url_id", "url_id", "id"),)

    artifact_id: Mapped[int | None] = mapped_column(
        SignedInt64,
        nullable=True,
    )


class PostCapture(_CaptureColumns, Base):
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
    )

    request_artifact_id: Mapped[int] = mapped_column(
        SignedInt64,
        nullable=False,
    )
    response_artifact_id: Mapped[int | None] = mapped_column(
        SignedInt64,
        nullable=True,
    )
