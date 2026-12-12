import os
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from Controller.agentController import router as agent_router
from Controller.agentApprovalController import router as approval_router
from Controller.conversationController import router as conversation_router
from Controller.userCtroller import router as user_router
from Core.checkpointer import postgres_checkpointer_lifespan
from Core.config import get_settings
from Core.postgresql import postgresql_lifespan
from Core.RabbitMQ import AgentTaskBroker
from Core.redis import redis_lifespan
from Service.AgentChatQueue import AgentChatQueue
from Service.AgentService import AgentService


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(postgresql_lifespan(app))
        await stack.enter_async_context(redis_lifespan(app))
        await stack.enter_async_context(postgres_checkpointer_lifespan(app))

        app.state.agent_service = AgentService(
            checkpointer=app.state.agent_checkpointer,
            session_factory=app.state.db_sessionmaker,
            redis=app.state.redis_store,
            stream_reader=app.state.redis_stream_reader,
        )
        await stack.enter_async_context(app.state.agent_service.agent_manager.listen())
        broker = AgentTaskBroker(os.getenv("RABBITMQ_URL") or get_settings().rabbitmq.url)
        app.state.agent_chat_queue = AgentChatQueue(
            app.state.agent_service, app.state.redis_store, broker.publish,
            stream_reader=app.state.redis_stream_reader,
        )
        await stack.enter_async_context(broker.listen(app.state.agent_chat_queue.consume))
        yield


app = FastAPI(lifespan=lifespan)
app.include_router(user_router)
app.include_router(conversation_router)
app.include_router(agent_router)
app.include_router(approval_router)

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


@app.get("/hello/{name}")
async def say_hello(name: str):
    return {"message": f"Hello {name}"}
