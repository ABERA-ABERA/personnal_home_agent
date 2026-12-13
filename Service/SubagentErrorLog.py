"""用独立事务保存子任务异常，日志写入失败时保留终端诊断信息。"""

import asyncio
import logging
import os
import re
import traceback
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.exc import StatementError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = logging.getLogger(__name__)
_SECRET_NAME = re.compile(r"password|token|secret|api[_-]?key|authorization|(?:^|_)url$", re.I)
_CREDENTIAL = re.compile(
    r"(?i)(\b(?:password|token|secret|api[_ -]?key|authorization)\b['\"]?\s*[:=]\s*)"
    r"(['\"])(.*?)\2|"
    r"(\b(?:password|token|secret|api[_ -]?key|authorization)\b\s*[:=]\s*)(?:bearer\s+)?[^\s,;}]+"
)
_URL = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s'\">]+")
_INSERT = text("""
    INSERT INTO public.t_subagent_error_log
        (id, run_id, session_id, stage, tool_name, exception_type, error_message, stack_trace)
    VALUES
        (:id, :run_id, :session_id, :stage, :tool_name, :exception_type, :error_message, :stack_trace)
""")


def _redact(value: str) -> str:
    for key, secret in os.environ.items():
        if len(secret) >= 8 and _SECRET_NAME.search(key):
            value = value.replace(secret, "[已隐藏]")
    value = _URL.sub("[URL 已隐藏]", value)
    value = _CREDENTIAL.sub(lambda match: (match[1] or match[4]) + "[已隐藏]", value)
    return value.replace("\x00", "\\0")


def _describe(error: BaseException) -> str:
    if isinstance(error, StatementError):
        original = error.orig
        sqlstate = getattr(original, "sqlstate", None)
        return f"{type(original).__name__}，SQLSTATE 为 {sqlstate or '未知'}"
    return _redact(str(error))[:4000] or type(error).__name__


def _stack_trace(error: BaseException) -> str:
    # 只保留文件名、行号和函数名，以及处理后的异常消息。读取源码或局部变量会将输入带进日志。
    frames = traceback.extract_tb(error.__traceback__, limit=-40)
    parts = [f"{frame.filename}:{frame.lineno} in {frame.name}" for frame in frames]
    parts.append(f"{type(error).__name__}: {_describe(error)}")
    if isinstance(error, StatementError):
        return "\n".join(parts)
    cause = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    seen = {id(error)}
    while cause is not None and id(cause) not in seen and len(seen) < 8:
        seen.add(id(cause))
        parts.append(f"Caused by {type(cause).__name__}: {_describe(cause)}")
        parts.extend(
            f"{frame.filename}:{frame.lineno} in {frame.name}"
            for frame in traceback.extract_tb(cause.__traceback__, limit=-20)
        )
        if isinstance(cause, StatementError):
            break
        cause = cause.__cause__ or (None if cause.__suppress_context__ else cause.__context__)
    return "\n".join(parts)[-20000:]


class SubagentErrorLog:
    def __init__(self, sessions: async_sessionmaker[AsyncSession] | None = None):
        self.sessions = sessions

    async def record(
        self, stage: str, error: Exception, *, run_id: str | UUID | None = None,
        session_id: str | None = None, tool_name: str | None = None,
    ) -> None:
        error_type = type(error).__name__
        message = _describe(error)
        stack = _stack_trace(error)
        logger.error("子任务异常 stage=%s run=%s tool=%s error=%s\n%s", stage, run_id, tool_name, error_type, stack)
        if self.sessions is None:
            return
        try:
            async with asyncio.timeout(3):
                async with self.sessions() as db, db.begin():
                    await db.execute(_INSERT, {
                        "id": uuid4(),
                        "run_id": UUID(str(run_id)) if run_id is not None else None,
                        "session_id": session_id,
                        "stage": stage,
                        "tool_name": tool_name,
                        "exception_type": error_type,
                        "error_message": message,
                        "stack_trace": stack,
                    })
        except Exception as storage_error:
            logger.error(
                "子任务异常写入日志表失败 stage=%s run=%s error=%s detail=%s",
                stage, run_id, type(storage_error).__name__, _describe(storage_error),
            )
