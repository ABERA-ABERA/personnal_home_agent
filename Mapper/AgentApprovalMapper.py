"""用户可见的审批消息始终关联未删除的原会话。"""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from Domain.Entity.AgentApproval import AgentApproval
from Domain.Entity.ConversationMessage import ConversationMessage
from Domain.Entity.ConversationSession import ConversationSession
from Mapper.ConversationMessageMapper import ConversationDeletedError


class AgentApprovalMapper:
    def __init__(self, db: AsyncSession):
        self.db = db

    @staticmethod
    def _visible(user_id: UUID):
        return select(AgentApproval).join(ConversationSession).where(
            AgentApproval.user_id == user_id, ConversationSession.is_deleted.is_(False),
        )

    async def list_messages(
        self, user_id: UUID, thread_id: str | None, pending_only: bool,
    ) -> list[AgentApproval]:
        query = self._visible(user_id)
        if thread_id is not None:
            query = query.where(AgentApproval.thread_id == thread_id)
        if pending_only:
            query = query.where(AgentApproval.status == "pending")
        result = await self.db.execute(query.order_by(AgentApproval.created_at, AgentApproval.id))
        return list(result.scalars())

    async def get(self, user_id: UUID, approval_id: UUID, *, lock: bool = False) -> AgentApproval | None:
        query = self._visible(user_id).where(AgentApproval.id == approval_id)
        if lock:
            query = query.with_for_update()
        return await self.db.scalar(query)

    async def register(self, requests: list[AgentApproval]) -> list[AgentApproval]:
        """同一子线程持有执行租约。锁定会话，避免与软删除并发写入。"""
        first = requests[0]
        session = await self.db.scalar(select(ConversationSession).where(
            ConversationSession.user_id == first.user_id,
            ConversationSession.thread_id == first.thread_id,
            ConversationSession.is_deleted.is_(False),
        ).with_for_update())
        if session is None:
            raise ConversationDeletedError
        result = await self.db.execute(select(AgentApproval).where(
            AgentApproval.user_id == first.user_id,
            AgentApproval.thread_id == first.thread_id,
            AgentApproval.run_id == first.run_id,
            AgentApproval.id.in_([req.id for req in requests]),
        ))
        rows = {row.id: row for row in result.scalars()}
        if len(rows) < len(requests):
            anchor = await self.db.scalar(select(ConversationMessage.id).where(
                ConversationMessage.user_id == first.user_id,
                ConversationMessage.thread_id == first.thread_id,
                ConversationMessage.is_deleted.is_(False),
            ).order_by(ConversationMessage.session_seq.desc()).limit(1))
            for req in requests:
                if req.id not in rows:
                    req.after_message_id = anchor
                    self.db.add(req)
                    rows[req.id] = req
            await self.db.flush()
        return list(rows.values())

    async def resolve(self, row: AgentApproval, status: str) -> bool:
        row.status = status
        row.resolved_at = datetime.now(UTC)
        await self.db.flush()
        remaining = await self.db.scalar(select(AgentApproval.id).where(
            AgentApproval.run_id == row.run_id,
            AgentApproval.status == "pending",
        ).limit(1))
        return remaining is None

    async def cancel(self, run_id: UUID) -> int:
        result = await self.db.execute(update(AgentApproval).where(
            AgentApproval.run_id == run_id, AgentApproval.status == "pending",
        ).values(status="cancelled", resolved_at=datetime.now(UTC)))
        return result.rowcount

    async def cancel_thread(self, user_id: UUID, thread_id: str) -> set[UUID]:
        """在会话软删除事务中作废待审批项，保留已经处理的决定。"""
        result = await self.db.execute(update(AgentApproval).where(
            AgentApproval.user_id == user_id,
            AgentApproval.thread_id == thread_id,
            AgentApproval.status == "pending",
        ).values(status="cancelled", resolved_at=datetime.now(UTC)).returning(AgentApproval.run_id))
        return set(result.scalars())
