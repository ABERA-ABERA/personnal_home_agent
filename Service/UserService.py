"""用户接口所需的业务操作。"""

import asyncio
import hashlib
import math
from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException
from psycopg.errors import UniqueViolation
from sqlalchemy.exc import IntegrityError
import jwt

from Core.security import create_access_token, hash_password, verify_password
from Core.config import settings
from Core.property.redis_properties import user_token_key
from Core.redis import RedisDep, RedisStore
from Domain import UserCreateDTO, UserVO
from Domain.Entity.User import User
from Mapper.UserMapper import UserMapper, UserMapperDep


class UserService:
    def __init__(self, mapper: UserMapper, redis: RedisStore) -> None:
        self.mapper = mapper
        self.redis = redis

    async def get_user_detail(self, user_id: UUID) -> UserVO:
        """按 UUID 查询用户，用户不存在时返回 404。"""
        user = await self.mapper.get_by_id(user_id)
        if user is None:
            raise HTTPException(status_code=404, detail="用户不存在")
        return UserVO.model_validate(user)

    async def register_user(self, dto: UserCreateDTO) -> UserVO:
        """哈希密码并创建用户；手机号或邮箱重复时返回 409。"""
        password_hash = await asyncio.to_thread(hash_password, dto.password.get_secret_value())
        try:
            user = await self.mapper.create(
                dto.nickname,
                password_hash,
                phone=dto.phone,
                email=dto.email,
                avatar_url=dto.avatar_url,
            )
        except IntegrityError as error:
            if isinstance(error.orig, UniqueViolation):
                raise HTTPException(status_code=409, detail="手机号或邮箱已被使用") from error
            raise
        return UserVO.model_validate(user)

    async def get_by_username(self, username: str) -> User | None:
        """登录账号使用手机号或邮箱。"""
        return await self.mapper.get_by_login(username)

    async def login(self, username: str, password: str) -> dict[str, str]:
        """校验手机号或邮箱和密码，检查封禁状态并记录登录时间。"""
        user = await self.get_by_username(username)
        if user is None or not await asyncio.to_thread(verify_password, password, user.password_hash):
            raise HTTPException(status_code=400, detail="账号或密码错误")
        if user.is_banned:
            raise HTTPException(status_code=403, detail="账号已被封禁")

        user.last_login_at = datetime.now(timezone.utc)
        await self.mapper.db.flush()
        token = create_access_token(user_id=user.id, username=user.nickname)
        payload = jwt.decode(token, settings.app.jwt, algorithms=[settings.app.ALGORITHM], options={"require": ["exp", "sub", "jti"]})
        ttl = max(1, math.ceil(payload["exp"] - datetime.now(timezone.utc).timestamp()))
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        await self.redis.set(user_token_key(user.id, UUID(payload["jti"])), digest, ttl=ttl)
        return {"access_token": token, "token_type": "bearer"}


def get_user_service(mapper: UserMapperDep, redis: RedisDep) -> UserService:
    return UserService(mapper, redis)


UserServiceDep = Annotated[UserService, Depends(get_user_service, scope="function")]
