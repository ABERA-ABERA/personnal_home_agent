"""普通 SSE 聊天的任务提交、消费和 Redis Stream 回读。"""

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from uuid import UUID, uuid4

from anyio import CancelScope
from openai import APIConnectionError
from redis.asyncio import Redis
from redis.exceptions import RedisError

from Core.checkpointer import build_thread_id
from Core.property.redis_properties import active_chat_key
from Core.redis import RedisStore
from Core.session_fence import SessionBusyError, SessionFence, SessionFenceUnavailableError, acquire_session_fence
from Domain.DTO.AgentDTO import AgentChatTask
from Mapper.ConversationMessageMapper import ConversationDeletedError
from Service.AgentService import AgentEvent, AgentRequestError, AgentService


logger = logging.getLogger(__name__)
_PREFIX = "personal_agent:agent_chat"
_TASK_TTL = 3600
_FINISHED_STREAM_TTL = 300
_ACTIVE_TTL = 900
_DEDUPE_SECONDS = 60
_HEARTBEAT_MS = 15_000
_IDLE_SECONDS = 600
_TERMINAL = {"done", "interrupt", "error"}
_STREAM_ID = re.compile(r"[0-9]{1,20}-[0-9]{1,20}")
# Lua 将状态检查与写流合为一次 Redis 操作，阻止任务结束后的迟到事件。
_APPEND_EVENT = """
if redis.call('GET', KEYS[1]) ~= 'running' then return 0 end
redis.call('XADD', KEYS[2], '*', 'event', ARGV[1])
redis.call('EXPIRE', KEYS[2], ARGV[2])
return 1
"""
# 终止事件、状态和过期时间一起更新，重复结束时不再追加终止帧。
_FINISH_TASK = """
if redis.call('GET', KEYS[1]) == 'finished' then return 0 end
redis.call('XADD', KEYS[2], '*', 'event', ARGV[1])
redis.call('EXPIRE', KEYS[2], ARGV[5])
redis.call('SET', KEYS[1], 'finished', 'EX', ARGV[2])
if redis.call('GET', KEYS[3]) == ARGV[3] then redis.call('DEL', KEYS[3]) end
if redis.call('GET', KEYS[4]) == ARGV[3] then redis.call('EXPIRE', KEYS[4], ARGV[4]) end
return 1
"""


