"""会话列表、历史、置顶、改名和软删除接口。"""

from uuid import UUID

from fastapi import APIRouter, status

from Core.security import CurrentUser
from Domain.DTO.ConversationDTO import ConversationPinDTO, ConversationTitleDTO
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


@router.patch("/{session_id}/pin", status_code=status.HTTP_204_NO_CONTENT)
async def set_conversation_pinned(
    session_id: str,
    pin: ConversationPinDTO,
    current_user: CurrentUser,
    conversation_service: ConversationServiceDep,
) -> None:
    """为当前用户置顶或取消置顶指定会话。"""
    await conversation_service.set_pinned(current_user["user_id"], session_id, pin.is_pinned)


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    session_id: str,
    current_user: CurrentUser,
    conversation_service: ConversationServiceDep,
) -> None:
    """为当前用户软删除指定会话。"""
    await conversation_service.soft_delete(current_user["user_id"], session_id)


@router.patch("/{session_id}/title", status_code=status.HTTP_204_NO_CONTENT)
async def rename_conversation(
    session_id: str,
    body: ConversationTitleDTO,
    current_user: CurrentUser,
    conversation_service: ConversationServiceDep,
) -> None:
    """修改当前用户会话的显示名称。"""
    await conversation_service.rename(current_user["user_id"], session_id, body.title)
