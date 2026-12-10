"""保护 Agent 会话执行的 Redis 租约。"""

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager, suppress

from anyio import CancelScope
from redis.asyncio.lock import Lock
from redis.exceptions import LockNotOwnedError, RedisError

from Core.property.redis_properties import session_fence_key
from Core.redis import RedisStore


logger = logging.getLogger(__name__)
_LEASE_SECONDS = 60
_RENEW_SECONDS = 20
_REDIS_TIMEOUT = 5


class SessionBusyError(Exception):
    """同一会话已被另一个请求占用。"""


class SessionFenceUnavailableError(Exception):
    """无法获取或维持会话租约。"""


class SessionFence:
    """长连接期间续期，丢失租约时停止当前 Agent 操作。"""

    def __init__(self, lock: Lock) -> None:
        self._lock = lock
        self._lost = False
        self._operation: CancelScope | None = None

    @contextmanager
    def guard(self) -> Iterator[None]:
        """保护一次数据库或 Agent 操作，作用域内不向客户端 yield。"""
        self._check()
        with CancelScope() as operation:
            self._operation = operation
            try:
                yield
            finally:
                self._operation = None
        self._check()

    def _check(self) -> None:
        if self._lost:
            raise SessionFenceUnavailableError("会话执行锁已失效，请重试。")

    async def renew(self) -> None:
        try:
            while True:
                await asyncio.sleep(_RENEW_SECONDS)
                await asyncio.wait_for(self._lock.reacquire(), _REDIS_TIMEOUT)
        except (RedisError, TimeoutError):
            self._lost = True
            logger.warning("无法续期 Agent 会话锁：%s", self._lock.name)
            if self._operation is not None:
                self._operation.cancel()


@asynccontextmanager
async def acquire_session_fence(redis: RedisStore, thread_id: str) -> AsyncIterator[SessionFence]:
    """非阻塞抢锁，退出时只释放当前请求持有的 Redis token。"""
    lock = redis.client.lock(session_fence_key(thread_id), timeout=_LEASE_SECONDS, thread_local=False)
    try:
        acquired = await asyncio.wait_for(lock.acquire(blocking=False), _REDIS_TIMEOUT)
    except (RedisError, TimeoutError) as error:
        raise SessionFenceUnavailableError("暂时无法获取会话执行锁，请重试。") from error
    if not acquired:
        raise SessionBusyError

    fence = SessionFence(lock)
    heartbeat = asyncio.create_task(fence.renew())
    try:
        yield fence
    finally:
        with CancelScope(shield=True):
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
            try:
                await asyncio.wait_for(lock.release(), _REDIS_TIMEOUT)
            except LockNotOwnedError:
                pass
            except (RedisError, TimeoutError):
                logger.warning("释放 Agent 会话锁失败，将等待租约到期：%s", lock.name)
