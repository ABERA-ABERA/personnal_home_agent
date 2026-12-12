"""会话查询、置顶、改名及软删除的权限与边界测试。"""

import asyncio
import hashlib
import json
import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import jwt
from fakeredis.aioredis import FakeRedis
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import create_engine, func, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from Core import security
from Controller.agentController import chat_notifications, router as agent_router
from Controller.conversationController import router
from Core.property.redis_properties import user_token_key
from Core.redis import RedisStore, get_redis
from Core.security import get_current_user
from Domain.Entity.ConversationMessage import ConversationMessage
from Domain.Entity.AgentApproval import AgentApproval
from Domain.Entity.ConversationSession import ConversationSession
from Mapper.ConversationMessageMapper import ConversationDeletedError, ConversationMessageMapper
from Mapper.UserMapper import get_user_mapper
from Service.AgentService import AgentService
from Service.AgentChatQueue import AgentChatQueue
from Service.ConversationService import ConversationService
from Service.ConversationService import get_conversation_service
from tests.test_subagents import ChildModel, tool_call


LOG_PATH = Path(__file__).resolve().parent / "test_file" / "test_conversations.log"
LOGGER = logging.getLogger("tests.test_conversations")
LOGGER.setLevel(logging.INFO)
LOGGER.propagate = False


