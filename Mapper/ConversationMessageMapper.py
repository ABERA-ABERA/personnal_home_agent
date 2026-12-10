"""对话消息表的写入 Mapper。"""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from Core.postgresql import DBSession
from Domain.Entity.ConversationMessage import ConversationMessage


class ConversationMessageMapper:
    """负责将用户消息和 Agent 最终回复写入对话记录表。"""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def create(
        self,
        *,
        user_id: UUID,
        role: Literal[0, 1],
        thread_id: str,
        content: str,
    ) -> ConversationMessage:
        """新增一条对话消息；session_seq 由数据库触发器生成。"""
        message = ConversationMessage(
            user_id=user_id,
            role=role,
            thread_id=thread_id,
            content=content,
        )
        self.db.add(message)
        await self.db.flush()
        return message

    async def list_sessions(self, user_id: UUID) -> list[dict[str, object]]:
        """按用户汇总会话 ID、首条用户消息和创建/更新时间。"""
        active_messages = ConversationMessage.is_deleted.is_(False)
        summaries_stmt = (
            select(
                ConversationMessage.thread_id.label("thread_id"),
                func.min(ConversationMessage.created_at).label("created_at"),
                func.max(ConversationMessage.created_at).label("updated_at"),
            )
            .where(ConversationMessage.user_id == user_id, active_messages)
            .group_by(ConversationMessage.thread_id)
            .order_by(func.max(ConversationMessage.created_at).desc())
        )
        summaries = (await self.db.execute(summaries_stmt)).mappings().all()
        if not summaries:
            return []

        first_user_messages = (
            select(
                ConversationMessage.thread_id.label("thread_id"),
                ConversationMessage.content.label("title"),
                func.row_number()
                .over(
                    partition_by=ConversationMessage.thread_id,
                    order_by=(ConversationMessage.session_seq.asc(), ConversationMessage.id.asc()),
                )
                .label("row_number"),
            )
            .where(
                ConversationMessage.user_id == user_id,
                ConversationMessage.role == 0,
                active_messages,
            )
            .subquery()
        )
        titles_stmt = select(
            first_user_messages.c.thread_id,
            first_user_messages.c.title,
        ).where(first_user_messages.c.row_number == 1)
        titles = {
            row.thread_id: row.title
            for row in (await self.db.execute(titles_stmt)).all()
        }

        return [
            {
                "thread_id": row["thread_id"],
                "title": titles.get(row["thread_id"]),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
            for row in summaries
        ]

    async def list_messages(self, user_id: UUID, thread_id: str) -> list[ConversationMessage]:
        """按会话顺序读取指定用户的消息，包含软删除标记供前端筛选。"""
        stmt = (
            select(ConversationMessage)
            .where(
                ConversationMessage.user_id == user_id,
                ConversationMessage.thread_id == thread_id,
            )
            .order_by(ConversationMessage.session_seq.asc())
        )
        result = await self.db.execute(stmt)
        return list(result.scalars().all())


def get_conversation_message_mapper(db: DBSession) -> ConversationMessageMapper:
    """把请求级数据库会话注入对话消息 Mapper。"""
    return ConversationMessageMapper(db)


ConversationMessageMapperDep = Annotated[
    ConversationMessageMapper,
    Depends(get_conversation_message_mapper, scope="function"),
]
