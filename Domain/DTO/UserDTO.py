"""用户接口的请求数据结构。"""

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class UserCreateDTO(BaseModel):
    """创建用户的请求；密码由业务层哈希后再交给 Mapper。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    nickname: str = Field(min_length=1, description="用户昵称")
    password: SecretStr = Field(min_length=1, description="用户密码")
    phone: str | None = Field(default=None, min_length=1, max_length=32, description="手机号")
    email: str | None = Field(default=None, min_length=1, description="邮箱")
    avatar_url: str | None = Field(default=None, min_length=1, description="头像地址")