class AgentChatQueue:
    def __init__(
        self, agent: AgentService, redis: RedisStore, publish: Callable[[AgentChatTask], Awaitable[None]],
        *, stream_reader: Redis | None = None,
    ) -> None:
        self._agent = agent
        self._redis = redis
        self._publish = publish
        self._stream_reader = stream_reader if stream_reader is not None else redis.client

    async def submit(self, user_id: UUID, session_id: str, question: str) -> UUID:
        """规范化输入，复用重复任务，或在会话锁内创建并投递新任务。"""
        question = question.strip()
        if not question or "\x00" in question:
            raise AgentRequestError("invalid_question", "问题不能为空或包含空字符。")
        try:
            thread_id = build_thread_id(user_id, session_id)
        except (TypeError, ValueError) as error:
            raise AgentRequestError("invalid_session", str(error)) from error
        identity = json.dumps([str(user_id), session_id, question], ensure_ascii=False)
        # 同一用户、会话和问题共用去重键，不把问题原文放进 Redis key。
        fingerprint = hashlib.sha256(identity.encode()).hexdigest()
        dedupe_key = self._dedupe_key(fingerprint)
        try:
            prior = await self._existing_task(dedupe_key, user_id, thread_id)
            if prior is not None:
                return prior
            try:
                # 提交一旦开始，即使客户端断开也完成落库与发布。
                with CancelScope(shield=True):
                    # 串行化同会话的查重、状态检查和消息落库，避免并发请求重复创建任务。
                    async with acquire_session_fence(self._redis, thread_id) as fence:
                        with fence.guard():
                            # 等待锁期间可能已由其他请求创建任务，再检查一次。
                            prior = await self._existing_task(dedupe_key, user_id, thread_id)
                            if prior is not None:
                                return prior
                            return await self._submit_locked(user_id, session_id, thread_id, question, fingerprint)
            except SessionBusyError as error:
                prior = await self._existing_task(dedupe_key, user_id, thread_id)
                if prior is not None:
                    return prior
                raise AgentRequestError("busy", "This conversation is already running.") from error
        except ConversationDeletedError as error:
            raise AgentRequestError("deleted", "会话不存在") from error
        except (RedisError, SessionFenceUnavailableError) as error:
            raise AgentRequestError("queue_unavailable", "聊天任务服务暂时不可用。") from error

    async def _existing_task(self, key: str, user_id: UUID, thread_id: str) -> UUID | None:
        task_id = await self._redis.get(key)
        if task_id:
            await self._agent.ensure_conversation_available(user_id, thread_id)
            return UUID(task_id)
        return None

    async def resume(self, user_id: UUID, session_id: str, last_run: str) -> tuple[UUID, str]:
        """验证 SSE 游标和任务归属，恢复时不提交聊天任务。"""
        try:
            thread_id = build_thread_id(user_id, session_id)
            run, cursor = last_run.split(":", 1)
            task_id = UUID(run)
            if not _STREAM_ID.fullmatch(cursor) or any(int(part) >= 2**64 for part in cursor.split("-")):
                raise ValueError
        except (TypeError, ValueError) as error:
            raise AgentRequestError("invalid_cursor", "会话 ID 或 SSE 恢复游标无效。") from error
        try:
            # task ID 包含在游标里；必须与登录用户对应的会话匹配。
            owner = await self._redis.get(self._owner_key(task_id))
            state = await self._redis.get(self._state_key(task_id))
            if owner != thread_id or state is None:
                raise AgentRequestError("run_missing", "聊天任务不存在。")
            await self._agent.ensure_conversation_available(user_id, thread_id)
            if state == "finished" and not await self._redis.exists(self._stream_key(task_id)):
                raise AgentRequestError("run_expired", "聊天事件已过期。")
        except ConversationDeletedError as error:
            raise AgentRequestError("deleted", "会话不存在") from error
        except RedisError as error:
            raise AgentRequestError("queue_unavailable", "聊天任务服务暂时不可用。") from error
        return task_id, cursor

    async def _submit_locked(
        self, user_id: UUID, session_id: str, thread_id: str, question: str, fingerprint: str,
    ) -> UUID:
        client = self._redis.client
        active_key = self._active_key(thread_id)
        if await self._redis.get(active_key):
            # 任务已入队但消费者还没取得锁时，也拒绝同会话的其他问题。
            raise AgentRequestError("busy", "This conversation already has a queued request.")
        task_id = uuid4()
        async with client.pipeline() as pipe:
            pipe.set(active_key, str(task_id), ex=_ACTIVE_TTL)
            pipe.set(self._dedupe_key(fingerprint), str(task_id), ex=_TASK_TTL)
            pipe.set(self._state_key(task_id), "queued", ex=_TASK_TTL)
            pipe.set(self._owner_key(task_id), thread_id, ex=_TASK_TTL)
            await pipe.execute()

        try:
            # 用户消息先提交，消息 ID 随任务一并传给消费者。
            message_id = await self._agent.prepare_queued_question(user_id, thread_id, question)
            task = AgentChatTask(
                task_id=task_id, user_id=user_id, session_id=session_id, thread_id=thread_id,
                message_id=message_id, question=question, fingerprint=fingerprint,
            )
            try:
                await self._publish(task)
            except Exception as error:
                logger.warning("聊天任务发布失败 task=%s error=%s", task_id, type(error).__name__)
                raise AgentRequestError("queue_unavailable", "聊天任务入队失败，请稍后重试。") from error
        except BaseException as error:
            detail = str(error) if isinstance(error, AgentRequestError) else "聊天任务提交失败。"
            # 发布确认存在不确定性。发布失败的任务先标记终止，迟到的消息也不会重复执行。
            retry = isinstance(error, ConversationDeletedError) or (
                isinstance(error, AgentRequestError) and error.kind != "queue_unavailable"
            )
            with CancelScope(shield=True):
                try:
                    await self._finish(task_id, thread_id, fingerprint, self._error(detail), allow_retry=retry)
                except RedisError:
                    logger.warning("无法记录聊天任务的提交错误 task=%s", task_id)
            raise
        return task_id

    async def consume(self, task: AgentChatTask) -> None:
        """在 RabbitMQ 监听器中运行 Agent，写完终止事件后才确认消息。"""
        # 用户与会话必须能重新组合出任务中的隔离 thread ID。
        if build_thread_id(task.user_id, task.session_id) != task.thread_id:
            return
        while await self._redis.get(self._state_key(task.task_id)) in {"queued", "running"}:
            try:
                # 消费端重新获取会话锁，避免并发运行同一 checkpoint 或同时写入最终回复。
                async with acquire_session_fence(self._redis, task.thread_id) as fence:
                    await self._consume_locked(task, fence)
                return
            except SessionBusyError:
                await asyncio.sleep(0.25)

    async def _consume_locked(self, task: AgentChatTask, fence: SessionFence) -> None:
        state = await self._redis.get(self._state_key(task.task_id))
        if state not in {"queued", "running"}:
            return
        if state == "running" or await self._redis.get(self._active_key(task.thread_id)) != str(task.task_id):
            # 前一个 worker 可能已调用过工具，重投递时不自动重复执行。
            terminal = self._error("聊天任务已中断，请重新发送。")
        else:
            await self._redis.set(self._state_key(task.task_id), "running", ttl=_TASK_TTL)
            terminal = await self._run_agent(task, fence)
        await self._finish(task.task_id, task.thread_id, task.fingerprint, terminal)

    async def _run_agent(self, task: AgentChatTask, fence: SessionFence) -> AgentEvent:
        """普通事件实时写入 Stream；终止事件交给调用方统一写入。"""
        try:
            async with asyncio.timeout(_IDLE_SECONDS):
                async with aclosing(self._agent.run_queued_question(task, fence)) as events:
                    async for event in events:
                        if event["type"] in _TERMINAL:
                            return event
                        await self._append(task.task_id, event)
        except RedisError:
            raise
        except ConversationDeletedError:
            return self._error("会话不存在")
        except AgentRequestError as error:
            return self._error(str(error))
        except APIConnectionError:
            logger.exception("Agent 无法连接模型服务 task=%s", task.task_id)
            return self._error("无法连接模型服务，请检查后端的网络或代理设置。")
        except Exception:
            logger.exception("Agent 聊天任务执行失败 task=%s", task.task_id)
        return self._error("Agent 任务未能完成，请重试。")

    async def read_events(self, task_id: UUID, cursor: str = "0-0") -> AsyncIterator[AgentEvent | None]:
        """从游标之后读事件；没有游标时从流起点读。"""
        stream_key = self._stream_key(task_id)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _IDLE_SECONDS
        try:
            # 已结束的任务只回放剩余事件，不等待已收到的终止帧。
            finished = cursor != "0-0" and await self._redis.get(self._state_key(task_id)) == "finished"
            while loop.time() < deadline:
                remaining = max(1, int((deadline - loop.time()) * 1000))
                block = min(_HEARTBEAT_MS, remaining)
                try:
                    batches = await asyncio.wait_for(
                        self._stream_reader.xread({stream_key: cursor}, count=100, block=None if finished else block),
                        timeout=block / 1000 + 0.25,
                    )
                except TimeoutError:
                    # 空读未按 BLOCK 时间返回时，仍用心跳保活；总空闲期限保持生效。
                    logger.debug("Redis Stream 单次读取超时，从原游标重试 task=%s", task_id)
                    batches = []
                if not batches:
                    if finished:
                        return
                    yield None
                    continue
                deadline = loop.time() + _IDLE_SECONDS
                for _, entries in batches:
                    for cursor, fields in entries:
                        event = json.loads(fields["event"])
                        # SSE ID 同时携带任务 ID 和 Redis 时间序号，供断线续读。
                        event["id"] = f"{task_id}:{cursor}"
                        yield event
                        if event["type"] in _TERMINAL:
                            return
        except RedisError as error:
            logger.warning("Redis Stream 读取失败 task=%s error=%s", task_id, type(error).__name__)
            yield self._error("事件流暂时不可用。")
            return
        yield self._error("等待 Agent 输出超时。")

    async def _append(self, task_id: UUID, event: AgentEvent) -> None:
        # 迟到的事件不能续期已结束的流。
        await self._redis.client.eval(
            _APPEND_EVENT, 2, self._state_key(task_id), self._stream_key(task_id),
            json.dumps(event, ensure_ascii=False), _TASK_TTL,
        )

    async def _finish(
        self, task_id: UUID, thread_id: str, fingerprint: str, event: AgentEvent, *, allow_retry: bool = False,
    ) -> None:
        # 追加终止事件时开始计算流的保留时间，任务状态和去重键仍独立过期。
        await self._redis.client.eval(
            _FINISH_TASK, 4, self._state_key(task_id), self._stream_key(task_id),
            self._active_key(thread_id), self._dedupe_key(fingerprint),
            json.dumps(event, ensure_ascii=False), _TASK_TTL, str(task_id),
            0 if allow_retry else _DEDUPE_SECONDS, _FINISHED_STREAM_TTL,
        )

    @staticmethod
    def _error(message: str) -> AgentEvent:
        return {"type": "error", "data": {"message": message}}

    @staticmethod
    def _dedupe_key(fingerprint: str) -> str:
        return f"{_PREFIX}:dedupe:{fingerprint}"

    @staticmethod
    def _active_key(thread_id: str) -> str:
        return active_chat_key(thread_id)

    @staticmethod
    def _state_key(task_id: UUID) -> str:
        return f"{_PREFIX}:state:{task_id}"

    @staticmethod
    def _owner_key(task_id: UUID) -> str:
        return f"{_PREFIX}:owner:{task_id}"

    @staticmethod
    def _stream_key(task_id: UUID) -> str:
        return f"{_PREFIX}:stream:{task_id}"
