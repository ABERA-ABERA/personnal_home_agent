import json
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from typing import Literal
from uuid import UUID

from anyio import CancelScope
from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage
from langgraph.types import Command
from pydantic import BaseModel
from starlette.types import Send

from Controller.userCtroller import router as user_router
from Controller.conversationController import router as conversation_router
from Core.checkpointer import build_thread_id, postgres_checkpointer_lifespan
from Core.postgresql import postgresql_lifespan
from Core.redis import redis_lifespan
from Core.security import CurrentUser, WebSocketCurrentUser
from Mapper.ConversationMessageMapper import ConversationMessageMapper


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """启动数据库、Redis 和 PostgreSQL checkpointer，并创建使用该 saver 的 Agent。"""
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(postgresql_lifespan(app))
        await stack.enter_async_context(redis_lifespan(app))
        await stack.enter_async_context(postgres_checkpointer_lifespan(app))

        from app.mainAgentbuilder import build_streaming_agent

        app.state.streaming_agent = build_streaming_agent(app.state.agent_checkpointer)
        yield


app = FastAPI(lifespan=lifespan)
app.include_router(user_router)
app.include_router(conversation_router)
active_streams: set[str] = set()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
async def root():
    return {"message": "Hello World"}


def _claim_stream(thread_id: str) -> None:
    """阻止同一用户会话在本进程内同时运行多个 Agent 请求。"""
    if thread_id in active_streams:
        raise HTTPException(409, detail="This conversation is already running.")
    active_streams.add(thread_id)


def _user_thread_id(current_user: dict, session_id: str) -> str:
    """从已验证用户和客户端会话 ID 生成隔离后的 LangGraph thread_id。"""
    try:
        return build_thread_id(current_user["user_id"], session_id)
    except (KeyError, ValueError) as error:
        raise HTTPException(422, detail=str(error)) from error


async def _save_conversation_message(
    request: Request | WebSocket,
    *,
    current_user: dict,
    role: Literal[0, 1],
    thread_id: str,
    content: str,
) -> None:
    """用独立事务写入一条消息，确保用户输入先于 Agent 执行提交。"""
    user_id = current_user["user_id"]
    if not isinstance(user_id, UUID):
        user_id = UUID(str(user_id))

    session_factory = request.app.state.db_sessionmaker
    async with session_factory() as db:
        async with db.begin():
            await ConversationMessageMapper(db).create(
                user_id=user_id,
                role=role,
                thread_id=thread_id,
                content=content,
            )


async def _save_final_reply_on_completion(
    events: AsyncGenerator[dict[str, object], None],
    *,
    request: Request | WebSocket,
    current_user: dict,
    thread_id: str,
) -> AsyncIterator[dict[str, object]]:
    """Agent 正常完成时保存回复，退出时关闭上游事件流。"""
    async with aclosing(events):
        async for item in events:
            event_type = item.get("type")
            if event_type == "done":
                try:
                    answer_text = await _latest_completed_ai_content(request, thread_id)
                    if answer_text is not None:
                        await _save_conversation_message(
                            request,
                            current_user=current_user,
                            role=1,
                            thread_id=thread_id,
                            content=answer_text,
                        )
                    else:
                        logger.warning("Agent 已完成，但 checkpoint 中没有可保存的最终 AI 回复：%s", thread_id)
                except Exception:
                    logger.exception("Agent 已完成，但最终回复写入 ConversationMessage 失败")
                    yield {
                        "type": "error",
                        "data": {"message": "回答已生成，但保存对话记录失败。"},
                    }
                    return

            yield item


async def _latest_completed_ai_content(request: Request | WebSocket, thread_id: str) -> str | None:
    """从持久化的完整会话状态中提取最后一条已完成的助手回复。"""
    snapshot = await request.app.state.streaming_agent.aget_state(
        {"configurable": {"thread_id": thread_id}}
    )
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


class _ChatStreamingResponse(StreamingResponse):
    """客户端断开时立即关闭响应生成器，清理会话锁和上游追踪。"""

    body_iterator: AsyncGenerator[str, None]

    async def stream_response(self, send: Send) -> None:
        try:
            await super().stream_response(send)
        finally:
            # 发送阶段也可能被 ASGI 取消，保护生成器的清理流程。
            with CancelScope(shield=True):
                await self.body_iterator.aclose()


