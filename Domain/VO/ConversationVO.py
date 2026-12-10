"""会话列表和会话消息的 API 输出对象。"""

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ConversationSessionVO(BaseModel):
    """前端侧边栏展示的会话摘要。"""

    session_id: str
    title: str
    created_at: datetime
    updated_at: datetime


class ConversationMessageVO(BaseModel):
    """前端恢复会话消息及其展示元数据。"""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    role: Literal[0, 1]
    thread_id: str
    session_seq: int
    content: str
    price: Decimal | None = None
    usage: dict[str, Any] | None = None
    cache_hit: bool | None = None
    is_pinned: bool
    is_deleted: bool
    created_at: datetime
