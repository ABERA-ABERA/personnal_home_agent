"""会话查询、置顶、改名和软删除业务逻辑。"""

from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException

from Core.checkpointer import build_thread_id
from Domain.VO.ConversationVO import ConversationMessageVO, ConversationSessionVO
from Service.AgentApprovalService import AgentApprovalService, AgentApprovalServiceDep
from Mapper.ConversationMessageMapper import (
    ConversationMessageMapper,
    ConversationMessageMapperDep,
)


class ConversationService:
    """按已验证的用户 ID 查询和修改会话。"""

    def __init__(self, mapper: ConversationMessageMapper, approvals: AgentApprovalService | None = None) -> None:
        self.mapper = mapper
        self.approvals = approvals

    async def list_sessions(self, user_id: UUID) -> list[ConversationSessionVO]:
        """返回当前用户的会话摘要，置顶优先。"""
        rows = await self.mapper.list_sessions(user_id)
        prefix = f"{user_id}:"
        sessions: list[ConversationSessionVO] = []
        for row in rows:
            thread_id = str(row["thread_id"])
            # Mapper 已按 user_id 查询；这里再校验 thread_id 前缀，避免异常数据跨用户出现在列表中。
            if not thread_id.startswith(prefix):
                continue
            session_id = thread_id[len(prefix) :]
            if not session_id:
                continue
            sessions.append(
                ConversationSessionVO(
                    session_id=session_id,
                    title=str(row.get("title") or "新对话").strip()[:80] or "新对话",
                    created_at=row["created_at"],
                    updated_at=row["updated_at"],
                    is_pinned=row["is_pinned"],
                )
            )
        return sessions

    async def list_messages(self, user_id: UUID, session_id: str) -> list[ConversationMessageVO]:
        """把用户与会话 ID 组合成隔离的 thread_id 后读取消息。"""
        thread_id = self._thread_id(user_id, session_id)
        rows = await self.mapper.list_messages(user_id, thread_id)
        return [ConversationMessageVO.model_validate(row) for row in rows]

    async def set_pinned(self, user_id: UUID, session_id: str, is_pinned: bool) -> None:
        """设置会话的置顶状态，找不到可操作的会话时返回 404。"""
        thread_id = self._thread_id(user_id, session_id)
        if not await self.mapper.set_pinned(user_id, thread_id, is_pinned):
            raise HTTPException(status_code=404, detail="会话不存在")

    async def soft_delete(self, user_id: UUID, session_id: str) -> None:
        """软删除会话，找不到可操作的会话时返回 404。"""
        thread_id = self._thread_id(user_id, session_id)
        if not await self.mapper.soft_delete(user_id, thread_id):
            raise HTTPException(status_code=404, detail="会话不存在")
        if self.approvals:
            await self.approvals.cancel_thread(self.mapper.db, user_id, thread_id)

    async def rename(self, user_id: UUID, session_id: str, title: str) -> None:
        """修改会话的显示名称。"""
        thread_id = self._thread_id(user_id, session_id)
        if not await self.mapper.rename(user_id, thread_id, title):
            raise HTTPException(status_code=404, detail="会话不存在")

    @staticmethod
    def _thread_id(user_id: UUID, session_id: str) -> str:
        try:
            return build_thread_id(user_id, session_id)
        except (TypeError, ValueError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error


def get_conversation_service(
    mapper: ConversationMessageMapperDep,
    approvals: AgentApprovalServiceDep,
) -> ConversationService:
    return ConversationService(mapper, approvals)


ConversationServiceDep = Annotated[
    ConversationService,
    Depends(get_conversation_service, scope="function"),
]
