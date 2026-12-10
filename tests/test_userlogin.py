"""登录与鉴权测试：使用临时测试账号和实际 Redis，不写入用户数据库。"""

import asyncio
import hashlib
import logging
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import jwt
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.request_context import current_user_id
from Controller.userCtroller import router
from Core.config import settings
from Core.property.redis_properties import user_token_key
from Core.redis import redis_lifespan
from Core.security import CurrentUser, hash_password
from Mapper.UserMapper import get_user_mapper


LOG_PATH = Path(__file__).resolve().parent / "test_file" / "test_userlogin.log"
LOGGER = logging.getLogger("tests.test_userlogin")
LOGGER.setLevel(logging.INFO)
LOGGER.propagate = False
TEST_PASSWORD = "unit-test-password-only"


def setUpModule():
    """日志仅记录本测试生成的模拟账号和临时令牌。"""
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(LOG_PATH, mode="a", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOGGER.addHandler(handler)
    LOGGER.info("========== 用户登录测试开始 ==========")


def tearDownModule():
    LOGGER.info("========== 用户登录测试结束 ==========")
    for handler in LOGGER.handlers[:]:
        handler.flush()
        handler.close()
        LOGGER.removeHandler(handler)


class _FakeDatabase:
    async def flush(self):
        """模拟数据库提交前的 flush。"""


class _FakeMapper:
    """仅替代数据库访问，登录、JWT、Redis 和鉴权逻辑调用项目代码。"""

    def __init__(self, user):
        self.user = user
        self.db = _FakeDatabase()

    async def get_by_login(self, username):
        return self.user if username == self.user.email else None

    async def get_by_id(self, user_id):
        return self.user if user_id == self.user.id else None


class UserLoginTests(unittest.IsolatedAsyncioTestCase):
    """覆盖登录、Redis 令牌校验和请求上下文。"""

    async def asyncSetUp(self):
        # 每个用例独立打印函数名与文档说明，方便在日志中定位。
        LOGGER.info("\n%s", "=" * 72)
        LOGGER.info("测试函数：%s.%s", type(self).__name__, self._testMethodName)
        LOGGER.info("测试功能：%s", self.shortDescription() or "未填写说明")
        LOGGER.info("%s", "-" * 72)
        self.addCleanup(self._log_test_end)
        self.user = SimpleNamespace(
            id=uuid4(), nickname="测试用户", email=f"test-{uuid4().hex}@example.test",
            password_hash=hash_password(TEST_PASSWORD), is_banned=False,
            phone=None, avatar_url=None, created_at=datetime.now(timezone.utc),
            last_login_at=None,
        )
        self.app = FastAPI(lifespan=redis_lifespan)
        self.app.include_router(router)
        self.app.dependency_overrides[get_user_mapper] = lambda: _FakeMapper(self.user)

        @self.app.get("/test/context")
        async def context_endpoint(user: CurrentUser):
            # 在受保护接口内读取 ContextVar，而非依赖函数返回值。
            await asyncio.sleep(0)
            value = current_user_id.get()
            return {"context_user_id": str(value) if value else None}

        @self.app.get("/test/anonymous")
        async def anonymous_endpoint():
            value = current_user_id.get()
            return {"context_user_id": str(value) if value else None}

        self.lifespan = self.app.router.lifespan_context(self.app)
        await self.lifespan.__aenter__()
        self.addAsyncCleanup(self.lifespan.__aexit__, None, None, None)
        self.redis = self.app.state.redis_store
        self.keys = []
        self.addAsyncCleanup(self._delete_test_keys)
        self.client = AsyncClient(transport=ASGITransport(app=self.app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)
        LOGGER.info("测试账号=%s，测试密码=%s，用户ID=%s", self.user.email, TEST_PASSWORD, self.user.id)

    def _log_test_end(self):
        """在连接和临时键清理后标记用例结束。"""
        LOGGER.info("测试函数结束：%s", self._testMethodName)
        LOGGER.info("%s\n", "=" * 72)

    async def _delete_test_keys(self):
        # 只清理本次生成的 token 键，不触碰其他用户的 Redis 数据。
        if self.keys:
            LOGGER.info("清理本次生成的 Redis 键，数量=%d", len(self.keys))
            await self.redis.delete(*self.keys)

    async def _login(self):
        response = await self.client.post(
            "/users/login", data={"username": self.user.email, "password": TEST_PASSWORD}
        )
        LOGGER.info("登录响应 HTTP %s", response.status_code)
        self.assertEqual(response.status_code, 200, response.text)
        token = response.json()["access_token"]
        payload = jwt.decode(token, settings.app.jwt, algorithms=[settings.app.ALGORITHM])
        key = user_token_key(self.user.id, UUID(payload["jti"]))
        self.keys.append(key)
        LOGGER.info("测试 JWT=%s", token)
        LOGGER.info("JWT 内容 sub=%s jti=%s exp=%s", payload["sub"], payload["jti"], payload["exp"])
        return token, payload, key

    async def test_login_stores_jwt_and_sets_request_context(self):
        """登录后验证 JWT、Redis 摘要、TTL 和鉴权上下文。"""
        token, payload, key = await self._login()
        self.assertEqual(payload["sub"], str(self.user.id))
        self.assertIsNotNone(self.user.last_login_at)
        stored = await self.redis.get(key)
        ttl = await self.redis.ttl(key)
        LOGGER.info("Redis key=%s，摘要=%s，TTL=%s秒", key, stored, ttl)
        self.assertEqual(stored, hashlib.sha256(token.encode("utf-8")).hexdigest())
        self.assertGreater(ttl, 0)
        response = await self.client.get("/test/context", headers={"Authorization": f"Bearer {token}"})
        LOGGER.info("鉴权响应 HTTP %s，上下文 user_id=%s", response.status_code, response.json().get("context_user_id"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["context_user_id"], str(self.user.id))
        response = await self.client.get("/test/anonymous")
        LOGGER.info("请求结束后的匿名请求上下文=%s", response.json()["context_user_id"])
        self.assertIsNone(response.json()["context_user_id"])
        self.assertIsNone(current_user_id.get())

    async def test_wrong_password_and_unknown_account(self):
        """错误密码或不存在的账号均无法登录。"""
        for username, password in ((self.user.email, "wrong-test-password"), ("missing@example.test", TEST_PASSWORD)):
            response = await self.client.post("/users/login", data={"username": username, "password": password})
            LOGGER.info("失败登录账号=%s 测试密码=%s HTTP=%s", username, password, response.status_code)
            self.assertEqual(response.status_code, 400)
        self.assertIsNone(self.user.last_login_at)

    async def test_redis_revocation_and_invalid_jwt(self):
        """令牌被删除或内容非法时，保护接口拒绝请求。"""
        token, _, key = await self._login()
        await self.redis.delete(key)
        response = await self.client.get("/test/context", headers={"Authorization": f"Bearer {token}"})
        LOGGER.info("Redis 键删除后 HTTP=%s，上下文=%s", response.status_code, current_user_id.get())
        self.assertEqual(response.status_code, 401)
        response = await self.client.get("/test/context", headers={"Authorization": "Bearer invalid"})
        LOGGER.info("无效 JWT HTTP=%s", response.status_code)
        self.assertEqual(response.status_code, 401)
        self.assertIsNone(current_user_id.get())

    async def test_banned_user_is_rejected(self):
        """账号被封禁后不能登录，已有令牌也不能访问。"""
        token, _, _ = await self._login()
        self.user.is_banned = True
        protected = await self.client.get("/test/context", headers={"Authorization": f"Bearer {token}"})
        login = await self.client.post("/users/login", data={"username": self.user.email, "password": TEST_PASSWORD})
        LOGGER.info("封禁账号鉴权 HTTP=%s，登录 HTTP=%s", protected.status_code, login.status_code)
        self.assertEqual(protected.status_code, 403)
        self.assertEqual(login.status_code, 403)


if __name__ == "__main__":
    unittest.main()
