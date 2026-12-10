"""集中定义 Redis 键名。"""

from uuid import UUID

USER_TOKEN_PREFIX = "personal_agent:user:token"


def user_token_key(user_id: UUID, token_id: UUID) -> str:
    """每个登录令牌单独保存，用户和会话互不覆盖。"""
    return f"{USER_TOKEN_PREFIX}:{user_id}:{token_id}"
