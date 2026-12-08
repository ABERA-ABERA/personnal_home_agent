import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import aclosing
from time import perf_counter

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from langchain.tools import tool
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolCall, ToolMessage, message_chunk_to_message
from langsmith import traceable
from tavily import TavilyClient, TavilyError
from app.Tools.Mytools import web_search
from app.Tools.Mytools import compute
from pydantic import BaseModel
from langchain.agents import create_agent
from deepagents.backends import StateBackend
from deepagents.middleware import FilesystemMiddleware
from langchain_core.utils.uuid import uuid7
from langgraph.checkpoint.memory import InMemorySaver
from deepagents.backends import StateBackend
from deepagents.middleware import FilesystemMiddleware
from app.Tools.Mytools import shell
from app.Tools.memory_tools import memory_tools
from app.request_context import AgentContext, request_id

load_dotenv()
model = init_chat_model(
    model=os.getenv("LLM_MODEL"),
    model_provider="openai",
    base_url=os.getenv("LLM_BASE_URL"),
    api_key=os.getenv("LLM_API_KEY"),
    
)


# @tool
# async def web_search(query: str) -> list[dict[str, object]]:
#     """use this tool to search the web for information."""
#     client = TavilyClient(os.getenv("TAVILY_API_KEY"))
#     response = client.search(
#         query=query,
#         search_depth="advanced",
#         include_favicon=True,
#         include_usage=True,
#     )
#     return response["results"]


basic_tools = [web_search, compute, shell]
tools = [*basic_tools, *memory_tools]
tools_by_name = {registered_tool.name: registered_tool for registered_tool in basic_tools}
model_with_tools = model.bind_tools(basic_tools, parallel_tool_calls=True)

class Answer(BaseModel):
    summary: str
    confidence: float

def _build_agent(response_format: type[Answer] | None):
    return create_agent(
        model=model,
        tools=tools,
        system_prompt=(
            "你是一个智能助手，能够回答用户的问题，并在必要时调用工具来获取信息或进行计算。"
            "当用户要求记住长期偏好时，使用记忆写入工具；当问题依赖过往偏好时，使用记忆检索工具。"
        ),
        middleware=[FilesystemMiddleware(backend=StateBackend())],
        response_format=response_format,
        checkpointer=InMemorySaver(),
        context_schema=AgentContext,
    )


agent = _build_agent(Answer)
streaming_agent = _build_agent(None)

async def _invoke_tool(index: int, call: ToolCall) -> tuple[int, ToolMessage, float]:
    started_at = perf_counter()
    result = await tools_by_name[call["name"]].ainvoke(call)
    duration_ms = round((perf_counter() - started_at) * 1000, 2)
    return index, result, duration_ms

@traceable(name="chat_sse")
async def _stream_chat_agent(
    question: str, *, plain_text: bool
) -> AsyncIterator[dict[str, object]]:
    pending_tools: dict[str, str] = {}
    thread_id = request_id.get() or str(uuid7())
    has_text = False
    chat_agent = streaming_agent if plain_text else agent
    
    stream = chat_agent.astream(
        {"messages": [HumanMessage(content=question)]},
        config={"configurable": {"thread_id": thread_id}},
        stream_mode=["messages", "updates"],
        version="v2",
        context=AgentContext(
            thread_id=thread_id,
            trace_id=thread_id,
            user_id=os.getenv("MEMORY_USER_ID"),
        ),
    )
    async with aclosing(stream) as parts:
        async for part in parts:
            if part["type"] == "messages":
                message, _metadata = part["data"]
                if isinstance(message, AIMessage):
                    for block in message.content_blocks:
                        if block["type"] == "text" and block["text"]:
                            has_text = True
                            yield {"type": "text_delta", "data": {"delta": block["text"]}}
                continue

            for update in part["data"].values():
                if not isinstance(update, dict):
                    continue
                for message in update.get("messages", []):
                    if isinstance(message, AIMessage) and "structured_response" not in update:
                        for call in message.tool_calls:
                            if call_id := call["id"]:
                                pending_tools[call_id] = call["name"]
                                yield {"type": "tool_start", "data": {"id": call_id, "name": call["name"]}}
                        if message.tool_calls:
                            has_text = False
                    elif isinstance(message, ToolMessage) and message.tool_call_id in pending_tools:
                        call_id = message.tool_call_id
                        name = pending_tools.pop(call_id)
                        yield {"type": "tool_end", "data": {"id": call_id, "name": name}}

                answer = update.get("structured_response")
                if isinstance(answer, Answer) and not has_text:
                    has_text = True
                    yield {"type": "text_delta", "data": {"delta": answer.summary}}

@traceable(name="chat_sse")
async def _stream_chat(question: str) -> AsyncIterator[dict[str, object]]:
    messages: list[BaseMessage] = [HumanMessage(content=question)]
    max_rounds = 10
    for _ in range(max_rounds):
            merge = None
            yield {"type": "model_call_start", "data": {"delta": f"正在处理问题: {question}"}}
            async for chunk in model_with_tools.astream(messages):
                merge = chunk if merge is None else merge + chunk
                for block in chunk.content_blocks:
                    if block["type"] == "text":
                        yield {"type": "text_delta", "data": {"delta": block["text"]}}
            yield {"type": "model_call_end", "data": {"delta": f"已思考完毕"}}
            if merge is None:
                raise RuntimeError("模型没有返回消息")
            if merge.invalid_tool_calls:
                raise ValueError(f"工具调用参数无法解析: {merge.invalid_tool_calls}")
            if not merge.tool_calls:
                return
            messages.append(message_chunk_to_message(merge))
            calls = merge.tool_calls
            for call in calls:
                if call["name"] not in tools_by_name:
                    raise ValueError(f"未找到名称为 '{call['name']}' 的工具")
        
            tasks = []
            tool_results: dict[int, ToolMessage] = {}
            try:
                for index, call in enumerate(calls):
                    tasks.append(asyncio.create_task(_invoke_tool(index, call)))
                    yield {"type": "tool_start", "data": {"id": call["id"], "name": call["name"]}}
        
                for completed in asyncio.as_completed(tasks):
                    index, result, duration_ms = await completed
                    tool_results[index] = result
                    call = calls[index]
                    yield {
                        "type": "tool_end",
                        "data": {"id": call["id"], "name": call["name"], "duration_ms": duration_ms},
                    }
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

            messages.extend(tool_results[index] for index in range(len(calls)))
    # async for chunk in model.astream(messages):
    #     for block in chunk.content_blocks:
    #         if block["type"] == "text":
    #             yield {"type": "text_delta", "data": {"delta": block["text"]}}
    

async def stream_chat(
    question: str, *, plain_text: bool = False
) -> AsyncIterator[dict[str, object]]:
    try:
        async with aclosing(_stream_chat_agent(question, plain_text=plain_text)) as events:
            async for event in events:
                yield event
    except TavilyError:
        yield {
            "type": "error",
            "data": {"message": "Tavily 搜索失败，请检查网络连接或 Tavily 配置后重试。"},
        }
        return
    yield {"type": "done", "data": {}}
    


async def main() -> None:
    async for event in stream_chat("今天英伟达5090ti价格多少?"):
        print(event)


if __name__ == "__main__":
    asyncio.run(main())

