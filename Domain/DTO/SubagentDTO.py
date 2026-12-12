"""子任务在 Redis 和 Agent 工具之间传递的状态。"""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


AgentType = Literal["normal_agent", "normal_subAgents", "browser_agent", "search_agent"]
RunStatus = Literal["queued", "running", "paused", "waiting_approval", "cancelling", "cancelled", "completed", "failed"]
TERMINAL = {"completed", "cancelled", "failed"}


class AgentMetadata(BaseModel):
    agent_id: str
    agent_name: str
    type: AgentType
    description: str
    system_prompt: str
    model_name: str
    allowed_tools: list[str]
    skills: list[str] = Field(default_factory=list)
    max_concurrency: int = 1


class WorkspaceState(BaseModel):
    workspace_id: str
    workspace_path: str
    current_action: str = "等待执行"
    todo_list: list[str] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)
    last_activity_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    progress_summary: str = ""
    checkpoint_id: str | None = None


class SubagentResult(BaseModel):
    summary: str = Field(min_length=1, max_length=4000)
    artifacts: list[str] = Field(default_factory=list)


class AgentRunState(BaseModel):
    run_id: str
    task_id: str
    user_id: UUID
    session_id: str
    thread_id: str
    agent: AgentMetadata
    task_description: str
    workspace: WorkspaceState
    status: RunStatus = "queued"
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    heartbeated: datetime | None = None
    finished_at: datetime | None = None
    retry_count: int = 0
    step_count: int = 0
    error_message: str | None = None
    result: SubagentResult | None = None

    @property
    def child_thread_id(self) -> str:
        return f"subagent:{self.run_id}"

    @property
    def config(self) -> dict:
        return {"configurable": {"thread_id": self.child_thread_id}}

    def report(self) -> dict:
        """只向主 Agent 提供当前会话内的运行数据和虚拟路径。"""
        return {
            "run_id": self.run_id,
            "task_id": self.task_id,
            "agent_id": self.agent.agent_id,
            "name": self.agent.agent_name,
            "type": self.agent.type,
            "status": self.status,
            "workspace": self.workspace.model_dump(mode="json", exclude={"checkpoint_id"}),
            "step_count": self.step_count,
            "retry_count": self.retry_count,
            "started_at": self.started_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "error_message": self.error_message,
            "result": self.result.model_dump() if self.result else None,
        }
