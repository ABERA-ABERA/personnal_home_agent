from datetime import datetime, timedelta, timezone
from collections.abc import AsyncIterator
import hashlib
import hmac
from typing import Annotated
from uuid import UUID, uuid4
import jwt
from fastapi import Depends, HTTPException, WebSocket, WebSocketException, status
from fastapi.security import OAuth2PasswordBearer
from pwdlib import PasswordHash
from Core.config import settings
from Core.property.redis_properties import user_token_key
from Core.redis import RedisDep, RedisStore
from Mapper.UserMapper import UserMapper, UserMapperDep
from app.request_context import current_user_id
password_hash = PasswordHash.recommended()
# 指定登录接口路径，Swagger UI 右上角“Authorize”按钮会自动对接此接口
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/users/login")
# 1. 密码哈希与校验（注册存库与登录核对用）
def hash_password(plain_password: str) -> str:
    return password_hash.hash(plain_password)

def verify_password(plain_password: str, hashed_password: str) -> bool:
    return password_hash.verify(plain_password, hashed_password)

# 2. 签发 JWT Token
def create_access_token(user_id: UUID, username: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.app.ACCESS_TOKEN_EXPIRE_MINUTES)
    payload = {
        "sub": str(user_id),  # JWT 规范：sub 必须是字符串
        "username": username,
        "exp": expire,
        "jti": str(uuid4()),
    }
    return jwt.encode(payload, settings.app.jwt, algorithm=settings.app.ALGORITHM)
# 3. 依赖项：拦截请求头 Authorization: Bearer <token>，解析并返回当前用户信息
async def _resolve_current_user(token: str, mapper: UserMapper, redis: RedisStore) -> dict:
    auth_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="登录已过期或 Token 无效",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, settings.app.jwt, algorithms=[settings.app.ALGORITHM], options={"require": ["exp", "sub", "jti"]})
        user_id = payload.get("sub")
        if user_id is None:
            raise auth_error
        parsed_id = UUID(user_id)
        token_id = UUID(payload["jti"])
    except (jwt.InvalidTokenError, ValueError, TypeError, AttributeError):
        raise auth_error from None
    stored_digest = await redis.get(user_token_key(parsed_id, token_id))
    token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    if stored_digest is None or not hmac.compare_digest(stored_digest, token_digest):
        raise auth_error
    user = await mapper.get_by_id(parsed_id)
    if user is None:
        raise auth_error
    if user.is_banned:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="账号已被封禁")
    return {"user_id": user.id, "username": user.nickname}


async def get_current_user(token: Annotated[str, Depends(oauth2_scheme)], mapper: UserMapperDep, redis: RedisDep) -> AsyncIterator[dict]:
    user = await _resolve_current_user(token, mapper, redis)
    # 仅在所有认证检查通过后设置，退出依赖时恢复之前的上下文。
    context_token = current_user_id.set(user["user_id"])
    try:
        yield user
    finally:
        current_user_id.reset(context_token)


async def get_websocket_current_user(websocket: WebSocket, redis: RedisDep) -> dict:
    """从 WebSocket 握手的 Authorization 头验证用户，不信任客户端传入的 user_id。"""
    authorization = websocket.headers.get("authorization", "")
    scheme, separator, token = authorization.partition(" ")
    if not separator or scheme.lower() != "bearer" or not token.strip():
        raise WebSocketException(code=4401, reason="需要有效的 Bearer Token")

    session_factory = websocket.app.state.db_sessionmaker
    try:
        async with session_factory() as db:
            async with db.begin():
                return await _resolve_current_user(token.strip(), UserMapper(db), redis)
    except HTTPException as error:
        code = 4403 if error.status_code == status.HTTP_403_FORBIDDEN else 4401
        raise WebSocketException(code=code, reason=str(error.detail)) from None


CurrentUser = Annotated[dict, Depends(get_current_user, scope="function")]
WebSocketCurrentUser = Annotated[dict, Depends(get_websocket_current_user)]
