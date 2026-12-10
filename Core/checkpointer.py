"""LangGraph PostgreSQL checkpointer 生命周期与会话隔离键。"""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from dotenv import load_dotenv
from fastapi import FastAPI
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


load_dotenv(Path(__file__).resolve().parents[1] / ".env")


def build_thread_id(user_id: UUID | str, session_id: str) -> str:
    """将用户和会话组合成 LangGraph thread_id，避免不同用户共享检查点。"""
    user_key = "" if user_id is None else str(user_id).strip()
    if not user_key:
        raise ValueError("user_id 不能为空")
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError("session_id 不能为空")
    if "\x00" in session_id:
        raise ValueError("session_id 不能包含空字符")

    thread_id = f"{user_key}:{session_id}"
    if len(thread_id) > 255:
        raise ValueError("user_id 与 session_id 组合后的 thread_id 不能超过 255 个字符")
    return thread_id


@asynccontextmanager
async def postgres_checkpointer_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """应用运行期间复用 PostgreSQL 连接池，并在启动时应用 LangGraph 表迁移。"""
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        raise RuntimeError("请设置 DATABASE_URL，指向 Personal_Agent PostgreSQL 数据库。")

    # 单独的 psycopg 池供 LangGraph checkpoint 读写；SQLAlchemy 池仍供 ORM 使用。
    pool = AsyncConnectionPool(
        conninfo=dsn,
        min_size=1,
        max_size=10,
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
        },
        open=False,
        timeout=30,
        max_idle=600,
        max_lifetime=1800,
        name="agent-checkpointer",
    )
    try:
        await pool.open(wait=True, timeout=30)
        checkpointer = AsyncPostgresSaver(pool)
        # 首次运行会创建 checkpoints、checkpoint_blobs、checkpoint_writes 等表。
        await checkpointer.setup()
        app.state.agent_checkpointer = checkpointer
        app.state.agent_checkpointer_pool = pool
        yield
    finally:
        if hasattr(app.state, "agent_checkpointer"):
            del app.state.agent_checkpointer
        if hasattr(app.state, "agent_checkpointer_pool"):
            del app.state.agent_checkpointer_pool
        await pool.close()