def chat_events(
    payload: str | Command,
    *,
    request: Request,
    current_user: dict,
    session_id: str,
    thread_id: str,
) -> StreamingResponse:
    """将 Agent 事件编码为 SSE，并在流关闭时释放会话并发锁。"""
    from app.mainAgentbuilder import stream_chat

    async def frames() -> AsyncGenerator[str, None]:
        try:
            async with aclosing(
                _save_final_reply_on_completion(
                    stream_chat(
                        payload,
                        thread_id=thread_id,
                        user_id=str(current_user["user_id"]),
                        session_id=session_id,
                        checkpointer=request.app.state.agent_checkpointer,
                        plain_text=True,
                    ),
                    request=request,
                    current_user=current_user,
                    thread_id=thread_id,
                )
            ) as events:
                async for item in events:
                    data = json.dumps(item["data"], ensure_ascii=False)
                    yield f'event: {item["type"]}\ndata: {data}\n\n'
        finally:
            active_streams.discard(thread_id)

    return _ChatStreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@app.get(
    "/chat/stream/{streamid}",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def chat_sse(
    streamid: str,
    question: str,
    request: Request,
    current_user: CurrentUser,
) -> StreamingResponse:
    thread_id = _user_thread_id(current_user, streamid)
    _claim_stream(thread_id)
    try:
        snapshot = await request.app.state.streaming_agent.aget_state(
            {"configurable": {"thread_id": thread_id}}
        )
        if snapshot.interrupts:
            raise HTTPException(409, detail="Resolve the pending approval before sending a new message.")
        # 先提交用户输入，再把流响应交给 Agent 执行。
        await _save_conversation_message(
            request,
            current_user=current_user,
            role=0,
            thread_id=thread_id,
            content=question,
        )
        return chat_events(
            question,
            request=request,
            current_user=current_user,
            session_id=streamid,
            thread_id=thread_id,
        )
    except BaseException:
        active_streams.discard(thread_id)
        raise


class ApprovalDecision(BaseModel):
    interrupt_id: str
    decision: Literal["approve", "reject"]


@app.post(
    "/chat/stream/{streamid}/resume",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def chat_sse_resume(
    streamid: str,
    approval: ApprovalDecision,
    request: Request,
    current_user: CurrentUser,
) -> StreamingResponse:
    thread_id = _user_thread_id(current_user, streamid)
    _claim_stream(thread_id)
    try:
        snapshot = await request.app.state.streaming_agent.aget_state(
            {"configurable": {"thread_id": thread_id}}
        )
        if not any(item.id == approval.interrupt_id for item in snapshot.interrupts):
            raise HTTPException(409, detail="This approval is no longer pending for the conversation.")

        # per_call middleware expects one decision per interrupt ID, not a decisions list.
        return chat_events(
            Command(resume={approval.interrupt_id: {"type": approval.decision}}),
            request=request,
            current_user=current_user,
            session_id=streamid,
            thread_id=thread_id,
        )
    except BaseException:
        active_streams.discard(thread_id)
        raise


@app.websocket("/ws/chat")
async def chat_ws(websocket: WebSocket, current_user: WebSocketCurrentUser):
    from app.mainAgentbuilder import stream_chat

    await websocket.accept()
    message = await websocket.receive_json()
    session_id = message.get("session_id") if isinstance(message, dict) else None
    question = message.get("question") if isinstance(message, dict) else None
    try:
        thread_id = build_thread_id(current_user["user_id"], session_id)
    except (KeyError, TypeError, ValueError) as error:
        await websocket.send_json({"type": "error", "data": {"message": str(error)}})
        await websocket.close(code=1008)
        return
    if not isinstance(question, str) or not question.strip():
        await websocket.send_json({"type": "error", "data": {"message": "question 不能为空"}})
        await websocket.close(code=1008)
        return

    try:
        _claim_stream(thread_id)
    except HTTPException as error:
        await websocket.send_json({"type": "error", "data": {"message": error.detail}})
        await websocket.close(code=4409)
        return

    try:
        snapshot = await websocket.app.state.streaming_agent.aget_state(
            {"configurable": {"thread_id": thread_id}}
        )
        if snapshot.interrupts:
            await websocket.send_json(
                {"type": "error", "data": {"message": "该会话有待处理的工具审批，请使用 SSE resume 接口。"}}
            )
            await websocket.close(code=4409)
            return

        # WebSocket 与 SSE 共用同一张会话表，用户消息也先独立提交。
        try:
            await _save_conversation_message(
                websocket,
                current_user=current_user,
                role=0,
                thread_id=thread_id,
                content=question,
            )
        except Exception:
            logger.exception("WebSocket 用户输入写入 ConversationMessage 失败")
            await websocket.send_json(
                {"type": "error", "data": {"message": "保存用户消息失败，暂时无法处理请求。"}}
            )
            await websocket.close(code=1011)
            return

        async with aclosing(
            _save_final_reply_on_completion(
                stream_chat(
                    question,
                    thread_id=thread_id,
                    user_id=str(current_user["user_id"]),
                    session_id=session_id,
                    checkpointer=websocket.app.state.agent_checkpointer,
                    plain_text=True,
                ),
                request=websocket,
                current_user=current_user,
                thread_id=thread_id,
            )
        ) as events:
            async for item in events:
                await websocket.send_json(item)
    finally:
        active_streams.discard(thread_id)


@app.get("/hello/{name}")
async def say_hello(name: str):
    return {"message": f"Hello {name}"}
