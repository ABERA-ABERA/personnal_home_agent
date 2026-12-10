"""Personal_Agent 的 PostgreSQL 连接和 FastAPI 依赖。"""

import asyncio
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Request
from psycopg import AsyncConnection
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

@asynccontextmanager
async def postgresql_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """应用启动时建立连接池，退出时归还的连接由连接池统一关闭。"""
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        raise RuntimeError("请设置 DATABASE_URL，指向 Personal_Agent 数据库。")
    if sys.platform == "win32" and isinstance(asyncio.get_running_loop(), asyncio.ProactorEventLoop):
        raise RuntimeError("Windows 下请用 --loop asyncio:SelectorEventLoop 启动 Uvicorn。")

    async def connect() -> AsyncConnection:
        return await AsyncConnection.connect(dsn, connect_timeout=5)

    engine = create_async_engine(
        "postgresql+psycopg://",
        async_creator=connect,
        pool_size=20,
        max_overflow=10,
        pool_timeout=30,
        pool_recycle=1800,
        pool_pre_ping=True,
    )
    try:
        app.state.db_sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
        yield
    finally:
        await engine.dispose()


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    """一个请求使用一个事务，正常结束提交，异常时回滚并归还连接。"""
    session_factory: async_sessionmaker[AsyncSession] = request.app.state.db_sessionmaker
    async with session_factory() as session:
        async with session.begin():
            yield session


# 用在 FastAPI 的路由或 Mapper 工厂参数中，例如 def get_user_mapper(db: DBSession)。
# 在响应发送前结束事务，让提交失败可以传递给调用方。
DBSession = Annotated[AsyncSession, Depends(get_db, scope="function")]
