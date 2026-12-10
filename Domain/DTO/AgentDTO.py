"""Agent 请求体。"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class ApprovalDecision(BaseModel):
    """对一个待审批工具调用的决定。"""

    interrupt_id: str
    decision: Literal["approve", "reject"]


class AgentChatTask(BaseModel):
    """已落库的普通聊天任务。"""

    task_id: UUID
    user_id: UUID
    session_id: str
    thread_id: str
    message_id: UUID
    question: str
    fingerprint: str
