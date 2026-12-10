"""会话查询权限与边界条件单元测试。"""

import unittest
from datetime import datetime, timezone
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy.dialects import postgresql

from Controller.conversationController import router
from Core.redis import get_redis
from Core.security import get_current_user
from Mapper.ConversationMessageMapper import ConversationMessageMapper
from Mapper.UserMapper import get_user_mapper
from Service.ConversationService import ConversationService
from Service.ConversationService import get_conversation_service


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
        LOGGER.info("\n%s", "=" * 80)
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
        LOGGER.info("输出 SQL：%s", sql_text)
        LOGGER.info("输出 SQL bind 参数：%s；返回消息数=%d", compiled.params, len(rows))
        self.assertIn("user_id", sql_text)
        self.assertIn("thread_id", sql_text)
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
        LOGGER.info("输出 SQL：%s", compiled)
        LOGGER.info("输出 SQL bind 参数：%s；返回会话数=%d", compiled.params, len(rows))
        self.assertIn("user_id", str(compiled))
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


if __name__ == "__main__":
    unittest.main()
