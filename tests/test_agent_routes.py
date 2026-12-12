"""Agent 路由分层、流关闭和会话锁的回归测试。"""

import asyncio
import json
import logging
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessage
from langgraph.types import Command
from redis.exceptions import LockNotOwnedError
from redis.asyncio import Redis
from redis.exceptions import RedisError

from Controller.agentController import router
from Core.config import get_settings
from Core.property.redis_properties import session_fence_key
from Core.RabbitMQ import AgentTaskBroker
from Core.redis import RedisStore
from Core.security import get_current_user, get_websocket_current_user
from Domain.DTO.AgentDTO import AgentChatTask
from Service.AgentService import AgentService
from Service.AgentChatQueue import AgentChatQueue


LOGGER = logging.getLogger(__name__)
LOG_PATH = Path(__file__).resolve().parent / "test_file" / "test_agent_routes.log"


def setUpModule():
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(LOG_PATH, mode="w", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOGGER.addHandler(handler)
    LOGGER.setLevel(logging.INFO)
    LOGGER.propagate = False
    unittest.addModuleCleanup(LOGGER.removeHandler, handler)
    unittest.addModuleCleanup(handler.close)


class RabbitPublishTests(unittest.IsolatedAsyncioTestCase):
    async def test_publish_retries_three_times_with_same_task(self):
        """发布失败按 1、2、4 秒退避，第四次仍失败则将异常交回调用方。"""
        user_id = uuid4()
        task = AgentChatTask(
            task_id=uuid4(), user_id=user_id, session_id="retry", thread_id=f"{user_id}:retry",
            message_id=uuid4(), question="测试发布退避", fingerprint="retry-test",
        )
        for succeed in (True, False):
            with self.subTest(succeed=succeed):
                broker = AgentTaskBroker("amqp://127.0.0.1:5672/")
                broker._ready.set()
                failure = TimeoutError("模拟未收到发布确认")
                publish = AsyncMock(side_effect=[failure, failure, failure, None if succeed else failure])
                with (
                    patch.object(broker._broker, "publish", publish),
                    patch("Core.RabbitMQ.asyncio.sleep", new_callable=AsyncMock) as sleep,
                ):
                    if succeed:
                        await broker.publish(task)
                    else:
                        with self.assertRaises(TimeoutError):
                            await broker.publish(task)

                delays = [call.args[0] for call in sleep.await_args_list]
                LOGGER.info("MQ 退避：第四次成功=%s 发布次数=%d 退避秒数=%s", succeed, publish.await_count, delays)
                self.assertEqual(delays, [1, 2, 4])
                self.assertEqual(publish.await_count, 4)
                self.assertTrue(all(call == publish.await_args_list[0] for call in publish.await_args_list))
                self.assertEqual(publish.await_args.kwargs["correlation_id"], str(task.task_id))


class AgentRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        LOGGER.info("========== %s ==========", self._testMethodName)
        LOGGER.info("测试功能：%s", self.shortDescription())
        self.addCleanup(LOGGER.info, "测试结束：%s", self._testMethodName)
        self.user_id = uuid4()
        self.thread_id = f"{self.user_id}:audit"
        self.lock_key = session_fence_key(self.thread_id)
        self.timeline = []
        self.writes = []
        self.held_keys = set()
        self.commands = []
        self.block_stream = False
        self.interrupt_stream = False
        self.reject_renewal = False
        self.resume_agent = asyncio.Event()
        self.snapshot = SimpleNamespace(interrupts=(), values={"messages": [AIMessage(content="最终回答")]})

        @asynccontextmanager
        async def transaction():
            yield
            self.timeline.append("commit")

        @asynccontextmanager
        async def session_factory():
            yield SimpleNamespace(begin=transaction)

        async def create(**message):
            self.writes.append((message["role"], message["content"]))
            self.timeline.append(f"save:{message['role']}")
            return SimpleNamespace(id=uuid4())

        self.mapper = SimpleNamespace(is_thread_deleted=AsyncMock(return_value=False), create=create)
        self.enterContext(patch("Service.AgentService.ConversationMessageMapper", return_value=self.mapper))
        with (
            patch("app.Agents.mainAgentbuilder.build_streaming_agent", return_value=SimpleNamespace(
                aget_state=AsyncMock(return_value=self.snapshot),
            )),
            patch("app.Agents.mainAgentbuilder.stream_chat", self._stream),
        ):
            service = AgentService(
                checkpointer=None,
                session_factory=session_factory,
                redis=SimpleNamespace(client=SimpleNamespace(lock=self._redis_lock)),
            )

        self.app = FastAPI()
        self.app.include_router(router)
        self.app.state.agent_service = service
        for auth in (get_current_user, get_websocket_current_user):
            self.app.dependency_overrides[auth] = lambda: {"user_id": self.user_id}
        self.client = await self.enterAsyncContext(
            AsyncClient(transport=ASGITransport(app=self.app), base_url="http://test"),
        )

    async def use_queued_sse(self, *, fail_publish=False):
        config = get_settings().redis
        if config.host not in {"127.0.0.1", "localhost", "::1"}:
            self.skipTest("Redis Stream integration requires local Redis")
        redis = await self.enterAsyncContext(Redis(
            host=config.host, port=config.port, db=config.db, username=config.username,
            password=config.password, decode_responses=True, socket_connect_timeout=1,
        ))
        try:
            await asyncio.wait_for(redis.ping(), 2)
        except (RedisError, TimeoutError):
            self.skipTest("Local Redis is unavailable")
        self.redis = redis
        self.jobs = []
        self.workers = []

        async def publish(task):
            self.jobs.append(task)
            self.timeline.append("publish")
            if fail_publish:
                raise ConnectionError("simulated publish failure")
            self.workers.append(asyncio.create_task(queue.consume(task)))

        queue = AgentChatQueue(self.app.state.agent_service, RedisStore(redis), publish)
        self.app.state.agent_chat_queue = queue

        async def clean_up():
            self.resume_agent.set()
            if self.workers:
                await asyncio.wait_for(asyncio.gather(*self.workers), 3)
            for task in self.jobs:
                await redis.delete(queue._active_key(task.thread_id), queue._dedupe_key(task.fingerprint),
                                   queue._state_key(task.task_id), queue._stream_key(task.task_id),
                                   queue._owner_key(task.task_id))

        self.addAsyncCleanup(clean_up)
        return queue

    def _redis_lock(self, name, *, timeout, thread_local):
        async def acquire(*, blocking):
            if name in self.held_keys:
                return False
            self.held_keys.add(name)
            self.timeline.append("lock")
            return True

        async def release():
            self.held_keys.remove(name)
            self.timeline.append("release")

        async def renew():
            if self.reject_renewal:
                raise LockNotOwnedError("synthetic expired lease")

        return SimpleNamespace(name=name, acquire=acquire, release=release, reacquire=renew)

    async def _stream(self, payload, **kwargs):
        self.commands.append((payload, kwargs))
        self.timeline.append("run")
        try:
            yield {"type": "text_delta", "data": {"delta": "回复片段"}}
            if self.interrupt_stream:
                yield {"type": "interrupt", "data": {"items": [{"id": "pending", "value": {}}]}}
                return
            if self.block_stream:
                await self.resume_agent.wait()
            yield {"type": "done", "data": {}}
        finally:
            self.timeline.append("stream_closed")

    async def test_sse_persists_messages_and_releases_lease(self):
        """SSE 在运行 Agent 前提交用户问题，正常完成后保存回复。"""
        queue = await self.use_queued_sse()
        reply = await self.client.get("/chat/stream/audit", params={"question": "你好"})
        await asyncio.gather(*self.workers)
        LOGGER.info("GET SSE：HTTP %s headers=%s body=%r 流程=%s 写入=%s",
                    reply.status_code, reply.headers.get("content-type"), reply.text, self.timeline, self.writes)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.headers["x-accel-buffering"], "no")
        self.assertIn('event: text_delta\ndata: {"delta": "回复片段"}', reply.text)
        self.assertIn("event: done", reply.text)
        self.assertEqual(self.commands[0][1]["thread_id"], self.thread_id)
        self.assertEqual(self.writes, [(0, "你好"), (1, "最终回答")])
        self.assertEqual(self.timeline, ["save:0", "commit", "publish", "run", "save:1", "commit", "stream_closed"])
        self.assertEqual(self.jobs[0].thread_id, self.thread_id)
        self.assertFalse(await self.redis.exists(self.lock_key))
        stream_key = queue._stream_key(self.jobs[0].task_id)
        finished_ttl = await self.redis.pttl(stream_key)
        dedupe_ttl = await self.redis.pttl(queue._dedupe_key(self.jobs[0].fingerprint))
        LOGGER.info("写入 done 后 Stream TTL=%d ms，去重键 TTL=%d ms", finished_ttl, dedupe_ttl)
        self.assertGreater(finished_ttl, 290_000)
        self.assertLessEqual(finished_ttl, 300_000)
        self.assertGreater(dedupe_ttl, 55_000)
        self.assertLessEqual(dedupe_ttl, 60_000)
        replay = await self.client.get("/chat/stream/audit", params={"question": " 你好 "})
        await queue.consume(self.jobs[0])  # 模拟队列重复投递。
        await queue._append(self.jobs[0].task_id, {"type": "text_delta", "data": {"delta": "迟到的事件"}})
        self.assertEqual(await self.redis.xlen(stream_key), 2)
        self.assertLessEqual(await self.redis.pttl(stream_key), finished_ttl)
        LOGGER.info("重复输入及投递：HTTP %s 发布次数=%d Agent 次数=%d", replay.status_code, len(self.jobs), len(self.commands))
        self.assertEqual(replay.text, reply.text)
        self.assertEqual(len(self.jobs), 1)
        self.assertEqual(len(self.commands), 1)
        self.assertEqual(len(self.writes), 2)

    async def test_interrupt_leaves_reply_unsaved_and_releases_lease(self):
        """审批中断时保留用户问题，释放租约供后续恢复使用。"""
        await self.use_queued_sse()
        self.interrupt_stream = True
        reply = await self.client.get("/chat/stream/audit", params={"question": "需要审批"})
        LOGGER.info("审批中断：HTTP %s body=%r 写入=%s 流程=%s",
                    reply.status_code, reply.text, self.writes, self.timeline)
        self.assertEqual(reply.status_code, 200)
        self.assertIn("event: interrupt", reply.text)
        self.assertNotIn("event: done", reply.text)
        self.assertEqual(self.writes, [(0, "需要审批")])
        await asyncio.gather(*self.workers)
        self.assertFalse(await self.redis.exists(self.lock_key))

    async def test_resume_rejects_stale_approval_and_sends_command_without_new_user_message(self):
        """恢复审批核对 interrupt_id，匹配时发送 Command 并保存最终回复。"""
        self.snapshot.interrupts = (SimpleNamespace(id="pending"),)
        path = "/chat/stream/audit/resume"
        stale = await self.client.post(path, json={"interrupt_id": "outdated", "decision": "approve"})
        reply = await self.client.post(path, json={"interrupt_id": "pending", "decision": "approve"})
        LOGGER.info("POST resume：失效 HTTP %s、有效 HTTP %s 写入=%s 流程=%s",
                    stale.status_code, reply.status_code, self.writes, self.timeline)
        self.assertEqual((stale.status_code, reply.status_code), (409, 200))
        command = self.commands[0][0]
        self.assertIsInstance(command, Command)
        self.assertEqual(command.resume, {"pending": {"type": "approve"}})
        self.assertEqual(self.writes, [(1, "最终回答")])
        self.assertFalse(self.held_keys)

    async def test_websocket_uses_the_same_service_and_json_events(self):
        """WebSocket 的请求和响应沿用原有路径及 JSON 事件格式。"""
        received = iter((
            {"type": "websocket.connect"},
            {"type": "websocket.receive", "text": json.dumps({"session_id": "audit", "question": "WS 问题"})},
        ))
        sent = []

        async def receive():
            return next(received)

        async def send(message):
            sent.append(message)

        await self.app({"type": "websocket", "path": "/ws/chat", "headers": [], "query_string": b""}, receive, send)
        events = [json.loads(message["text"]) for message in sent if message["type"] == "websocket.send"]
        LOGGER.info("WebSocket：事件=%s 写入=%s 流程=%s", events, self.writes, self.timeline)
        self.assertEqual([event["type"] for event in events], ["text_delta", "done"])
        self.assertEqual(self.writes, [(0, "WS 问题"), (1, "最终回答")])
        self.assertFalse(self.held_keys)

    async def test_sse_disconnect_keeps_worker_running_and_rejects_concurrent_request(self):
        """客户端断开只结束读流，后台仍可完成，其他问题不能并发执行。"""
        queue = await self.use_queued_sse()
        self.block_stream = True
        first_frame = asyncio.Event()
        disconnect = asyncio.Event()
        sent = []

        async def receive():
            await disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)
            if message["type"] == "http.response.body":
                first_frame.set()
                await asyncio.Event().wait()

        scope = {"type": "http", "asgi": {"spec_version": "2.3"}, "method": "GET",
                 "path": "/chat/stream/audit", "query_string": b"question=first", "headers": []}
        running = asyncio.create_task(self.app(scope, receive, send))
        try:
            await asyncio.wait_for(first_frame.wait(), 2)
            self.assertTrue(await self.redis.exists(self.lock_key))
            running_ttl = await self.redis.pttl(queue._stream_key(self.jobs[0].task_id))
            LOGGER.info("Agent 运行期间 Stream TTL=%d ms，尚未进入终止后的保留窗口", running_ttl)
            self.assertGreater(running_ttl, 300_000)
            conflict = await self.client.get("/chat/stream/audit", params={"question": "second"})
            self.assertEqual(conflict.status_code, 409)
        finally:
            disconnect.set()
            await asyncio.wait_for(running, 2)
        self.assertTrue(await self.redis.exists(self.lock_key))
        self.resume_agent.set()
        await asyncio.wait_for(asyncio.gather(*self.workers), 3)
        LOGGER.info("SSE 断线：首帧 HTTP %s 并发 HTTP %s 后台流程=%s",
                    sent[0]["status"], conflict.status_code, self.timeline)
        self.assertEqual(self.writes, [(0, "first"), (1, "最终回答")])
        self.assertFalse(await self.redis.exists(self.lock_key))

    async def test_lease_loss_stops_upstream_and_sends_error(self):
        """锁续期失败时中止等待中的 Agent 调用并发送 SSE 错误事件。"""
        self.block_stream = True
        self.reject_renewal = True
        self.snapshot.interrupts = (SimpleNamespace(id="pending"),)
        with patch("Core.session_fence._RENEW_SECONDS", 0.01):
            reply = await asyncio.wait_for(
                self.client.post("/chat/stream/audit/resume", json={"interrupt_id": "pending", "decision": "approve"}), 2,
            )
        LOGGER.info("Redis 续期失败：HTTP %s body=%r 流程=%s", reply.status_code, reply.text, self.timeline)
        self.assertIn("event: error", reply.text)
        self.assertNotIn("event: done", reply.text)
        self.assertEqual(self.timeline[-2:], ["stream_closed", "release"])
        self.assertFalse(self.held_keys)

    async def test_queued_sse_heartbeats_while_waiting(self):
        """Redis Stream 暂无事件时，SSE 用注释帧保活。"""
        await self.use_queued_sse()
        self.block_stream = True
        turn = asyncio.create_task(self.client.get("/chat/stream/audit", params={"question": "heartbeat"}))
        try:
            with patch("Service.AgentChatQueue._HEARTBEAT_MS", 30):
                await asyncio.sleep(0.35)
                self.resume_agent.set()
                reply = await asyncio.wait_for(turn, 3)
        finally:
            self.resume_agent.set()
        LOGGER.info("心跳：HTTP %s，收到注释帧=%s", reply.status_code, ": keepalive\n\n" in reply.text)
        self.assertIn(": keepalive\n\n", reply.text)
        self.assertIn("event: done", reply.text)

    async def test_publish_failure_returns_503_without_duplicate_write(self):
        """发布失败时报告 503，同一问题的短时间重试不会再次落库。"""
        queue = await self.use_queued_sse(fail_publish=True)
        params = {"question": "publish failure"}
        failure = await self.client.get("/chat/stream/audit", params=params)
        replay = await self.client.get("/chat/stream/audit", params=params)
        await queue.consume(self.jobs[0])
        LOGGER.info("发布失败：HTTP %s，重试 HTTP %s，用户消息数=%d", failure.status_code, replay.status_code, len(self.writes))
        self.assertEqual(failure.status_code, 503)
        self.assertIn("event: error", replay.text)
        self.assertEqual(len(self.writes), 1)
        self.assertFalse(self.commands)

    async def test_xread_timeout_sends_heartbeat_then_continues_at_same_cursor(self):
        """单次阻塞读取超时会发送心跳，恢复后继续读取原任务。"""
        task_id = uuid4()
        calls = []

        async def xread(streams, **kwargs):
            calls.append(streams)
            if len(calls) == 1:
                await asyncio.Event().wait()
            return [(next(iter(streams)), [("1-0", {"event": '{"type":"done","data":{}}'})])]

        queue = AgentChatQueue(None, SimpleNamespace(), AsyncMock(), stream_reader=SimpleNamespace(xread=xread))
        with patch("Service.AgentChatQueue._HEARTBEAT_MS", 10):
            result = await asyncio.wait_for(self._collect_events(queue, task_id), 2)
        LOGGER.info("首次 XREAD 未返回，游标=%s，事件=%s", calls, result)
        self.assertEqual(result, [None, {"type": "done", "data": {}, "id": f"{task_id}:1-0"}])
        self.assertEqual(calls[0], calls[1])

    @staticmethod
    async def _collect_events(queue, task_id):
        return [event async for event in queue.read_events(task_id)]

    async def test_sse_resume_uses_event_cursor_and_checks_owner_and_retention(self):
        """断线续读只返回游标后的事件，并检查用户归属和流保留期。"""
        queue = await self.use_queued_sse()
        path = "/chat/stream/audit"
        first = await self.client.get(path, params={"question": "resume by event ID"})
        self.assertEqual(first.status_code, 200)
        first_id, done_id = [line[4:] for line in first.text.splitlines() if line.startswith("id: ")]
        task = self.jobs[0]
        self.assertRegex(first_id, rf"^{task.task_id}:\d+-\d+$")
        await self.redis.delete(queue._dedupe_key(task.fingerprint))

        resumed = await self.client.get(path, headers={"Last-Event-ID": first_id})
        self.assertEqual(resumed.status_code, 200)
        self.assertNotIn("event: text_delta", resumed.text)
        self.assertIn(f"id: {done_id}\nevent: done", resumed.text)
        already_done = await self.client.get(path, params={"lastRun": done_id})
        self.assertEqual(already_done.status_code, 200)
        self.assertEqual(already_done.text, "")
        malformed = await self.client.get(path, params={"lastRun": "invalid"})
        self.assertEqual(malformed.status_code, 422)
        wrong_session = await self.client.get("/chat/stream/other", params={"lastRun": first_id})
        self.assertEqual(wrong_session.status_code, 404)
        original_user = self.user_id
        try:
            self.user_id = uuid4()
            foreign = await self.client.get(path, params={"lastRun": first_id})
            self.assertEqual(foreign.status_code, 404)
        finally:
            self.user_id = original_user
        await self.redis.delete(queue._stream_key(task.task_id))
        expired = await self.client.get(path, params={"lastRun": first_id})
        self.assertEqual(expired.status_code, 410)
        self.assertEqual(len(self.jobs), 1)
        self.assertEqual(len(self.writes), 2)
        LOGGER.info("SSE 游标续读 HTTP=%d，已读完 HTTP=%d，他人会话 HTTP=%d，过期 HTTP=%d，发布次数=%d",
                    resumed.status_code, already_done.status_code, foreign.status_code, expired.status_code, len(self.jobs))
