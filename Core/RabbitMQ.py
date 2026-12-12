"""RabbitMQ transport for queued SSE chat jobs."""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress

from aio_pika.exceptions import AMQPException
from faststream import AckPolicy
from faststream.rabbit import Channel, RabbitBroker, RabbitExchange, RabbitQueue

from Domain.DTO.AgentDTO import AgentChatTask


logger = logging.getLogger(__name__)
_PUBLISH_RETRY_DELAYS = (1, 2, 4)
CHAT_TASK_ROUTING_KEY = "agent.chat.task"
CHAT_TASK_EXCHANGE = RabbitExchange("ex.personal_agent.agent_events", durable=True)
CHAT_TASK_QUEUE = RabbitQueue(
    "q_personal_agent_agent_events", durable=True, routing_key=CHAT_TASK_ROUTING_KEY,
)


class AgentTaskBroker:
    def __init__(self, url: str) -> None:
        self._broker = RabbitBroker(
            url, timeout=5, default_channel=Channel(prefetch_count=4, on_return_raises=True),
        )
        self._ready = asyncio.Event()

    async def publish(self, task: AgentChatTask) -> None:
        """持久化发布任务；连接或确认失败时按 1、2、4 秒退避重试。"""
        payload = task.model_dump(mode="json")
        task_id = str(task.task_id)
        for attempt in range(len(_PUBLISH_RETRY_DELAYS) + 1):
            try:
                await asyncio.wait_for(self._ready.wait(), 5)
                await asyncio.wait_for(self._broker.publish(
                    payload, exchange=CHAT_TASK_EXCHANGE, routing_key=CHAT_TASK_ROUTING_KEY,
                    persist=True, mandatory=True, timeout=5, correlation_id=task_id,
                ), 5)
            except (AMQPException, OSError) as error:
                if attempt == len(_PUBLISH_RETRY_DELAYS):
                    raise
                delay = _PUBLISH_RETRY_DELAYS[attempt]
                logger.warning(
                    "RabbitMQ 发布失败，%s 秒后进行第 %s 次重试 task=%s error=%s",
                    delay, attempt + 1, task_id, type(error).__name__,
                )
                await asyncio.sleep(delay)
            else:
                return

    @asynccontextmanager
    async def listen(self, handler: Callable[[AgentChatTask], Awaitable[None]]) -> AsyncIterator[None]:
        @self._broker.subscriber(CHAT_TASK_QUEUE, CHAT_TASK_EXCHANGE, ack_policy=AckPolicy.NACK_ON_ERROR)
        async def consume(task: AgentChatTask) -> None:
            # 处理成功后 ACK；异常交给 FastStream NACK，允许 RabbitMQ 重投。
            try:
                await handler(task)
            except Exception:
                await asyncio.sleep(1)
                raise

        async def start() -> None:
            while True:
                try:
                    await self._broker.start()
                except Exception as error:
                    logger.warning("RabbitMQ chat listener is not ready: %s", type(error).__name__)
                    await self._broker.stop()
                    await asyncio.sleep(5)
                else:
                    self._ready.set()
                    return

        startup = asyncio.create_task(start())
        try:
            yield
        finally:
            startup.cancel()
            with suppress(asyncio.CancelledError):
                await startup
            await self._broker.stop()
