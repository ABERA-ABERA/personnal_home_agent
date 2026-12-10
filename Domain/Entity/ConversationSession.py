"""会话列表的摘要与会话状态。"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from Domain.Entity.User import Base


class ConversationSession(Base):
    """每个用户的每个 thread_id 对应一条会话摘要。"""

    __tablename__ = "t_agent_session"
    __table_args__ = ({"schema": "public"},)

    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("public.User.id", ondelete="CASCADE", name="fk_agent_session_user"),
        primary_key=True,
    )
    thread_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    first_user_question: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(String(80))
    is_pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    is_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP"),
    )


Index(
    "ix_agent_session_list",
    ConversationSession.user_id,
    ConversationSession.is_pinned.desc(),
    ConversationSession.updated_at.desc(),
    ConversationSession.thread_id,
    postgresql_where=ConversationSession.is_deleted.is_(False),
)
