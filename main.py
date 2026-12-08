import json
from collections.abc import AsyncIterator
from contextlib import aclosing

from fastapi import Depends, FastAPI
from fastapi.responses import StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi import WebSocket

from app.request_context import request_id
app = FastAPI()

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

async def set_stream_context(streamid: str) -> AsyncIterator[None]:
    token = request_id.set(streamid)
    try:
        yield
    finally:
        request_id.reset(token)


@app.get(
    "/chat/stream/{streamid}",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
    dependencies=[Depends(set_stream_context)],
)
async def chat_sse(question: str) -> StreamingResponse:
    from app.mainAgentbuilder import stream_chat

    async def frames() -> AsyncIterator[str]:
        async with aclosing(stream_chat(question, plain_text=True)) as events:
            async for item in events:
                data = json.dumps(item["data"], ensure_ascii=False)
                yield f'event: {item["type"]}\ndata: {data}\n\n'

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )

@app.websocket("/ws/chat")
async def chat_ws(websocket: WebSocket):
    from app.mainAgentbuilder import stream_chat

    await websocket.accept()
    request = await websocket.receive_json()
    async with aclosing(stream_chat(request["question"])) as events:
        async for item in events:
            await websocket.send_json(item)

@app.get("/hello/{name}")
async def say_hello(name: str):
    return {"message": f"Hello {name}"}
