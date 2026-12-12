"""会话和对话消息表的读写。"""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from Core.postgresql import DBSession
from Domain.Entity.ConversationMessage import ConversationMessage
from Domain.Entity.ConversationSession import ConversationSession


class ConversationDeletedError(LookupError):
    """尝试向已软删除的会话追加消息。"""


class ConversationMessageMapper:
    """通过用户和 thread_id 隔离会话及消息。"""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def _lock_thread(self, user_id: UUID, thread_id: str) -> None:
        """事务内串行化同一会话的写操作，避免消息序号竞争和写入、软删除交错。"""
        # 复用消息序号触发器的 advisory lock；事务提交或回滚时由 PostgreSQL 释放。
        # 它保护数据库写入，与跨请求保护 Agent 执行的 Redis 会话锁作用范围不同。
        key = f"{user_id}:{thread_id}"
        await self.db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))

    async def is_thread_deleted(self, user_id: UUID, thread_id: str) -> bool:
        """已标记软删除的会话不能继续使用。"""
        stmt = select(ConversationSession.is_deleted).where(
            ConversationSession.user_id == user_id,
            ConversationSession.thread_id == thread_id,
        )
        return bool(await self.db.scalar(stmt))

    async def create(
        self,
        *,
        user_id: UUID,
        role: Literal[0, 1],
        thread_id: str,
        content: str,
        message_id: UUID | None = None,
    ) -> ConversationMessage:
        """写入消息，同时维护会话摘要、首问及更新时间。"""
        await self._lock_thread(user_id, thread_id)
        conversation = await self.db.get(ConversationSession, (user_id, thread_id))
        new_session = conversation is None
        if new_session:
            conversation = ConversationSession(user_id=user_id, thread_id=thread_id)
            self.db.add(conversation)
        elif conversation.is_deleted:
            raise ConversationDeletedError

        if message_id is not None:
            # 完成通知可能在消息已提交、Redis 尚未确认时重投。
            previous = await self.db.get(ConversationMessage, message_id)
            if previous is not None:
                if (previous.user_id, previous.thread_id, previous.role) != (user_id, thread_id, role):
                    raise ValueError("消息归属不匹配")
                return previous

        if role == 0 and conversation.first_user_question is None:
            conversation.first_user_question = content
            if conversation.title is None:
                conversation.title = content.strip()[:80] or None
        if new_session:
            # 消息的组合外键要求会话行先写入。
            await self.db.flush()

        message = ConversationMessage(
            user_id=user_id,
            role=role,
            thread_id=thread_id,
            content=content,
        )
        if message_id is not None:
            message.id = message_id
        self.db.add(message)
        await self.db.flush()
        conversation.updated_at = max(conversation.updated_at, message.created_at)
        return message

    async def list_sessions(self, user_id: UUID) -> list[dict[str, object]]:
        """直接查会话摘要，列表无需扫描或聚合消息。"""
        stmt = (
            select(
                ConversationSession.thread_id,
                ConversationSession.title,
                ConversationSession.created_at,
                ConversationSession.updated_at,
                ConversationSession.is_pinned,
            )
            .where(
                ConversationSession.user_id == user_id,
                ConversationSession.is_deleted.is_(False),
            )
            .order_by(
                ConversationSession.is_pinned.desc(),
                ConversationSession.updated_at.desc(),
                ConversationSession.thread_id.asc(),
            )
        )
        rows = (await self.db.execute(stmt)).mappings().all()
        return [dict(row) for row in rows]

    async def list_messages(self, user_id: UUID, thread_id: str) -> list[ConversationMessage]:
        """按会话顺序读取指定用户的未删除消息。"""
        stmt = (
            select(ConversationMessage)
            .join(ConversationSession)
            .where(
                ConversationMessage.user_id == user_id,
                ConversationMessage.thread_id == thread_id,
                ConversationMessage.is_deleted.is_(False),
                ConversationSession.is_deleted.is_(False),
            )
            .order_by(ConversationMessage.session_seq.asc())
        )
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    async def set_pinned(self, user_id: UUID, thread_id: str, is_pinned: bool) -> bool:
        """更新会话摘要的置顶状态。"""
        return await self._update_session(user_id, thread_id, is_pinned=is_pinned)

    async def rename(self, user_id: UUID, thread_id: str, title: str) -> bool:
        """更新会话摘要的显示名称，保留原始首问。"""
        return await self._update_session(user_id, thread_id, title=title)

    async def _update_session(self, user_id: UUID, thread_id: str, **values: bool | str) -> bool:
        await self._lock_thread(user_id, thread_id)
        result = await self.db.execute(
            update(ConversationSession)
            .where(
                ConversationSession.user_id == user_id,
                ConversationSession.thread_id == thread_id,
                ConversationSession.is_deleted.is_(False),
            )
            .values(**values)
        )
        return result.rowcount > 0

    async def soft_delete(self, user_id: UUID, thread_id: str) -> bool:
        """在同一个事务中软删除会话和关联消息。"""
        if not await self._update_session(user_id, thread_id, is_deleted=True, is_pinned=False):
            return False
        await self.db.execute(
            update(ConversationMessage)
            .where(
                ConversationMessage.user_id == user_id,
                ConversationMessage.thread_id == thread_id,
                ConversationMessage.is_deleted.is_(False),
            )
            .values(is_deleted=True)
        )
        return True


def get_conversation_message_mapper(db: DBSession) -> ConversationMessageMapper:
    """把请求级数据库会话注入对话消息 Mapper。"""
    return ConversationMessageMapper(db)


ConversationMessageMapperDep = Annotated[
    ConversationMessageMapper,
    Depends(get_conversation_message_mapper, scope="function"),
]
