"""Conversation message ORM model for PostgreSQL."""

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.schema import FetchedValue

from Domain.Entity.User import Base


class ConversationMessage(Base):
    """一条用户或 Agent 消息；0 表示用户，1 表示 Agent。"""

    __tablename__ = "ConversationMessage"
    __table_args__ = (
        CheckConstraint("role IN (0, 1)", name="ck_conversation_message_role"),
        CheckConstraint(
            "price IS NULL OR price >= 0",
            name="ck_conversation_message_price_nonnegative",
        ),
        UniqueConstraint(
            "user_id",
            "thread_id",
            "session_seq",
            name="uq_conversation_message_thread_seq",
        ),
        Index(
            "ix_conversation_message_active_order",
            "user_id",
            "thread_id",
            "session_seq",
            postgresql_where=text("is_deleted = false"),
        ),
        Index(
            "ix_conversation_message_pinned",
            "user_id",
            "thread_id",
            "created_at",
            postgresql_where=text("is_pinned = true AND is_deleted = false"),
        ),
        {"schema": "public"},
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("public.User.id", ondelete="CASCADE", name="fk_conversation_message_user"),
        nullable=False,
    )
    role: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    thread_id: Mapped[str] = mapped_column(String(255), nullable=False)
    # 由 PostgreSQL trigger 按 user_id + thread_id 原子递增。
    session_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=FetchedValue())
    content: Mapped[str] = mapped_column(Text, nullable=False)
    price: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    usage: Mapped[dict[str, Any] | None] = mapped_column("usage", JSONB, server_default=text("NULL"))
    cache_hit: Mapped[bool | None] = mapped_column(Boolean, server_default=text("NULL"))
    is_pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    is_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP"),
    )
