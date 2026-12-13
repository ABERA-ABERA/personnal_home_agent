"""Agent 执行、审批恢复和对话落库。"""

import json
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, asynccontextmanager
from typing import Annotated, Literal
from uuid import UUID

from anyio import CancelScope
from deepagents.backends.protocol import FileData
from fastapi import Depends
from langchain_core.messages import AIMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import HTTPConnection

from Core.checkpointer import build_thread_id
from Core.property.redis_properties import active_chat_key
from Core.redis import RedisStore
from Core.subagent_queue import SubagentQueue
from Core.session_fence import (
    SessionBusyError,
    SessionFence,
    SessionFenceUnavailableError,
    acquire_session_fence,
)
from Domain.DTO.AgentDTO import AgentChatTask, ApprovalDecision
from Domain.DTO.SubagentDTO import AgentRunState
from Mapper.ConversationMessageMapper import ConversationDeletedError, ConversationMessageMapper
from Service.AgentManager import AgentManager
from Service.SubagentErrorLog import SubagentErrorLog
from Service.AgentApprovalService import AgentApprovalService


logger = logging.getLogger(__name__)
AgentEvent = dict[str, object]
AgentFailure = Literal["invalid_session", "invalid_question", "invalid_cursor", "run_missing", "run_expired",
                       "busy", "deleted", "approval_pending", "stale_approval", "save_failed",
                       "lock_unavailable", "queue_unavailable"]


class AgentRequestError(Exception):
    """Agent 请求在打开事件流之前遇到的业务错误。"""

    def __init__(self, kind: AgentFailure, detail: str) -> None:
        super().__init__(detail)
        self.kind = kind


