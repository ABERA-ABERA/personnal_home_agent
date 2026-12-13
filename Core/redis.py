"""Redis 异步连接与常用键值操作。"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import ExponentialBackoff
from starlette.requests import HTTPConnection

from Core.config import get_settings


class RedisStore:
    """复用应用的 Redis 客户端，提供字符串、过期时间和哈希操作。"""

    def __init__(self, client: Redis) -> None:
        self.client = client

    async def ping(self) -> bool:
        """检查 Redis 服务是否可连接。"""
        return bool(await self.client.ping())

    async def get(self, key: str) -> str | None:
        """读取字符串，不存在时返回 None。"""
        return await self.client.get(key)

    async def set(self, key: str, value: str, *, ttl: int | None = None) -> None:
        """写入字符串；ttl 是可选的过期秒数。"""
        if ttl is not None and ttl <= 0:
            raise ValueError("ttl 必须大于 0")
        await self.client.set(key, value, ex=ttl)

    async def delete(self, *keys: str) -> int:
        """删除指定键，返回实际删除数量。"""
        return await self.client.delete(*keys) if keys else 0

    async def exists(self, key: str) -> bool:
        """判断键是否存在。"""
        return bool(await self.client.exists(key))

    async def expire(self, key: str, seconds: int) -> bool:
        """设置键的过期秒数。"""
        if seconds <= 0:
            raise ValueError("seconds 必须大于 0")
        return bool(await self.client.expire(key, seconds))

    async def ttl(self, key: str) -> int:
        """读取剩余秒数；-1 表示无过期时间，-2 表示键不存在。"""
        return await self.client.ttl(key)

    async def hset(self, key: str, field: str, value: str) -> int:
        """写入哈希字段，返回新建字段的数量。"""
        return await self.client.hset(key, field, value)

    async def hget(self, key: str, field: str) -> str | None:
        """读取哈希字段，不存在时返回 None。"""
        return await self.client.hget(key, field)

    async def hgetall(self, key: str) -> dict[str, str]:
        """读取哈希的所有字段和值。"""
        return await self.client.hgetall(key)

    async def hdel(self, key: str, *fields: str) -> int:
        """删除指定哈希字段，返回实际删除数量。"""
        return await self.client.hdel(key, *fields) if fields else 0


@asynccontextmanager
async def redis_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """启动时创建共享客户端，停止时关闭连接池。"""
    config = get_settings().redis
    options = dict(
        host=config.host,
        port=config.port,
        db=config.db,
        username=config.username or None,
        password=config.password or None,
        decode_responses=True,
        socket_connect_timeout=config.socket_connect_timeout,
        health_check_interval=config.health_check_interval,
    )
    client = Redis(**options, max_connections=config.max_connections)
    # XREAD BLOCK 会暂时独占连接，单独的连接池避免挤占鉴权、续锁和写事件。
    # 子任务通知 XREAD 最长阻塞 30 秒，给网络和服务端调度留出余量。
    stream_reader = Redis(
        **options,
        max_connections=max(64, config.max_connections),
        socket_timeout=45,
        retry=Retry(ExponentialBackoff(base=0.5, cap=4), retries=3),
    )
    app.state.redis_store = RedisStore(client)
    app.state.redis_stream_reader = stream_reader
    try:
        yield
    finally:
        try:
            await stream_reader.aclose()
        finally:
            await client.aclose()


def get_redis(connection: HTTPConnection) -> RedisStore:
    """获取当前应用共享的 Redis 操作对象。"""
    return connection.app.state.redis_store


RedisDep = Annotated[RedisStore, Depends(get_redis)]
