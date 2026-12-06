import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, ForeignKeyConstraint, Index, String, Text, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDv7Mixin


class Task(UUIDv7Mixin, TimestampMixin, Base):
    """Tenant-scoped task belonging to a project via composite FK (org_id, project_id)."""

    __tablename__ = "tasks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "project_id"],
            ["projects.org_id", "projects.id"],
            name="fk_tasks_org_id_project_id_projects",
            ondelete="CASCADE",
        ),
        Index(
            "ix_tasks_org_id_created_at_id",
            "org_id",
            text("created_at DESC"),
            text("id DESC"),
        ),
        Index(
            "ix_tasks_org_id_project_id_created_at_id",
            "org_id",
            "project_id",
            text("created_at DESC"),
            text("id DESC"),
        ),
        Index("ix_tasks_org_id_assignee_id", "org_id", "assignee_id"),
        Index("ix_tasks_org_id_status", "org_id", "status"),
        Index("ix_tasks_created_by", "created_by"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        server_default=text("''"),
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="todo",
        server_default=text("'todo'"),
    )
    priority: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="medium",
        server_default=text("'medium'"),
    )
    assignee_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    due_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