class AgentService:
    """为 SSE 和 WebSocket 提供同一套执行和保存流程。"""

    def __init__(
        self,
        *,
        checkpointer: BaseCheckpointSaver,
        session_factory: async_sessionmaker[AsyncSession],
        redis: RedisStore,
        stream_reader: Redis | None = None,
    ) -> None:
        from app.Agents.mainAgentbuilder import build_streaming_agent, model, stream_chat

        self._checkpointer = checkpointer
        self._session_factory = session_factory
        self._redis = redis
        self._stream_chat = stream_chat
        self._streaming_agent = build_streaming_agent(checkpointer)
        errors = SubagentErrorLog(session_factory)
        self.approvals = AgentApprovalService(
            session_factory, redis, SubagentQueue(redis, stream_reader), errors=errors,
        )
        self.agent_manager = AgentManager(
            redis, checkpointer, model, self._subagent_reply, approvals=self.approvals, errors=errors,
        )

    async def _subagent_reply(self, run: AgentRunState, files: dict[str, FileData]) -> UUID:
        """由完成监听器持有主会话租约，追加一条可重放的助手消息。"""
        from app.Agents.mainAgentbuilder import review_subagent

        snapshot = await self._available_snapshot(run.user_id, run.thread_id)
        if snapshot.interrupts or await self._redis.get(active_chat_key(run.thread_id)):
            raise SessionBusyError
        message_id = UUID(run.run_id)
        previous = next((
            message for message in snapshot.values.get("messages", [])
            if isinstance(message, AIMessage) and message.id == run.run_id
        ), None)
        if previous is None:
            content = await review_subagent(run, files)
            if not content:
                raise ValueError("子任务复核未返回正文")
            await self._streaming_agent.aupdate_state(
                {"configurable": {"thread_id": run.thread_id}},
                {"messages": [AIMessage(content=content, id=run.run_id)], "files": files},
            )
        else:
            content = previous.text
        async with self._session_factory() as db:
            async with db.begin():
                await ConversationMessageMapper(db).create(
                    user_id=run.user_id, thread_id=run.thread_id, role=1,
                    content=content, message_id=message_id,
                )
        return message_id

    @asynccontextmanager
    async def open_stream(
        self,
        *,
        user_id: UUID,
        session_id: str,
        request: str | ApprovalDecision,
    ) -> AsyncIterator[AsyncGenerator[AgentEvent, None]]:
        """先加锁并校验状态，再产生事件；事件流退出后释放锁。"""
        try:
            thread_id = build_thread_id(user_id, session_id)
        except (TypeError, ValueError) as error:
            raise AgentRequestError("invalid_session", str(error)) from error

        try:
            # 直接流（审批恢复、WebSocket）在整个 Agent 执行期间持有会话锁。
            async with acquire_session_fence(self._redis, thread_id) as fence:
                with fence.guard():
                    payload = await self._prepare_payload(user_id, thread_id, request)
                events = self._response_events(payload, user_id, session_id, thread_id, fence)
                try:
                    yield events
                finally:
                    with CancelScope(shield=True):
                        await events.aclose()
        except SessionBusyError as error:
            raise AgentRequestError("busy", "This conversation is already running.") from error
        except SessionFenceUnavailableError as error:
            raise AgentRequestError("lock_unavailable", str(error)) from error
        except ConversationDeletedError as error:
            raise AgentRequestError("deleted", "会话不存在") from error

    async def _prepare_payload(
        self,
        user_id: UUID,
        thread_id: str,
        request: str | ApprovalDecision,
    ) -> str | Command:
        snapshot = await self._available_snapshot(user_id, thread_id)
        if isinstance(request, ApprovalDecision):
            # 只允许恢复当前 checkpoint 中仍然待处理的审批。
            if not any(item.id == request.interrupt_id for item in snapshot.interrupts):
                raise AgentRequestError("stale_approval", "This approval is no longer pending for the conversation.")
            return Command(resume={request.interrupt_id: {"type": request.decision}})

        if snapshot.interrupts:
            raise AgentRequestError("approval_pending", "Resolve the pending approval before sending a new message.")
        await self._save_user_message(user_id, thread_id, request)
        return request

    async def _available_snapshot(self, user_id: UUID, thread_id: str):
        await self.ensure_conversation_available(user_id, thread_id)
        return await self._streaming_agent.aget_state({"configurable": {"thread_id": thread_id}})

    async def ensure_conversation_available(self, user_id: UUID, thread_id: str) -> None:
        async with self._session_factory() as db:
            if await ConversationMessageMapper(db).is_thread_deleted(user_id, thread_id):
                raise ConversationDeletedError

    async def _save_user_message(self, user_id: UUID, thread_id: str, question: str) -> UUID:
        try:
            return await self._save_message(user_id, thread_id, role=0, content=question)
        except ConversationDeletedError:
            raise
        except Exception as error:
            logger.exception("用户消息保存失败")
            raise AgentRequestError("save_failed", "保存用户消息失败，暂时无法处理请求。") from error

    async def prepare_queued_question(self, user_id: UUID, thread_id: str, question: str) -> UUID:
        """核对会话状态并提交用户问题，由调用方持有会话锁。"""
        snapshot = await self._available_snapshot(user_id, thread_id)
        if snapshot.interrupts:
            raise AgentRequestError("approval_pending", "Resolve the pending approval before sending a new message.")
        return await self._save_user_message(user_id, thread_id, question)

    async def run_queued_question(self, task: AgentChatTask, fence: SessionFence) -> AsyncGenerator[AgentEvent, None]:
        """消费者复用 Agent 输出与回复保存流程，用户问题此前已提交。"""
        with fence.guard():
            snapshot = await self._available_snapshot(task.user_id, task.thread_id)
            if snapshot.interrupts:
                raise AgentRequestError("approval_pending", "会话有待处理的审批，请先完成审批。")
        async with aclosing(self._response_events(
            task.question, task.user_id, task.session_id, task.thread_id, fence,
        )) as events:
            async for event in events:
                yield event

    async def _save_message(
        self,
        user_id: UUID,
        thread_id: str,
        *,
        role: Literal[0, 1],
        content: str,
    ) -> UUID:
        async with self._session_factory() as db:
            async with db.begin():
                message = await ConversationMessageMapper(db).create(
                    user_id=user_id, role=role, thread_id=thread_id, content=content,
                )
                return message.id

    async def _response_events(
        self,
        payload: str | Command,
        user_id: UUID,
        session_id: str,
        thread_id: str,
        fence: SessionFence,
    ) -> AsyncGenerator[AgentEvent, None]:
        # 用户消息已保存；这里将 Agent 生成的事件逐个向调用方转发。
        events = self._stream_chat(
            payload,
            thread_id=thread_id,
            user_id=str(user_id),
            session_id=session_id,
            checkpointer=self._checkpointer,
            plain_text=True,
            agent_manager=self.agent_manager,
        )
        try:
            while True:
                #TODO 代理价的分布式锁
                # guard 不重新加锁；若续期失败，尽力中止本次事件读取或回复保存。
                with fence.guard():
                    item = await anext(events, None)
                    if item is not None and item.get("type") == "done":
                        # 先保存 checkpoint 的完整回答，再把 done 交给前端。
                        item = await self._save_final_reply(user_id, thread_id, item)
                if item is None:
                    return
                yield item
                if item.get("type") in {"done", "interrupt", "error"}:
                    # 中断时等待后续审批请求，当前生成器在此结束。
                    return
        except SessionFenceUnavailableError as error:
            yield {"type": "error", "data": {"message": str(error)}}
        finally:
            with CancelScope(shield=True):
                await events.aclose()

    async def _save_final_reply(self, user_id: UUID, thread_id: str, done: AgentEvent) -> AgentEvent:
        try:
            answer_text = await self._latest_completed_ai_content(thread_id)
            if answer_text is not None:
                await self._save_message(user_id, thread_id, role=1, content=answer_text)
            else:
                logger.warning("Agent 已完成，但 checkpoint 中没有可保存的最终回复：%s", thread_id)
        except ConversationDeletedError:
            return {"type": "error", "data": {"message": "会话已删除，回答未保存。"}}
        except Exception:
            logger.exception("Agent 已完成，但最终回复写入失败")
            return {"type": "error", "data": {"message": "回答已生成，但保存对话记录失败。"}}
        return done

    async def _latest_completed_ai_content(self, thread_id: str) -> str | None:
        """从完整的 checkpoint 提取最终助手回复，保留原有多模态格式。"""
        snapshot = await self._streaming_agent.aget_state({"configurable": {"thread_id": thread_id}})
        values = getattr(snapshot, "values", None)
        messages = values.get("messages") if isinstance(values, dict) else None
        if not isinstance(messages, (list, tuple)):
            return None

        for message in reversed(messages):
            if not isinstance(message, AIMessage) or message.tool_calls:
                continue

            text_parts: list[str] = []
            other_blocks: list[dict[str, object]] = []
            for block in message.content_blocks:
                if block.get("type") == "text":
                    text = block.get("text")
                    if isinstance(text, str):
                        text_parts.append(text)
                elif isinstance(block, dict):
                    other_blocks.append(block)

            answer_text = "".join(text_parts)
            if other_blocks:
                blocks: list[dict[str, object]] = []
                if answer_text:
                    blocks.append({"type": "text", "text": answer_text})
                blocks.extend(other_blocks)
                return json.dumps(
                    {"version": 1, "type": "multimodal", "blocks": blocks},
                    ensure_ascii=False,
                )
            return answer_text if answer_text.strip() else None

        return None


def get_agent_service(connection: HTTPConnection) -> AgentService:
    """取得应用生命周期里共享的服务实例。"""
    return connection.app.state.agent_service


AgentServiceDep = Annotated[AgentService, Depends(get_agent_service)]
