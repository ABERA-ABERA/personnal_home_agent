"""Redis 子任务调度、完成通知和按用户隔离的页面事件。"""

import hashlib
import json
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from time import time
from uuid import UUID

from deepagents.backends.protocol import FileData
from redis.asyncio import Redis
from redis.exceptions import WatchError

from Core.redis import RedisStore
from Domain.DTO.SubagentDTO import TERMINAL, AgentRunState


_PREFIX = "personal_agent:subagent"
JOBS = f"{_PREFIX}:jobs"
EVENTS = f"{_PREFIX}:events"
_RETENTION = 7 * 86400
# 领取只推迟可见时间。进程退出后其他监听器可以重新领取，执行仍受 session_fence 保护。
_CLAIM = """
local id = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, 1)[1]
if id then redis.call('ZADD', KEYS[1], ARGV[2], id) end
return id
"""
# 只判断当前 run_id。其他会话并发入队或领取事件时不应导致本次确认失败。
_ACK = """
if not redis.call('ZSCORE', KEYS[1], ARGV[1]) then return 0 end
if ARGV[3] ~= '' then
    redis.call('XADD', KEYS[3], 'MAXLEN', '~', 1000, '*', 'session_id', ARGV[2], 'message_id', ARGV[3])
    redis.call('EXPIRE', KEYS[3], ARGV[4])
end
redis.call('EXPIRE', KEYS[2], ARGV[4])
return redis.call('ZREM', KEYS[1], ARGV[1])
"""


def _active(thread_id: str) -> str:
    return f"{_PREFIX}:active:{hashlib.sha256(thread_id.encode()).hexdigest()}"


def _record(run_id: str) -> str:
    return f"{_PREFIX}:run:{run_id}"


def _stream(user_id: UUID) -> str:
    return f"{_PREFIX}:replies:{user_id}"


class SubagentQueue:
    def __init__(self, redis: RedisStore, reader: Redis | None = None):
        self.client = redis.client
        self.reader = reader if reader is not None else redis.client

    async def get(self, run_id: str) -> AgentRunState | None:
        raw = await self.client.get(_record(run_id))
        return AgentRunState.model_validate_json(raw) if raw else None

    async def active(self, thread_id: str) -> list[AgentRunState]:
        ids = await self.client.hvals(_active(thread_id))
        if not ids:
            return []
        rows = await self.client.mget([_record(run_id) for run_id in ids])
        runs = [AgentRunState.model_validate_json(row) for row in rows if row]
        return [run for run in runs if run.thread_id == thread_id and run.status not in TERMINAL]

    async def inputs(self, run_id: str) -> dict[str, FileData]:
        raw = await self.client.get(f"{_record(run_id)}:inputs")
        return json.loads(raw) if raw else {}

    async def submit(self, run: AgentRunState, inputs: dict[str, FileData]) -> AgentRunState:
        key = _record(run.run_id)
        index = _active(run.thread_id)
        while True:
            async with self.client.pipeline() as pipe:
                try:
                    await pipe.watch(key, index)
                    existing = await pipe.get(key)
                    if existing:
                        return AgentRunState.model_validate_json(existing)
                    if await pipe.hexists(index, run.agent.agent_id):
                        raise ValueError("该子 Agent 已有活动任务，请使用其他 agentsID。")
                    pipe.multi()
                    pipe.set(key, run.model_dump_json())
                    if inputs:
                        pipe.set(f"{key}:inputs", json.dumps(inputs, ensure_ascii=False))
                    pipe.hset(index, run.agent.agent_id, run.run_id)
                    pipe.zadd(JOBS, {run.run_id: time()})
                    await pipe.execute()
                    return run
                except WatchError:
                    continue

    async def save(self, previous: AgentRunState, run: AgentRunState) -> bool:
        """状态、活跃索引、工作队列和完成通知一起提交。并发控制命令优先于旧快照。"""
        key = _record(run.run_id)
        run.updated_at = datetime.now(UTC)
        async with self.client.pipeline() as pipe:
            try:
                await pipe.watch(key)
                if await pipe.get(key) != previous.model_dump_json():
                    return False
                pipe.multi()
                pipe.set(key, run.model_dump_json())
                if run.status in TERMINAL:
                    pipe.delete(f"{key}:inputs")
                    pipe.hdel(_active(run.thread_id), run.agent.agent_id)
                    pipe.zrem(JOBS, run.run_id)
                    pipe.zadd(EVENTS, {run.run_id: time()})
                elif run.status in {"paused", "waiting_approval"}:
                    pipe.zrem(JOBS, run.run_id)
                    if run.status == "waiting_approval":
                        self._approval_event(pipe, run)
                else:
                    delay = 60 if run.status == "running" else 0
                    pipe.zadd(JOBS, {run.run_id: time() + delay})
                await pipe.execute()
                return True
            except WatchError:
                return False

    async def claim(self, queue: str) -> str | None:
        now = time()
        return await self.client.eval(_CLAIM, 1, queue, now, now + 60)

    @staticmethod
    def _approval_event(pipe, run: AgentRunState) -> None:
        key = _stream(run.user_id)
        pipe.xadd(key, {
            "event": "approval_changed", "session_id": run.session_id, "run_id": run.run_id,
        }, maxlen=1000, approximate=True)
        pipe.expire(key, _RETENTION)

    async def approval_changed(self, run: AgentRunState) -> None:
        async with self.client.pipeline() as pipe:
            self._approval_event(pipe, run)
            await pipe.execute()

    async def retry(self, queue: str, run_id: str, delay: float = 1) -> None:
        await self.client.zadd(queue, {run_id: time() + delay}, xx=True)

    async def acknowledge(self, run: AgentRunState, message_id: UUID | None) -> None:
        """回复落库后才通知页面；重复领取同一完成通知只发布一次。"""
        await self.client.eval(
            _ACK, 3, EVENTS, _record(run.run_id), _stream(run.user_id),
            run.run_id, run.session_id, str(message_id) if message_id else "", _RETENTION,
        )

    async def replies(self, user_id: UUID, cursor: str | None) -> AsyncIterator[dict | None]:
        """独立的 SSE 仅发送已提交消息的定位信息，正文通过鉴权历史接口读取。"""
        key = _stream(user_id)
        if cursor is None:
            # 首次订阅时历史由会话接口提供。固定当前游标，避免重连或心跳期间漏消息。
            latest = await self.reader.xrevrange(key, count=1)
            cursor = latest[0][0] if latest else "0-0"
            yield {"type": "ready", "id": cursor, "data": {}}
        while True:
            batches = await self.reader.xread({key: cursor}, count=50, block=15000)
            if not batches:
                yield None
            for _, entries in batches:
                for cursor, fields in entries:
                    yield {"type": fields.pop("event", "subagent_reply"), "id": cursor, "data": fields}

    @staticmethod
    def valid_cursor(cursor: str) -> bool:
        return bool(re.fullmatch(r"[0-9]{1,20}-[0-9]{1,20}", cursor)) and all(
            int(part) < 2**64 for part in cursor.split("-")
        )
