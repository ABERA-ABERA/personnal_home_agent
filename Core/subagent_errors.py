"""任务上下文内已经处理的异常仍可通知后台执行器。"""

from collections.abc import Awaitable, Callable
from contextvars import ContextVar

ChildErrorHandler = Callable[[str, Exception], Awaitable[None]]
child_error_handler: ContextVar[ChildErrorHandler | None] = ContextVar("child_error_handler", default=None)


async def report_child_error(tool_name: str, error: Exception) -> None:
    handler = child_error_handler.get()
    if handler is not None:
        await handler(tool_name, error)
