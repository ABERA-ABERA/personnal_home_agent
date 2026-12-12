"""子 Agent 会话审批。用户身份仅由 JWT 提供。"""

from uuid import UUID

from fastapi import APIRouter

from Core.security import CurrentUser
from Domain.DTO.ApprovalDTO import ApprovalChoice, ApprovalMessage
from Service.AgentApprovalService import AgentApprovalServiceDep


router = APIRouter(prefix="/chat/approvals", tags=["子任务审批"])


@router.get("")
async def list_approvals(
    current_user: CurrentUser, service: AgentApprovalServiceDep,
    session_id: str | None = None, pending_only: bool = True,
) -> list[ApprovalMessage]:
    """默认列出当前用户全部待审批消息，可按会话查询含已处理记录的历史。"""
    return await service.list_messages(current_user["user_id"], session_id, pending_only)


@router.get("/{approval_id}")
async def get_approval(
    approval_id: UUID, current_user: CurrentUser, service: AgentApprovalServiceDep,
) -> ApprovalMessage:
    return await service.get(current_user["user_id"], approval_id)


@router.post("/{approval_id}/decision")
async def decide_approval(
    approval_id: UUID, choice: ApprovalChoice, current_user: CurrentUser, service: AgentApprovalServiceDep,
) -> ApprovalMessage:
    return await service.decide(current_user["user_id"], approval_id, choice)
