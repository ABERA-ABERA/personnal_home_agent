"""审批请求只接受一次性的用户决定，工具及参数由子线程提供。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, computed_field


class ApprovalChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "reject"]


class ApprovalMessage(BaseModel):
    type: Literal["tool_approval"] = "tool_approval"
    id: UUID
    session_id: str
    run_id: UUID
    agent_name: str
    tool_name: str
    tool_args: dict
    after_message_id: UUID | None
    status: Literal["pending", "approved", "rejected", "cancelled"]
    created_at: datetime
    resolved_at: datetime | None

    @computed_field
    @property
    def choices(self) -> list[Literal["approve", "reject"]]:
        return ["approve", "reject"] if self.status == "pending" else []
