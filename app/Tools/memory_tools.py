"""LangChain tools for the PostgreSQL long-term memory store."""

import os
from collections.abc import Callable
from functools import cache
from pathlib import Path
from threading import Lock
from typing import Annotated, TypeVar
from uuid import UUID

from langchain.tools import ToolRuntime, tool
from langchain_core.embeddings import Embeddings
from langchain_core.tools import ToolException
from langchain_openai import OpenAIEmbeddings
from openai import OpenAIError
from psycopg import Error as PostgresError
from pydantic import Field

from app.Tools.local_embeddings import LocalBgeEmbeddings, LocalEmbeddingError
from app.Tools.postgreSqlOperation import Memory, PostgresMemoryStore, SearchMode
from app.request_context import AgentContext


_store_lock = Lock()
_Result = TypeVar("_Result")


def _make_embeddings() -> tuple[Embeddings, int]:
    configured_dimensions = os.getenv("MEMORY_EMBEDDING_DIMENSIONS") or os.getenv("EMBEDDING_DIMENSIONS")
    backend = os.getenv("MEMORY_EMBEDDING_BACKEND", "openai").strip().lower()
    if backend == "local":
        project_root = Path(__file__).resolve().parents[2]
        directory = project_root / os.getenv("MEMORY_EMBEDDING_MODEL_DIR", ".venv/memory-test-model")
        local = LocalBgeEmbeddings(directory)
        dimensions = local.dimensions
        if configured_dimensions and int(configured_dimensions) != dimensions:
            raise ToolException(
                f"当前长期记忆模型输出 {dimensions} 维，但配置为 {configured_dimensions} 维。"
                "请核对 PostgreSQL 已存向量的维度，再设置 MEMORY_EMBEDDING_DIMENSIONS。"
            )
        return local, dimensions
    if backend != "openai":
        raise ToolException("MEMORY_EMBEDDING_BACKEND 必须是 local 或 openai。")

    model = os.getenv("EMBEDDING_MODEL")
    base_url = os.getenv("EMBEDDING_BASE_URL") or os.getenv("LLM_BASE_URL")
    api_key = os.getenv("EMBEDDING_API_KEY") or os.getenv("LLM_API_KEY")
    if not (model and base_url and api_key):
        raise ToolException("长期记忆的 Embedding 模型、服务地址或密钥未配置。")

    embeddings = OpenAIEmbeddings(
        model=model,
        base_url=base_url,
        api_key=api_key,
        check_embedding_ctx_length=False,
    )
    dimensions = (
        int(configured_dimensions)
        if configured_dimensions
        else len(embeddings.embed_query("embedding dimensions probe"))
    )
    return embeddings, dimensions


@cache
def _get_store() -> PostgresMemoryStore:
    dsn = os.getenv("MEMORY_DATABASE_URL")
    if not dsn:
        raise ToolException("长期记忆数据库未配置，请设置 MEMORY_DATABASE_URL。")

    embeddings, dimensions = _make_embeddings()
    store = PostgresMemoryStore(dsn, embeddings, dimensions)
    store.setup()
    return store


def _run(
    runtime: ToolRuntime[AgentContext],
    operation: Callable[[PostgresMemoryStore, str, str], _Result],
) -> _Result:
    context = runtime.context
    if context is None or not context.user_id:
        raise ToolException("当前请求没有配置长期记忆用户。")

    try:
        # Setup is lazy and serialized so concurrent first calls share one store.
        with _store_lock:
            store = _get_store()
        return operation(store, context.user_id, context.thread_id)
    except PostgresError as error:
        raise ToolException("长期记忆数据库操作失败，请检查连接、权限或表配置。") from error
    except OpenAIError as error:
        raise ToolException("长期记忆的 Embedding 调用失败，请检查模型服务配置。") from error
    except LocalEmbeddingError as error:
        raise ToolException(str(error)) from error
    except ValueError as error:
        raise ToolException("长期记忆参数或向量维度不符合配置。") from error


def _memory_payload(memory: Memory) -> dict[str, object]:
    return {
        "id": str(memory.id),
        "session_id": memory.session_id,
        "content": memory.content,
        "importance": memory.importance,
        "created_at": memory.created_at.isoformat(),
        "updated_at": memory.updated_at.isoformat(),
    }


@tool
def save_memory(
    runtime: ToolRuntime[AgentContext],
    content: Annotated[str, Field(min_length=1, description="明确且长期有用的用户偏好或事实")],
    importance: Annotated[float, Field(ge=0, le=1, description="重要程度，0 到 1，默认 0.5")] = 0.5,
    memory_id: Annotated[UUID | None, Field(description="更新当前会话已有记忆时填写；新增时省略")] = None,
) -> dict[str, object]:
    """在当前会话保存用户明确表达的长期偏好或稳定事实。返回保存后的记忆及 ID。"""
    # TODO:当下没有配置用户ID，先写死
    memory = _run(
        runtime,
        lambda store, user, session: store.save(
            user, session, content, importance=importance, memory_id=memory_id
        ),
    )
    return _memory_payload(memory)


@tool
def get_memory(
    runtime: ToolRuntime[AgentContext],
    memory_id: Annotated[UUID, Field(description="由保存、列表或搜索工具返回的记忆 ID")],
) -> dict[str, object]:
    """按 ID 读取当前用户的一条长期记忆。"""
    #TODO:当下没有配置用户ID，先写死
    memory = _run(runtime, lambda store, user, _session: store.get(user, memory_id))
    return {"memory": _memory_payload(memory) if memory is not None else None}


@tool
def list_memories(
    runtime: ToolRuntime[AgentContext],
    limit: Annotated[int, Field(ge=1, le=50, description="最多返回多少条最近更新的记忆")] = 20,
    current_session_only: Annotated[bool, Field(description="为 true 时仅返回当前会话的记忆")] = False,
) -> dict[str, object]:
    """查看当前用户最近更新的长期记忆，可限定当前会话。"""
    #TODO:当下没有配置用户ID，先写死
    memories = _run(
        runtime,
        lambda store, user, session: store.list_memories(
            user, session_id=session if current_session_only else None, limit=limit
        ),
    )
    return {"memories": [_memory_payload(memory) for memory in memories]}


@tool
def search_memory(
    runtime: ToolRuntime[AgentContext],
    query: Annotated[str, Field(min_length=1, description="要回忆的问题、用户偏好主题或精确关键词")],
    mode: Annotated[SearchMode, Field(description="hybrid 混合检索，semantic 语义检索，bm25 关键词检索")] = "hybrid",
    limit: Annotated[int, Field(ge=1, le=20, description="最多返回多少条相关记忆")] = 5,
    current_session_only: Annotated[bool, Field(description="为 true 时只检索当前会话")] = False,
) -> dict[str, object]:
    """按相关度搜索当前用户的长期记忆。混合模式使用 RRF 融合语义与 BM25 排名。"""
    #TODO:当下没有配置用户ID，先写死
    hits = _run(
        runtime,
        lambda store, user, session: store.search(
            user, query, session_id=session if current_session_only else None, mode=mode, limit=limit
        ),
    )
    return {
        "hits": [
            {
                "memory": _memory_payload(hit.memory),
                "score": hit.score,
                "semantic_score": hit.semantic_score,
                "bm25_score": hit.bm25_score,
                "rerank_score": hit.rerank_score,
            }
            for hit in hits
        ]
    }


memory_tools = [save_memory, get_memory, list_memories, search_memory]
for memory_tool in memory_tools:
    memory_tool.handle_tool_error = True
