"""集中定义 Redis 键名。"""

from uuid import UUID

USER_TOKEN_PREFIX = "personal_agent:user:token"
SESSION_FENCE_PREFIX = "personal_agent:session_fence"


def user_token_key(user_id: UUID, token_id: UUID) -> str:
    """每个登录令牌单独保存，用户和会话互不覆盖。"""
    return f"{USER_TOKEN_PREFIX}:{user_id}:{token_id}"


def session_fence_key(thread_id: str) -> str:
    """同一隔离会话的所有 Agent 入口共用同一把锁。"""
    return f"{SESSION_FENCE_PREFIX}:{thread_id}"


def active_chat_key(thread_id: str) -> str:
    """已提交、尚未完成的普通 SSE 请求。"""
    return f"personal_agent:agent_chat:active:{thread_id}"
