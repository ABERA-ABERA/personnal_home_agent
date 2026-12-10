"""Qdrant-backed, user-scoped long-term memory.

The collection payload mirrors the PostgreSQL memory fields:
``id``, ``user_id``, ``session_id``, ``content``, ``importance``,
``created_at`` and ``updated_at``. Vectors are 1024-dimensional cosine
embeddings from the configured OpenAI-compatible embedding endpoint.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import cache
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from langchain_core.embeddings import Embeddings
from qdrant_client import QdrantClient, models


VECTOR_DIMENSIONS = 1024
DEFAULT_COLLECTION = "agent_long_term_memory"
_PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class QdrantMemory:
    """A memory record stored in Qdrant's point payload."""

    id: UUID
    user_id: str
    session_id: str
    content: str
    importance: float
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class QdrantMemoryHit:
    """A memory returned by semantic search and its cosine similarity."""

    memory: QdrantMemory
    score: float


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _to_datetime(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        result = value
    else:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return result if result.tzinfo is not None else result.replace(tzinfo=timezone.utc)


def _point_id(user_id: str, memory_id: UUID) -> UUID:
    """Keep the PostgreSQL (user_id, id) composite-key behavior in Qdrant."""
    return uuid5(NAMESPACE_URL, f"agent-long-term-memory:{user_id}:{memory_id}")


def _memory_from_payload(payload: dict[str, Any]) -> QdrantMemory:
    return QdrantMemory(
        id=UUID(str(payload["id"])),
        user_id=str(payload["user_id"]),
        session_id=str(payload["session_id"]),
        content=str(payload["content"]),
        importance=float(payload["importance"]),
        created_at=_to_datetime(payload["created_at"]),
        updated_at=_to_datetime(payload["updated_at"]),
    )


def _make_embeddings() -> Embeddings:
    """Read the Aliyun-compatible embedding settings without exposing the key."""
    from dotenv import load_dotenv
    from langchain_openai import OpenAIEmbeddings

    load_dotenv(_PROJECT_ROOT / ".env")
    api_key = (
        os.getenv("LLM_Embedding_APIKEY")
        or os.getenv("LLM_EMBEDDING_APIKEY")
        or os.getenv("EMBEDDING_API_KEY")
        or os.getenv("LLM_API_KEY")
    )
    model = os.getenv("EMBEDDING_MODEL")
    base_url = (
        os.getenv("LLM_EMBEDDING_URL")
        or os.getenv("EMBEDDING_BASE_URL")
        or os.getenv("LLM_BASE_URL")
    )
    if not (api_key and model and base_url):
        raise RuntimeError(
            "请在 .env 中设置 LLM_Embedding_APIKEY、EMBEDDING_MODEL 和 LLM_EMBEDDING_URL。"
        )

    return OpenAIEmbeddings(
        model=model,
        base_url=base_url,
        api_key=api_key,
        dimensions=VECTOR_DIMENSIONS,
        check_embedding_ctx_length=False,
    )


def _make_client() -> QdrantClient:
    """Use QDRANT_URL when provided; otherwise use persistent local storage."""
    from dotenv import load_dotenv

    load_dotenv(_PROJECT_ROOT / ".env")
    url = os.getenv("QDRANT_URL", "").strip()
    if url:
        return QdrantClient(url=url, api_key=os.getenv("QDRANT_API_KEY") or None)

    storage_path = Path(os.getenv("QDRANT_PATH", ".data/qdrant"))
    if not storage_path.is_absolute():
        storage_path = _PROJECT_ROOT / storage_path
    storage_path.parent.mkdir(parents=True, exist_ok=True)
    return QdrantClient(path=str(storage_path))


class QdrantMemoryStore:
    """Create the memory collection and expose user-filtered memory operations."""

    def __init__(
        self,
        client: QdrantClient | None = None,
        embeddings: Embeddings | None = None,
        *,
        collection_name: str | None = None,
    ) -> None:
        self._uses_local_storage = (
            client is None and not os.getenv("QDRANT_URL", "").strip()
        )
        self._client = client or _make_client()
        self._embeddings = embeddings or _make_embeddings()
        self.collection_name = collection_name or os.getenv(
            "QDRANT_COLLECTION", DEFAULT_COLLECTION
        )
        self.setup()

    def setup(self) -> None:
        """Create the 1024-dimensional collection and query indexes if needed."""
        if not self._client.collection_exists(self.collection_name):
            self._client.create_collection(
                collection_name=self.collection_name,
                vectors_config=models.VectorParams(
                    size=VECTOR_DIMENSIONS,
                    distance=models.Distance.COSINE,
                ),
            )
        else:
            vectors = self._client.get_collection(self.collection_name).config.params.vectors
            if isinstance(vectors, dict) or vectors.size != VECTOR_DIMENSIONS:
                raise ValueError(
                    f"collection {self.collection_name!r} must use one "
                    f"{VECTOR_DIMENSIONS}-dimensional vector"
                )
            if vectors.distance != models.Distance.COSINE:
                raise ValueError(
                    f"collection {self.collection_name!r} must use cosine distance"
                )

        # Embedded local Qdrant ignores payload indexes; create them on a server.
        if not self._uses_local_storage:
            for field_name, schema in (
                ("user_id", models.PayloadSchemaType.KEYWORD),
                ("session_id", models.PayloadSchemaType.KEYWORD),
                ("updated_at", models.PayloadSchemaType.DATETIME),
            ):
                self._client.create_payload_index(
                    collection_name=self.collection_name,
                    field_name=field_name,
                    field_schema=schema,
                    wait=True,
                )

    @staticmethod
    def _validate_scope(user_id: str, session_id: str | None = None) -> None:
        if not user_id or not user_id.strip():
            raise ValueError("user_id must be non-empty")
        if session_id is not None and not session_id.strip():
            raise ValueError("session_id must be non-empty when supplied")

    @staticmethod
    def _validate_vector(values: list[float]) -> list[float]:
        if len(values) != VECTOR_DIMENSIONS:
            raise ValueError(f"embedding must have exactly {VECTOR_DIMENSIONS} dimensions")
        vector = [float(value) for value in values]
        if not all(math.isfinite(value) for value in vector) or not any(vector):
            raise ValueError("embedding must contain finite, non-zero values")
        return vector

    def _filter(self, user_id: str, session_id: str | None = None) -> models.Filter:
        self._validate_scope(user_id, session_id)
        conditions = [
            models.FieldCondition(
                key="user_id", match=models.MatchValue(value=user_id)
            )
        ]
        if session_id is not None:
            conditions.append(
                models.FieldCondition(
                    key="session_id", match=models.MatchValue(value=session_id)
                )
            )
        return models.Filter(must=conditions)

    def save(
        self,
        user_id: str,
        session_id: str,
        content: str,
        *,
        importance: float = 0.5,
        memory_id: UUID | None = None,
    ) -> QdrantMemory:
        """Insert a memory, or update its existing ID within the same session."""
        self._validate_scope(user_id, session_id)
        content = content.strip()
        if not content or not math.isfinite(importance) or not 0 <= importance <= 1:
            raise ValueError("content is required and importance must be between 0 and 1")

        record_id = memory_id or uuid4()
        point_id = _point_id(user_id, record_id)
        existing = self._client.retrieve(
            collection_name=self.collection_name,
            ids=[point_id],
            with_payload=True,
            with_vectors=False,
        )
        created_at = _now()
        if existing:
            previous = _memory_from_payload(existing[0].payload or {})
            if previous.session_id != session_id:
                raise ValueError("memory ID belongs to a different session")
            created_at = previous.created_at

        updated_at = _now()
        vector = self._validate_vector(self._embeddings.embed_documents([content])[0])
        memory = QdrantMemory(
            id=record_id,
            user_id=user_id,
            session_id=session_id,
            content=content,
            importance=float(importance),
            created_at=created_at,
            updated_at=updated_at,
        )
        payload = {
            "id": str(memory.id),
            "user_id": memory.user_id,
            "session_id": memory.session_id,
            "content": memory.content,
            "importance": memory.importance,
            "created_at": memory.created_at.isoformat(),
            "updated_at": memory.updated_at.isoformat(),
        }
        self._client.upsert(
            collection_name=self.collection_name,
            points=[models.PointStruct(id=point_id, vector=vector, payload=payload)],
            wait=True,
        )
        return memory

    def list_by_user_id(
        self,
        user_id: str,
        *,
        session_id: str | None = None,
        limit: int = 20,
    ) -> list[QdrantMemory]:
        """List a user's most recently updated memories, optionally by session."""
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        scroll_filter = self._filter(user_id, session_id)
        if self._uses_local_storage:
            # Local mode has no payload indexes or server-side order_by support.
            points = []
            offset = None
            while True:
                page, offset = self._client.scroll(
                    collection_name=self.collection_name,
                    scroll_filter=scroll_filter,
                    limit=256,
                    offset=offset,
                    with_payload=True,
                    with_vectors=False,
                )
                points.extend(page)
                if offset is None:
                    break
        else:
            points, _ = self._client.scroll(
                collection_name=self.collection_name,
                scroll_filter=scroll_filter,
                limit=limit,
                order_by=models.OrderBy(
                    key="updated_at", direction=models.Direction.DESC
                ),
                with_payload=True,
                with_vectors=False,
            )

        memories = [
            _memory_from_payload(point.payload or {})
            for point in points
            if point.payload
        ]
        memories.sort(key=lambda memory: memory.updated_at, reverse=True)
        return memories[:limit]

    def semantic_search(
        self,
        user_id: str,
        query: str,
        *,
        session_id: str | None = None,
        limit: int = 5,
        score_threshold: float | None = None,
    ) -> list[QdrantMemoryHit]:
        """Search semantically, always restricting results to the given user."""
        self._validate_scope(user_id, session_id)
        query = query.strip()
        if not query:
            raise ValueError("query must be non-empty")
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        query_vector = self._validate_vector(self._embeddings.embed_query(query))
        response = self._client.query_points(
            collection_name=self.collection_name,
            query=query_vector,
            query_filter=self._filter(user_id, session_id),
            limit=limit,
            score_threshold=score_threshold,
            with_payload=True,
            with_vectors=False,
        )
        return [
            QdrantMemoryHit(
                memory=_memory_from_payload(point.payload or {}),
                score=float(point.score),
            )
            for point in response.points
            if point.payload
        ]


@cache
def get_qdrant_memory_store() -> QdrantMemoryStore:
    """Build and cache the configured local or remote Qdrant memory store."""
    return QdrantMemoryStore()


def query_memories_by_user_id(
    user_id: str,
    *,
    session_id: str | None = None,
    limit: int = 20,
) -> list[QdrantMemory]:
    """Function interface: fetch recent memory records belonging to one user."""
    return get_qdrant_memory_store().list_by_user_id(
        user_id, session_id=session_id, limit=limit
    )


def save_memory_to_qdrant(
    user_id: str,
    session_id: str,
    content: str,
    *,
    importance: float = 0.5,
    memory_id: UUID | None = None,
) -> QdrantMemory:
    """Function interface: persist or update a user's long-term memory."""
    return get_qdrant_memory_store().save(
        user_id,
        session_id,
        content,
        importance=importance,
        memory_id=memory_id,
    )


def semantic_search_memories(
    user_id: str,
    query: str,
    *,
    session_id: str | None = None,
    limit: int = 5,
    score_threshold: float | None = None,
) -> list[QdrantMemoryHit]:
    """Function interface: semantically search only the specified user's memory."""
    return get_qdrant_memory_store().semantic_search(
        user_id,
        query,
        session_id=session_id,
        limit=limit,
        score_threshold=score_threshold,
    )
