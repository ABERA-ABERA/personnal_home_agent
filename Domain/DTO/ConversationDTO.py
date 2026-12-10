"""会话变更请求。"""

from pydantic import BaseModel, ConfigDict, Field, StrictBool


class ConversationPinDTO(BaseModel):
    """设置会话的置顶状态。"""

    model_config = ConfigDict(extra="forbid")

    is_pinned: StrictBool


class ConversationTitleDTO(BaseModel):
    """设置会话列表显示的名称。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=80, pattern=r"^[^\x00]+$")
