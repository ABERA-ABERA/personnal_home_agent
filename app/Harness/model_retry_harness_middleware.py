from langchain.agents.middleware import AgentMiddleware, AgentState, TodoListMiddleware, hook_config
from langchain.agents.middleware import  ModelRequest, ModelResponse
import asyncio
import logging
import random
import time
from typing import Any, Callable
from langchain_core.language_models import BaseChatModel
logger = logging.getLogger(__name__)
class model_retry_harness_middleware(AgentMiddleware):

  def __init__(self,
        max_retries: int = 3,
        initial_delay: float = 1.0,
        max_delay: float = 16.0,
        backoff_factor: float = 2.0,
        jitter: bool = True,
        fallback_model: BaseChatModel | None = None,
    ) -> None:
        super().__init__()
        if max_retries < 0:
            raise ValueError("max_retries 不能小于 0")
        self.max_retries = max_retries
        self.initial_delay = initial_delay
        self.max_delay = max_delay
        self.backoff_factor = backoff_factor
        self.jitter = jitter
        self.fallback_model = fallback_model
  
  def _is_retryable(self, exc: Exception) -> bool:
        """判断异常是否属于可重试的瞬时故障（限流、超时、服务不可用等）"""
        if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError)):
            return True
        # 兼容 OpenAI / 阿里云百炼 / httpx 等常见状态码属性
        status_code = getattr(exc, "status_code", None)
        if status_code in {408, 429, 500, 502, 503, 504}:
            return True
        err_msg = str(exc).lower()
        return any(
            kw in err_msg
            for kw in ("rate limit", "429", "timeout", "timed out", "temporarily unavailable", "502", "503")
        )
  def _compute_delay(self, attempt: int) -> float:
        """计算第 attempt 次重试的退避等待秒数（含随机抖动防止雪崩）"""
        delay = min(self.initial_delay * (self.backoff_factor ** attempt), self.max_delay)
        if self.jitter:
            delay = delay * random.uniform(0.75, 1.25)
        return delay
  
  async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Any],
  ) -> ModelResponse[Any]:
    last_exc: Exception = RuntimeError("模型调用未执行任何尝试")
    for attempt in range(self.max_retries + 1):
        try:
            return await handler(request)
        except Exception as exc:
            last_exc: Exception = RuntimeError("模型调用未执行任何尝试")
            last_exc = exc
            if not self._is_retryable(exc) or attempt == self.max_retries:
                    break

            delay = self._compute_delay(attempt)
            logger.warning(
                    "模型调用失败（第 %d/%d 次重试），%.2fs 后重试，异常: %s",
                    attempt + 1,
                    self.max_retries,
                    delay,
                    exc,
                )
            await asyncio.sleep(delay)
    if self.fallback_model is not None:
            logger.error("主模型重试全部失败（%s），切换至备用模型执行降级调用", last_exc)
            fallback_request = request.override(model=self.fallback_model)
            return await handler(fallback_request)

    raise last_exc

  
  