def setUpModule() -> None:
    """为本模块的会话鉴权测试创建独立日志文件。"""
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(LOG_PATH, mode="w", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOGGER.addHandler(handler)
    LOGGER.info("========== 会话权限与边界测试开始 ==========")


def tearDownModule() -> None:
    """刷新并关闭本模块的测试日志。"""
    LOGGER.info("========== 会话权限与边界测试结束 ==========")
    for handler in LOGGER.handlers[:]:
        handler.flush()
        handler.close()
        LOGGER.removeHandler(handler)


class LoggedIsolatedAsyncioTestCase(unittest.IsolatedAsyncioTestCase):
    """按函数分段记录测试功能、输入和输出。"""

    def setUp(self) -> None:
        LOGGER.info("%s", "=" * 80)
        LOGGER.info("测试函数：%s.%s", type(self).__name__, self._testMethodName)
        LOGGER.info("测试功能：%s", self.shortDescription() or "未填写说明")
        LOGGER.info("%s", "-" * 80)
        self.addCleanup(self._log_test_end)

    def _log_test_end(self) -> None:
        LOGGER.info("测试函数结束：%s", self._testMethodName)
        LOGGER.info("%s\n", "=" * 80)


class ConversationServiceBoundaryTests(LoggedIsolatedAsyncioTestCase):
    """验证 Service 始终以已认证用户构造隔离的 thread_id。"""

    async def test_session_id_from_another_user_is_prefixed_with_authenticated_user(self):
        """伪造他人会话 ID 时，只能组合出当前用户的 thread_id。"""
        authenticated_user_id = uuid4()
        other_user_id = uuid4()
        other_users_session_id = f"{other_user_id}:{uuid4()}"
        mapper = MagicMock()
        mapper.list_messages = AsyncMock(return_value=[])
        service = ConversationService(mapper)

        result = await service.list_messages(authenticated_user_id, other_users_session_id)

        LOGGER.info(
            "输入：authenticated_user_id=%s forged_session_id=%s",
            authenticated_user_id,
            other_users_session_id,
        )
        LOGGER.info("输出：mapper.list_messages 调用=%s；返回消息数=%d", mapper.list_messages.await_args, len(result))
        self.assertEqual(result, [])
        mapper.list_messages.assert_awaited_once_with(
            authenticated_user_id,
            f"{authenticated_user_id}:{other_users_session_id}",
        )

    async def test_empty_and_overlong_session_ids_are_rejected_before_query(self):
        """空白和组合后超长的会话 ID 必须在查询数据库前拒绝。"""
        user_id = uuid4()
        mapper = MagicMock()
        mapper.list_messages = AsyncMock(return_value=[])
        service = ConversationService(mapper)

        for session_id in ("", "   ", "x" * 255):
            with self.subTest(session_id_length=len(session_id)):
                with self.assertRaises(HTTPException) as raised:
                    await service.list_messages(user_id, session_id)
                LOGGER.info(
                    "输入：user_id=%s session_id_length=%d；输出：HTTP %s detail=%s",
                    user_id,
                    len(session_id),
                    raised.exception.status_code,
                    raised.exception.detail,
                )
                self.assertEqual(getattr(raised.exception, "status_code", None), 422)

        mapper.list_messages.assert_not_awaited()

    async def test_list_sessions_drops_rows_outside_authenticated_user_prefix(self):
        """会话列表不得返回前缀不属于当前用户的记录。"""
        authenticated_user_id = uuid4()
        other_user_id = uuid4()
        now = datetime.now(timezone.utc)
        mapper = MagicMock()
        mapper.list_sessions = AsyncMock(
            return_value=[
                {
                    "thread_id": f"{authenticated_user_id}:owned-session",
                    "title": "自己的对话",
                    "created_at": now,
                    "updated_at": now,
                    "is_pinned": False,
                },
                {
                    "thread_id": f"{other_user_id}:private-session",
                    "title": "其他用户的对话",
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "thread_id": f"{authenticated_user_id}:",
                    "title": "空会话 ID",
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
        service = ConversationService(mapper)

        result = await service.list_sessions(authenticated_user_id)

        LOGGER.info(
            "输入：authenticated_user_id=%s；Mapper 返回 thread_id=%s",
            authenticated_user_id,
            [row["thread_id"] for row in mapper.list_sessions.return_value],
        )
        LOGGER.info("输出：会话 ID=%s", [session.session_id for session in result])
        mapper.list_sessions.assert_awaited_once_with(authenticated_user_id)
        self.assertEqual([session.session_id for session in result], ["owned-session"])


class ConversationMapperScopeTests(LoggedIsolatedAsyncioTestCase):
    """检查 SQL 查询带有当前用户和会话两个过滤条件。"""

    async def test_message_query_filters_user_id_and_thread_id(self):
        """消息 SQL 必须将 user_id 与组合后的 thread_id 同时作为查询条件。"""
        authenticated_user_id = uuid4()
        other_user_id = uuid4()
        forged_session_id = f"{other_user_id}:{uuid4()}"
        expected_thread_id = f"{authenticated_user_id}:{forged_session_id}"

        result = MagicMock()
        result.scalars.return_value.all.return_value = []
        db = SimpleNamespace(execute=AsyncMock(return_value=result))
        mapper = ConversationMessageMapper(db)

        rows = await mapper.list_messages(authenticated_user_id, expected_thread_id)

        self.assertEqual(rows, [])
        statement = db.execute.await_args.args[0]
        compiled = statement.compile(dialect=postgresql.dialect())
        sql_text = str(compiled)
        LOGGER.info("输入：user_id=%s thread_id=%s", authenticated_user_id, expected_thread_id)
        LOGGER.info("输出 SQL：%s", " ".join(sql_text.split()))
        LOGGER.info("输出 SQL bind 参数：%s；返回消息数=%d", compiled.params, len(rows))
        self.assertIn("user_id", sql_text)
        self.assertIn("thread_id", sql_text)
        self.assertIn("is_deleted IS false", sql_text)
        self.assertIn(authenticated_user_id, compiled.params.values())
        self.assertIn(expected_thread_id, compiled.params.values())

    async def test_session_list_query_is_scoped_to_user_id(self):
        """会话汇总 SQL 必须按当前 user_id 查询。"""
        authenticated_user_id = uuid4()
        result = MagicMock()
        result.mappings.return_value.all.return_value = []
        db = SimpleNamespace(execute=AsyncMock(return_value=result))
        mapper = ConversationMessageMapper(db)

        rows = await mapper.list_sessions(authenticated_user_id)

        self.assertEqual(rows, [])
        statement = db.execute.await_args.args[0]
        compiled = statement.compile(dialect=postgresql.dialect())
        LOGGER.info("输入：authenticated_user_id=%s", authenticated_user_id)
        LOGGER.info("输出 SQL：%s", " ".join(str(compiled).split()))
        LOGGER.info("输出 SQL bind 参数：%s；返回会话数=%d", compiled.params, len(rows))
        self.assertIn("user_id", str(compiled))
        self.assertIn("t_agent_session", str(compiled))
        self.assertNotIn("t_chat_message", str(compiled))
        self.assertIn(authenticated_user_id, compiled.params.values())


class _RecordingConversationService:
    """Controller 测试替身：记录路由实际传入的用户和会话 ID。"""

    def __init__(self):
        self.list_sessions_user_ids = []
        self.list_messages_calls = []

    async def list_sessions(self, user_id):
        self.list_sessions_user_ids.append(user_id)
        return []

    async def list_messages(self, user_id, session_id):
        self.list_messages_calls.append((user_id, session_id))
        return []


class ConversationControllerAuthTests(LoggedIsolatedAsyncioTestCase):
    """通过真实 FastAPI 路由验证鉴权依赖与请求参数边界。"""

    async def asyncSetUp(self):
        self.authenticated_user_id = uuid4()
        self.other_user_id = uuid4()
        self.service = _RecordingConversationService()
        self.app = FastAPI()
        self.app.include_router(router)
        self.app.dependency_overrides[get_conversation_service] = lambda: self.service

        async def authenticated_user():
            return {"user_id": self.authenticated_user_id, "username": "owner"}

        self.app.dependency_overrides[get_current_user] = authenticated_user
        self.client = AsyncClient(
            transport=ASGITransport(app=self.app),
            base_url="http://test",
        )
        self.addAsyncCleanup(self.client.aclose)

    async def test_list_endpoint_uses_jwt_user_not_spoofed_user_id_query(self):
        """用户伪造 user_id 查询参数时，列表接口仍使用鉴权依赖给出的用户。"""
        response = await self.client.get(
            "/conversations",
            params={"user_id": str(self.other_user_id)},
        )

        LOGGER.info(
            "输入：GET /conversations?user_id=%s；鉴权用户=%s",
            self.other_user_id,
            self.authenticated_user_id,
        )
        LOGGER.info(
            "输出：HTTP %s body=%s service_user_ids=%s",
            response.status_code,
            response.json(),
            self.service.list_sessions_user_ids,
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), [])
        self.assertEqual(self.service.list_sessions_user_ids, [self.authenticated_user_id])

    async def test_message_endpoint_uses_jwt_user_when_session_and_user_are_spoofed(self):
        """伪造路径会话 ID 和 user_id 查询参数不能改变当前鉴权用户。"""
        forged_session_id = f"{self.other_user_id}:{uuid4()}"
        response = await self.client.get(
            f"/conversations/{forged_session_id}/messages",
            params={"user_id": str(self.other_user_id)},
        )

        LOGGER.info(
            "输入：GET /conversations/%s/messages?user_id=%s；鉴权用户=%s",
            forged_session_id,
            self.other_user_id,
            self.authenticated_user_id,
        )
        LOGGER.info(
            "输出：HTTP %s body=%s service_calls=%s",
            response.status_code,
            response.json(),
            self.service.list_messages_calls,
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), [])
        self.assertEqual(
            self.service.list_messages_calls,
            [(self.authenticated_user_id, forged_session_id)],
        )

    async def test_conversation_routes_reject_requests_without_bearer_token(self):
        """未携带 Bearer Token 的会话请求必须返回 401。"""
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_conversation_service] = lambda: self.service
        # 若 FastAPI 先解析这些依赖，也不要连接真实 Redis 或 PostgreSQL。
        app.dependency_overrides[get_user_mapper] = lambda: None
        app.dependency_overrides[get_redis] = lambda: None

        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.get("/conversations")

        LOGGER.info("输入：GET /conversations，无 Authorization 头；输出：HTTP %s body=%s", response.status_code, response.text)
        self.assertEqual(response.status_code, 401, response.text)


class _AsyncTestSession:
    """用同步的内存 SQLite 会话实现测试所需的 AsyncSession 接口。"""

    def __init__(self, engine):
        self.session = Session(engine)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.session.close()

    @asynccontextmanager
    async def begin(self):
        with self.session.begin():
            yield

    async def execute(self, statement):
        return self.session.execute(statement)

    async def scalar(self, statement):
        return self.session.scalar(statement)

    async def get(self, entity, identity):
        return self.session.get(entity, identity)

    def add(self, row):
        if isinstance(row, ConversationMessage) and row.session_seq is None:
            latest = self.session.scalar(select(func.max(ConversationMessage.session_seq)).where(
                ConversationMessage.user_id == row.user_id,
                ConversationMessage.thread_id == row.thread_id,
            ))
            row.session_seq = (latest or 0) + 1
        self.session.add(row)

    async def flush(self):
        self.session.flush()


class ConversationTestFixture(LoggedIsolatedAsyncioTestCase):
    """用真实路由、JWT 校验、Service 和 Mapper 验证会话变更。"""

    async def asyncSetUp(self):
        self.owner = uuid4()
        self.other_user = uuid4()
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys = ON")
            connection.exec_driver_sql("ATTACH DATABASE ':memory:' AS public")
            # PostgreSQL 专有的字段类型和消息序号触发器在本单元测试中由简化 DDL 代替。
            connection.exec_driver_sql("""
                CREATE TABLE public.t_agent_session (
                    user_id UUID NOT NULL, thread_id VARCHAR(255) NOT NULL,
                    first_user_question TEXT, title VARCHAR(80),
                    is_pinned BOOLEAN NOT NULL DEFAULT FALSE,
                    is_deleted BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (user_id, thread_id)
                )
            """)
            connection.exec_driver_sql("""
                CREATE TABLE public.t_chat_message (
                    id UUID PRIMARY KEY DEFAULT (lower(hex(randomblob(16)))),
                    user_id UUID NOT NULL, thread_id VARCHAR(255) NOT NULL,
                    role SMALLINT NOT NULL, session_seq BIGINT NOT NULL,
                    content TEXT NOT NULL, price NUMERIC, usage JSON, cache_hit BOOLEAN,
                    is_deleted BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (user_id, thread_id, session_seq),
                    FOREIGN KEY (user_id, thread_id) REFERENCES t_agent_session (user_id, thread_id)
                )
            """)
            sqlite_connection = connection.connection.driver_connection
            sqlite_connection.create_function("hashtextextended", 2, lambda key, seed: 0)
            sqlite_connection.create_function("pg_advisory_xact_lock", 1, lambda key: None)
            AgentApproval.__table__.create(connection)

        self.app = FastAPI()
        self.app.include_router(router)
        self.app.include_router(agent_router)
        self.app.state.db_sessionmaker = lambda: _AsyncTestSession(self.engine)
        self.streaming_agent = SimpleNamespace(aget_state=AsyncMock())
        self.session_lock = SimpleNamespace(acquire=AsyncMock(return_value=True), release=AsyncMock())
        with patch("app.Agents.mainAgentbuilder.build_streaming_agent", return_value=self.streaming_agent):
            self.app.state.agent_service = AgentService(
                checkpointer=None,
                session_factory=self.app.state.db_sessionmaker,
                redis=SimpleNamespace(client=SimpleNamespace(lock=lambda *args, **kwargs: self.session_lock)),
            )
        self.app.state.agent_chat_queue = AgentChatQueue(
            self.app.state.agent_service, SimpleNamespace(get=AsyncMock(return_value=str(uuid4()))), AsyncMock(),
            stream_reader=SimpleNamespace(),
        )

        jwt_settings = SimpleNamespace(jwt="conversation-unit-test-key-only-32", ALGORITHM="HS256",
                                       ACCESS_TOKEN_EXPIRE_MINUTES=5)
        self.enterContext(patch.object(security, "settings", SimpleNamespace(app=jwt_settings)))
        users = {user: SimpleNamespace(id=user, nickname="测试用户", is_banned=False)
                 for user in (self.owner, self.other_user)}
        digests = {}
        self.authorization = {}
        for user in users:
            token = security.create_access_token(user, "fixture-user")
            claims = jwt.decode(token, jwt_settings.jwt, algorithms=[jwt_settings.ALGORITHM])
            digests[user_token_key(user, UUID(claims["jti"]))] = hashlib.sha256(token.encode()).hexdigest()
            self.authorization[user] = {"Authorization": f"Bearer {token}"}
        self.app.dependency_overrides[get_user_mapper] = lambda: SimpleNamespace(get_by_id=AsyncMock(side_effect=users.get))
        self.app.dependency_overrides[get_redis] = lambda: SimpleNamespace(get=AsyncMock(side_effect=digests.get))
        self.client = await self.enterAsyncContext(AsyncClient(transport=ASGITransport(app=self.app), base_url="http://test"))

        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        with Session(self.engine) as db, db.begin():
            for user, session_id, minute in (
                (self.owner, "first", 1),
                (self.owner, "second", 2),
                (self.owner, "newest", 3),
                (self.other_user, "first", 4),
                (self.other_user, "private", 5),
            ):
                thread_id = f"{user}:{session_id}"
                db.add(ConversationSession(
                    user_id=user, thread_id=thread_id, first_user_question=f"{session_id} message 1",
                    title=f"{session_id} message 1", created_at=base + timedelta(minutes=minute, seconds=1),
                    updated_at=base + timedelta(minutes=minute, seconds=2),
                ))
                db.flush()
                for seq in (1, 2):
                    db.add(ConversationMessage(
                        id=uuid4(), user_id=user, thread_id=thread_id,
                        role=seq - 1, session_seq=seq, content=f"{session_id} message {seq}",
                        created_at=base + timedelta(minutes=minute, seconds=seq),
                    ))

    async def _request(self, method, path, *, user=None, **kwargs):
        response = await self.client.request(
            method, path, headers=kwargs.pop("headers", self.authorization.get(user, {})), **kwargs,
        )
        # 记录模拟用户、参数和响应，不输出 Authorization 头。
        LOGGER.info("输入：%s %s user=%s params=%s json=%s", method, path, user,
                    kwargs.get("params"), kwargs.get("json"))
        LOGGER.info("输出：HTTP %s body=%s", response.status_code, response.text)
        return response


class ConversationMutationTests(ConversationTestFixture):
    async def _pin(self, session_id, value, *, user, **kwargs):
        return await self._request("PATCH", f"/conversations/{session_id}/pin",
                                   user=user, json={"is_pinned": value}, **kwargs)

    async def _sessions(self, user):
        response = await self._request("GET", "/conversations", user=user)
        self.assertEqual(response.status_code, 200, response.text)
        return [(item["session_id"], item["is_pinned"]) for item in response.json()]

    async def test_subagent_reply_is_saved_once_and_streamed_to_its_owner(self):
        """主 Agent 委派、子任务产出、主 Agent 复核、重投去重与独立 SSE。"""
        from app.Agents import mainAgentbuilder as builder

        model = ChildModel(responses=[
            tool_call("subAgentsAsTool", name="writer", agentsID="a", TaskPrompte="write report",
                      type="normal_agent", toolsPermission=["write_file"], workspace="/reports"),
            AIMessage(content="queued"),
            tool_call("write_file", file_path="/result.md", content="artifact contents"),
            tool_call("TaskSummary", summary="report written"),
            AIMessage(content="reviewed result"),
        ])
        self.enterContext(patch.object(builder, "model", model))
        client = await self.enterAsyncContext(FakeRedis(decode_responses=True))
        saver = InMemorySaver()
        service = AgentService(
            checkpointer=saver, redis=RedisStore(client), session_factory=self.app.state.db_sessionmaker,
        )
        self.app.state.agent_service = service
        manager = service.agent_manager
        thread_id = f"{self.owner}:first"
        config = {"configurable": {"thread_id": thread_id}}
        with patch.object(builder, "MCPAdapter", side_effect=OSError("offline")):
            async with service.open_stream(user_id=self.owner, session_id="first", request="delegate") as events:
                original = [event async for event in events]
        self.assertEqual(original[-1]["type"], "done")
        self.assertIn("subAgentsAsTool", [event["data"]["name"] for event in original if event["type"] == "tool_start"])
        run, = await manager.queue.active(thread_id)
        self.assertEqual(run.status, "queued")
        await manager.execute(run.run_id)
        result_path = f"/reports/{run.run_id}/result.md"
        model.responses.insert(4, tool_call("read_file", file_path=result_path))
        with patch.object(manager.queue, "acknowledge", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                await manager.deliver(run.run_id)
        self.assertEqual(set(model.bound), {"ls", "read_file"})
        await manager.deliver(run.run_id)
        snapshot = await builder.build_streaming_agent(saver).aget_state(config)
        self.assertEqual(snapshot.next, ())
        self.assertEqual(snapshot.values["files"][result_path]["content"], "artifact contents")
        self.assertEqual(sum(m.id == run.run_id for m in snapshot.values["messages"]), 1)
        history = await self._request("GET", "/conversations/first/messages", user=self.owner)
        self.assertEqual(history.status_code, 200)
        self.assertEqual([row["content"] for row in history.json()[-3:]], ["delegate", "queued", "reviewed result"])
        records = [message for message in history.json() if message["id"] == run.run_id]
        self.assertEqual(len(records), 1)
        self.assertEqual((records[0]["role"], records[0]["content"]), (1, "reviewed result"))

        response = await chat_notifications({"user_id": self.owner}, service, "0-0")
        frame = await asyncio.wait_for(anext(response.body_iterator), 2)
        await response.body_iterator.aclose()
        self.assertIn("event: subagent_reply", frame)
        self.assertEqual(json.loads(frame.split("data: ")[1]), {"session_id": "first", "message_id": run.run_id})
        self.assertEqual(response.media_type, "text/event-stream")
        other = manager.queue.replies(self.other_user, None)
        self.assertEqual((await anext(other))["id"], "0-0")
        await other.aclose()
        invalid = await self._request("GET", "/chat/notifications", user=self.owner, headers={
            **self.authorization[self.owner], "Last-Event-ID": "invalid",
        })
        self.assertEqual(invalid.status_code, 422)
        unauthenticated = await self._request("GET", "/chat/notifications")
        self.assertEqual(unauthenticated.status_code, 401)
        LOGGER.info("原会话仅有一条主 Agent 复核回复，通知已按用户隔离")

    async def test_multiple_pins_can_be_set_and_removed_independently(self):
        """多个会话可同时置顶，组内按更新时间排序，重复置顶与取消置顶不会影响其他会话。"""
        self.assertEqual(await self._sessions(self.owner), [("newest", False), ("second", False), ("first", False)])
        for session_id, value in (("first", True), ("second", True), ("first", True)):
            reply = await self._pin(session_id, value, user=self.owner)
            self.assertEqual((reply.status_code, reply.content), (204, b""))
        self.assertEqual(await self._sessions(self.owner), [("second", True), ("first", True), ("newest", False)])
        self.assertEqual((await self._pin("first", False, user=self.owner)).status_code, 204)
        self.assertEqual(await self._sessions(self.owner), [("second", True), ("newest", False), ("first", False)])
        self.assertEqual(await self._sessions(self.other_user), [("private", False), ("first", False)])

    async def test_new_message_only_updates_session_timestamp(self):
        """消息追加后刷新会话更新时间；置顶状态只出现在会话列表。"""
        self.assertEqual((await self._pin("first", True, user=self.owner)).status_code, 204)
        async with _AsyncTestSession(self.engine) as db, db.begin():
            message = await ConversationMessageMapper(db).create(
                user_id=self.owner, thread_id=f"{self.owner}:first", role=0, content="继续提问",
            )
            LOGGER.info("写入新消息：序号=%s created_at=%s", message.session_seq, message.created_at)
            created_at = message.created_at
        response = await self._request("GET", "/conversations/first/messages", user=self.owner)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()), 3)
        self.assertTrue(all("is_pinned" not in item for item in response.json()))
        self.assertIn(("first", True), await self._sessions(self.owner))
        with Session(self.engine) as db:
            summary = db.get(ConversationSession, (self.owner, f"{self.owner}:first"))
            LOGGER.info("会话摘要：updated_at=%s is_pinned=%s", summary.updated_at, summary.is_pinned)
            self.assertEqual(summary.updated_at, created_at)

    async def test_first_user_question_is_copied_once_and_rename_changes_only_title(self):
        """首次写入保存完整首问，改名与后续提问均不覆盖首问。"""
        thread_id = f"{self.owner}:new-thread"
        first_question = "  首问原文 " + "长" * 90 + "  "
        async with _AsyncTestSession(self.engine) as db, db.begin():
            await ConversationMessageMapper(db).create(
                user_id=self.owner, thread_id=thread_id, role=0, content=first_question,
            )
        reply = await self._request("GET", "/conversations", user=self.owner)
        titles = {entry["session_id"]: entry["title"] for entry in reply.json()}
        self.assertEqual(titles["new-thread"], first_question.strip()[:80])
        reply = await self._request("PATCH", "/conversations/new-thread/title",
                                    user=self.owner, json={"title": "  用户新标题  "})
        self.assertEqual((reply.status_code, reply.content), (204, b""))
        async with _AsyncTestSession(self.engine) as db, db.begin():
            await ConversationMessageMapper(db).create(
                user_id=self.owner, thread_id=thread_id, role=0, content="另一条问题",
            )
        reply = await self._request("GET", "/conversations", user=self.owner)
        titles = {entry["session_id"]: entry["title"] for entry in reply.json()}
        self.assertEqual(titles["new-thread"], "用户新标题")
        with Session(self.engine) as db:
            summary = db.get(ConversationSession, (self.owner, thread_id))
            LOGGER.info("会话摘要：first_user_question=%r title=%r", summary.first_user_question, summary.title)
            self.assertEqual(summary.first_user_question, first_question)

    async def test_rename_validates_title_and_conversation_owner(self):
        """非法标题、伪造用户 ID 和试图改他人会话都被拒绝。"""
        path = "/conversations/first/title"
        for payload in ({}, {"title": "  "}, {"title": "长" * 81}, {"title": "名称\0末尾"},
                        {"title": "新标题", "user_id": str(self.other_user)}):
            reply = await self._request("PATCH", path, user=self.owner, json=payload)
            self.assertEqual(reply.status_code, 422, reply.text)
        for session_id in ("private", f"{self.other_user}:private"):
            reply = await self._request("PATCH", f"/conversations/{session_id}/title", user=self.owner,
                                        params={"user_id": str(self.other_user)}, json={"title": "不应改名"})
            self.assertEqual((reply.status_code, reply.json()), (404, {"detail": "会话不存在"}))
        reply = await self._request("PATCH", path, json={"title": "匿名改名"})
        self.assertEqual(reply.status_code, 401)
        reply = await self._request("PATCH", path, user=self.owner, params={"user_id": str(self.other_user)},
                                    json={"title": "属于我的标题"})
        self.assertEqual(reply.status_code, 204)
        reply = await self._request("GET", "/conversations", user=self.other_user)
        self.assertEqual({entry["session_id"]: entry["title"] for entry in reply.json()}["first"], "first message 1")

    async def test_soft_delete_hides_history_and_prevents_reactivation(self):
        """删除后隐藏会话及历史，保留数据库行，并拒绝重复变更、继续聊天和恢复审批。"""
        self.assertEqual((await self._pin("first", True, user=self.owner)).status_code, 204)
        reply = await self._request("DELETE", "/conversations/first", user=self.owner)
        self.assertEqual((reply.status_code, reply.content), (204, b""))
        self.assertEqual(await self._sessions(self.owner), [("newest", False), ("second", False)])
        reply = await self._request("GET", "/conversations/first/messages", user=self.owner)
        self.assertEqual((reply.status_code, reply.json()), (200, []))
        self.assertEqual((await self._request("DELETE", "/conversations/first", user=self.owner)).status_code, 404)
        self.assertEqual((await self._pin("first", True, user=self.owner)).status_code, 404)
        rename = await self._request("PATCH", "/conversations/first/title", user=self.owner, json={"title": "已删除"})
        self.assertEqual(rename.status_code, 404)
        same_id = await self._request("GET", "/conversations/first/messages", user=self.other_user)
        self.assertEqual(len(same_id.json()), 2)

        thread_id = f"{self.owner}:first"
        with Session(self.engine) as db:
            rows = db.scalars(select(ConversationMessage).where(ConversationMessage.thread_id == thread_id)).all()
            summary = db.get(ConversationSession, (self.owner, thread_id))
            flags = [row.is_deleted for row in rows]
            LOGGER.info("软删除结果：thread_id=%s；会话 is_deleted=%s is_pinned=%s；消息 is_deleted=%s",
                        thread_id, summary.is_deleted, summary.is_pinned, flags)
            self.assertTrue(summary.is_deleted)
            self.assertFalse(summary.is_pinned)
            self.assertEqual(flags, [True, True])
        async with _AsyncTestSession(self.engine) as db:
            with self.assertRaises(ConversationDeletedError):
                await ConversationMessageMapper(db).create(
                    user_id=self.owner, thread_id=thread_id, role=1, content="不应写入的回复",
                )
        for method, path, params in (
            ("GET", "/chat/stream/first", {"params": {"question": "继续"}}),
            ("POST", "/chat/stream/first/resume", {"json": {"interrupt_id": "pending", "decision": "approve"}}),
        ):
            reply = await self._request(method, path, user=self.owner, **params)
            self.assertEqual(reply.status_code, 404, reply.text)
        self.streaming_agent.aget_state.assert_not_awaited()
        self.assertEqual(self.session_lock.release.await_count, 1)

    async def test_foreign_session_and_user_id_cannot_change_another_users_conversation(self):
        """他人会话、拼接的 thread_id 和伪造的 user_id 都无法越权修改会话。"""
        for session_id in ("private", f"{self.other_user}:private", "missing"):
            with self.subTest(session_id=session_id):
                params = {"user_id": str(self.other_user)}
                pinned = await self._pin(session_id, True, user=self.owner, params=params)
                deleted = await self._request("DELETE", f"/conversations/{session_id}", user=self.owner, params=params)
                for reply in (pinned, deleted):
                    self.assertEqual((reply.status_code, reply.json()), (404, {"detail": "会话不存在"}))
        self.assertEqual(await self._sessions(self.other_user), [("private", False), ("first", False)])

        # 两个用户有同名会话时，伪造查询参数仍然只影响 JWT 所属用户的会话。
        reply = await self._pin("first", True, user=self.owner, params={"user_id": str(self.other_user)})
        self.assertEqual(reply.status_code, 204)
        self.assertIn(("first", True), await self._sessions(self.owner))
        self.assertIn(("first", False), await self._sessions(self.other_user))

    async def test_mutations_require_a_valid_bearer_token(self):
        """缺少 JWT 或 JWT 无效时返回 401，原会话不被更改。"""
        for headers in ({}, {"Authorization": "Bearer invalid-test-token"}):
            pin = await self._request("PATCH", "/conversations/first/pin", headers=headers, json={"is_pinned": True})
            delete = await self._request("DELETE", "/conversations/first", headers=headers)
            self.assertEqual((pin.status_code, delete.status_code), (401, 401))
        self.assertIn(("first", False), await self._sessions(self.owner))

    async def test_invalid_pin_payload_and_session_ids_are_rejected(self):
        """拒绝非布尔值、额外 user_id 请求字段，以及空白或超长的会话 ID。"""
        for payload in ({}, {"is_pinned": "true"}, {"is_pinned": 1},
                        {"is_pinned": True, "user_id": str(self.other_user)}):
            pin = await self._request("PATCH", "/conversations/first/pin", user=self.owner, json=payload)
            self.assertEqual(pin.status_code, 422, pin.text)
        for session_id in ("%20", "session%00", "x" * (255 - len(str(self.owner)))):
            pin = await self._pin(session_id, True, user=self.owner)
            delete = await self._request("DELETE", f"/conversations/{session_id}", user=self.owner)
            self.assertEqual((pin.status_code, delete.status_code), (422, 422))
        max_length = 255 - len(str(self.owner)) - 1
        self.assertEqual((await self._pin("x" * max_length, True, user=self.owner)).status_code, 404)
        self.assertIn(("first", False), await self._sessions(self.owner))


if __name__ == "__main__":
    unittest.main()
