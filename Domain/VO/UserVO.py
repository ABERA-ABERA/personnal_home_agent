"""用户接口返回的数据结构。"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class UserVO(BaseModel):
    """对外展示的用户信息，不包含密码和密码哈希。"""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    nickname: str
    phone: str | None = None
    email: str | None = None
    avatar_url: str | None = None
    is_banned: bool
    created_at: datetime
    last_login_at: datetime | None = None
