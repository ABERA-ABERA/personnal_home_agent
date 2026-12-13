"""模型连接失败时按配置顺序切换备用模型。"""

import logging
import os
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from openai import APIConnectionError
from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

logger = logging.getLogger(__name__)


class ModelFallbackMiddleware(AgentMiddleware):
    def __init__(self, models: list[BaseChatModel]) -> None:
        super().__init__()
        self.models = models

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse[Any]]],
    ) -> ModelResponse[Any]:
        try:
            return await handler(request)
        except (TimeoutError, ConnectionError, httpx.TimeoutException, httpx.NetworkError, APIConnectionError):
            if not self.models:
                raise
            logger.warning("主模型连接失败，尝试备用模型")

        for index, model in enumerate(self.models):
            try:
                return await handler(request.override(model=model))
            except (TimeoutError, ConnectionError, httpx.TimeoutException, httpx.NetworkError, APIConnectionError):
                if index == len(self.models) - 1:
                    raise
                logger.warning("备用模型连接失败，尝试下一个备用模型")
        raise RuntimeError("未配置备用模型")


def configured_fallback_middleware() -> list[ModelFallbackMiddleware]:
    names = [name.strip() for name in os.getenv("LLM_FALLBACK_MODELS", "").split(",") if name.strip()]
    if not names:
        return []
    models = [
        init_chat_model(
            model=name,
            model_provider="openai",
            base_url=os.getenv("LLM_BASE_URL"),
            api_key=os.getenv("LLM_API_KEY"),
        )
        for name in names
    ]
    return [ModelFallbackMiddleware(models)]
