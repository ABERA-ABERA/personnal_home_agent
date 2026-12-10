"""Agent 的 SSE 和 WebSocket 接口。"""

import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from typing import Annotated

from anyio import CancelScope
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from Core.security import CurrentUser, WebSocketCurrentUser
from Domain.DTO.AgentDTO import ApprovalDecision
from Service.AgentChatQueue import AgentChatQueue
from Service.AgentService import AgentEvent, AgentRequestError, AgentServiceDep


router = APIRouter(tags=["Agent"])
_SSE_RESPONSES = {200: {"content": {"text/event-stream": {}}}}
_SSE_HEADERS = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}
_ERROR_CODES = {
    "invalid_session": (422, 1008),
    "invalid_question": (422, 1008),
    "invalid_cursor": (422, 1008),
    "run_missing": (404, 4404),
    "run_expired": (410, 4404),
    "busy": (409, 4409),
    "deleted": (404, 4404),
    "approval_pending": (409, 4409),
    "stale_approval": (409, 4409),
    "save_failed": (500, 1011),
    "lock_unavailable": (503, 1013),
    "queue_unavailable": (503, 1013),
}


async def _sse_frames(events: AsyncIterator[AgentEvent | None]) -> AsyncGenerator[str, None]:
    async for event in events:
        if event is None:
            yield ": keepalive\n\n"
            continue
        data = json.dumps(event["data"], ensure_ascii=False)
        event_id = f'id: {event["id"]}\n' if "id" in event else ""
        yield f'{event_id}event: {event["type"]}\ndata: {data}\n\n'


class _AgentStreamingResponse(StreamingResponse):
    """响应退出时关闭事件流及其 Redis 会话租约。"""

    def __init__(self, frames: AsyncGenerator[str, None], resources: AsyncExitStack) -> None:
        super().__init__(
            frames,
            media_type="text/event-stream",
            headers=_SSE_HEADERS,
        )
        self._frames = frames
        self._resources = resources

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with CancelScope(shield=True):
                try:
                    await self._frames.aclose()
                finally:
                    await self._resources.aclose()


async def _open_sse(
    stream: AbstractAsyncContextManager[AsyncGenerator[AgentEvent, None]],
) -> StreamingResponse:
    """在响应头发送前完成校验，随后把流的所有权交给响应对象。"""
    async with AsyncExitStack() as resources:
        try:
            events = await resources.enter_async_context(stream)
        except AgentRequestError as error:
            raise HTTPException(_ERROR_CODES[error.kind][0], detail=str(error)) from error
        return _AgentStreamingResponse(_sse_frames(events), resources.pop_all())


def get_agent_chat_queue(request: Request) -> AgentChatQueue:
    return request.app.state.agent_chat_queue


@router.get("/chat/stream/{streamid}", response_class=StreamingResponse, responses=_SSE_RESPONSES)
async def chat_sse(
    streamid: str,
    current_user: CurrentUser,
    queue: Annotated[AgentChatQueue, Depends(get_agent_chat_queue)],
    question: str | None = None,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
    last_run: Annotated[str | None, Query(alias="lastRun")] = None,
) -> StreamingResponse:
    try:
        resume_cursor = last_event_id or last_run
        if resume_cursor:
            task_id, cursor = await queue.resume(current_user["user_id"], streamid, resume_cursor)
        else:
            task_id = await queue.submit(current_user["user_id"], streamid, question or "")
            cursor = "0-0"
    except AgentRequestError as error:
        raise HTTPException(_ERROR_CODES[error.kind][0], detail=str(error)) from error
    return StreamingResponse(
        _sse_frames(queue.read_events(task_id, cursor)), media_type="text/event-stream", headers=_SSE_HEADERS,
    )


@router.post("/chat/stream/{streamid}/resume", response_class=StreamingResponse, responses=_SSE_RESPONSES)
async def chat_sse_resume(
    streamid: str,
    approval: ApprovalDecision,
    current_user: CurrentUser,
    agent_service: AgentServiceDep,
) -> StreamingResponse:
    return await _open_sse(agent_service.open_stream(
        user_id=current_user["user_id"], session_id=streamid, request=approval,
    ))


@router.websocket("/ws/chat")
async def chat_ws(websocket: WebSocket, current_user: WebSocketCurrentUser, agent_service: AgentServiceDep):
    await websocket.accept()
    try:
        message = await websocket.receive_json()
        session_id = message.get("session_id") if isinstance(message, dict) else None
        question = message.get("question") if isinstance(message, dict) else None
        if not isinstance(question, str) or not question.strip():
            await websocket.send_json({"type": "error", "data": {"message": "question 不能为空"}})
            await websocket.close(code=1008)
            return

        async with agent_service.open_stream(
            user_id=current_user["user_id"], session_id=session_id, request=question,
        ) as events:
            async for event in events:
                await websocket.send_json(event)
    except AgentRequestError as error:
        detail = (
            "该会话有待处理的工具审批，请使用 SSE resume 接口。"
            if error.kind == "approval_pending"
            else str(error)
        )
        await websocket.send_json({"type": "error", "data": {"message": detail}})
        await websocket.close(code=_ERROR_CODES[error.kind][1])
    except WebSocketDisconnect:
        return
