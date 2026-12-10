"""会话查询业务逻辑。"""

from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException

from Core.checkpointer import build_thread_id
from Domain.VO.ConversationVO import ConversationMessageVO, ConversationSessionVO
from Mapper.ConversationMessageMapper import (
    ConversationMessageMapper,
    ConversationMessageMapperDep,
)


class ConversationService:
    """按已验证的用户 ID 读取其会话列表和消息。"""

    def __init__(self, mapper: ConversationMessageMapper) -> None:
        self.mapper = mapper

    async def list_sessions(self, user_id: UUID) -> list[ConversationSessionVO]:
        """返回当前用户的会话摘要，最近更新的会话排在前面。"""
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
                )
            )
        return sessions

    async def list_messages(self, user_id: UUID, session_id: str) -> list[ConversationMessageVO]:
        """把用户与会话 ID 组合成隔离的 thread_id 后读取消息。"""
        try:
            thread_id = build_thread_id(user_id, session_id)
        except (TypeError, ValueError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

        rows = await self.mapper.list_messages(user_id, thread_id)
        return [ConversationMessageVO.model_validate(row) for row in rows]


def get_conversation_service(
    mapper: ConversationMessageMapperDep,
) -> ConversationService:
    return ConversationService(mapper)


ConversationServiceDep = Annotated[
    ConversationService,
    Depends(get_conversation_service, scope="function"),
]
