from contextvars import ContextVar
from dataclasses import dataclass, field
from uuid import UUID

request_id: ContextVar[str | None] = ContextVar("request_id", default=None)
current_user_id: ContextVar[UUID | None] = ContextVar("current_user_id", default=None)


@dataclass(frozen=True)
class AgentContext:
    thread_id: str
    trace_id: str
    user_id: str | None = None
    session_id: str | None = None
    agent_manager: object | None = field(default=None, compare=False, repr=False)
