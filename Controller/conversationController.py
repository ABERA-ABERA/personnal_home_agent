"""会话历史查询接口。"""

from uuid import UUID

from fastapi import APIRouter

from Core.security import CurrentUser
from Domain.VO.ConversationVO import ConversationMessageVO, ConversationSessionVO
from Service.ConversationService import ConversationServiceDep


router = APIRouter(prefix="/conversations", tags=["会话"])


@router.get("", response_model=list[ConversationSessionVO])
async def list_conversations(
    current_user: CurrentUser,
    conversation_service: ConversationServiceDep,
) -> list[ConversationSessionVO]:
    """通过 JWT 当前用户身份列出会话 ID 和标题。"""
    user_id: UUID = current_user["user_id"]
    return await conversation_service.list_sessions(user_id)


@router.get("/{session_id}/messages", response_model=list[ConversationMessageVO])
async def list_conversation_messages(
    session_id: str,
    current_user: CurrentUser,
    conversation_service: ConversationServiceDep,
) -> list[ConversationMessageVO]:
    """通过 JWT 当前用户身份读取指定会话的消息。"""
    user_id: UUID = current_user["user_id"]
    return await conversation_service.list_messages(user_id, session_id)
