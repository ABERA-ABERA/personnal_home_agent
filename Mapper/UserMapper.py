"""用户表的数据访问及 FastAPI 依赖注入。"""

from typing import Annotated
from uuid import UUID

from fastapi import Depends
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from Core.postgresql import DBSession
from Domain.Entity.User import User


class UserMapper:
    """使用当前请求的数据库连接读写用户数据。"""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get_by_id(self, user_id: UUID) -> User | None:
        """根据 UUID 查询用户，不存在时返回 None。"""
        result = await self.db.execute(select(User).where(User.id == user_id))
        return result.scalar_one_or_none()

    async def get_by_login(self, login: str) -> User | None:
        """通过唯一的手机号或邮箱查找登录用户。"""
        result = await self.db.execute(select(User).where(or_(User.phone == login, User.email == login)).limit(2))
        users = result.scalars().all()
        return users[0] if len(users) == 1 else None

    async def create(
        self,
        nickname: str,
        password_hash: str,
        *,
        phone: str | None = None,
        email: str | None = None,
        avatar_url: str | None = None,
    ) -> User:
        """创建用户；password_hash 应由业务层提前计算。"""
        user = User(nickname=nickname, password_hash=password_hash, phone=phone, email=email, avatar_url=avatar_url)
        self.db.add(user)
        await self.db.flush()
        return user


def get_user_mapper(db: DBSession) -> UserMapper:
    """将 FastAPI 注入的请求级连接传给 Mapper。"""
    return UserMapper(db)


# 在路由或 Service 的依赖工厂中声明 mapper: UserMapperDep 即可注入。
UserMapperDep = Annotated[UserMapper, Depends(get_user_mapper, scope="function")]
