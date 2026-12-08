from contextvars import ContextVar
from dataclasses import dataclass

request_id: ContextVar[str | None] = ContextVar("request_id", default=None)


@dataclass(frozen=True)
class AgentContext:
    thread_id: str
    trace_id: str
    user_id: str | None = None
