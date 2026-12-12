"""独立于模型消息的会话审批记录。"""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKeyConstraint, Index, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from Domain.Entity.User import Base


class AgentApproval(Base):
    __tablename__ = "t_agent_approval"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "thread_id"],
            ["public.t_agent_session.user_id", "public.t_agent_session.thread_id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("run_id", "interrupt_id"),
        CheckConstraint("status IN ('pending', 'approved', 'rejected', 'cancelled')"),
        Index("ix_approval_owner_status", "user_id", "status", "created_at"),
        Index("ix_approval_thread", "user_id", "thread_id", "created_at"),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    user_id: Mapped[UUID] = mapped_column(Uuid)
    thread_id: Mapped[str] = mapped_column(String(255))
    run_id: Mapped[UUID] = mapped_column(Uuid)
    interrupt_id: Mapped[str] = mapped_column(String(255))
    agent_name: Mapped[str]
    tool_name: Mapped[str]
    tool_args: Mapped[dict] = mapped_column(JSON)
    after_message_id: Mapped[UUID | None] = mapped_column(Uuid)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
