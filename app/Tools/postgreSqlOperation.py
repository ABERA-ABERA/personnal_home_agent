"""PostgreSQL-backed long-term memory for LangChain applications."""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID, uuid4

from langchain_core.embeddings import Embeddings


SearchMode = Literal["hybrid", "semantic", "bm25"]

_TERM_PATTERN = re.compile(r"[^\W_]+")
_HAN = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_HAN_RUN = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]+")
_FIELDS = "id, user_id, session_id, content, importance, created_at, updated_at"


class Reranker(Protocol):
    def score(self, pairs: list[tuple[str, str]]) -> list[float]:
        """Return a higher relevance score for a better query/content match."""
        ...


@dataclass(frozen=True)
class Memory:
    id: UUID
    user_id: str
    session_id: str
    content: str
    importance: float
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class MemoryHit:
    memory: Memory
    score: float
    semantic_score: float | None = None
    bm25_score: float | None = None
    rerank_score: float | None = None


def _tokenize(text: str) -> list[str]:
    # Word tokens for space-separated text, character and bigram tokens for Chinese.
    normalized = unicodedata.normalize("NFKC", text).casefold()
    terms = _TERM_PATTERN.findall(_HAN.sub(r" \g<0> ", normalized))
    for match in _HAN_RUN.finditer(normalized):
        word = match.group()
        terms.extend(word[index:index + 2] for index in range(len(word) - 1))
    return terms


# k1=1.2, b=0.75. All corpus statistics are scoped to the same user/session.
_BM25_SQL = """
WITH corpus AS (
    SELECT count(*) AS n, avg(cardinality(terms))::double precision AS avgdl
    FROM agent_long_term_memory
    WHERE {scope}
),
matches AS (
    SELECT m.id, cardinality(m.terms) AS dl, tok.term, count(*) AS tf
    FROM agent_long_term_memory AS m
    CROSS JOIN LATERAL unnest(m.terms) AS tok(term)
    WHERE {scope} AND m.terms && %s::text[] AND tok.term = ANY(%s::text[])
    GROUP BY m.id, cardinality(m.terms), tok.term
),
frequencies AS (
    SELECT term, count(*) AS df FROM matches GROUP BY term
)
SELECT id, sum(
    ln(1.0 + (n - df + 0.5) / (df + 0.5)) *
    tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * dl / nullif(avgdl, 0)))
) AS score
FROM matches JOIN frequencies USING (term) CROSS JOIN corpus
GROUP BY id
ORDER BY score DESC, id
LIMIT %s
"""


class PostgresMemoryStore:
    """Store user-scoped memory and retrieve it by cosine similarity or BM25."""

    def __init__(
        self,
        dsn: str,
        embeddings: Embeddings,
        dimensions: int,
        *,
        reranker: Reranker | None = None,
        use_pgvector: bool = False,
    ) -> None:
        if type(dimensions) is not int or not 1 <= dimensions <= 16000:
            raise ValueError("dimensions must be an integer between 1 and 16000")
        self._dsn = dsn
        self._embeddings = embeddings
        self._dimensions = dimensions
        self._reranker = reranker
        self._use_pgvector = use_pgvector

    def _connect(self):
        from psycopg import connect

        return connect(self._dsn)

    def setup(self) -> None:
        """Create the table and indexes. Run once with a migration role."""
        with self._connect() as conn:
            if self._use_pgvector:
                conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            conn.execute(f"""
                CREATE TABLE IF NOT EXISTS agent_long_term_memory (
                    id uuid NOT NULL,
                    user_id text NOT NULL,
                    session_id text NOT NULL,
                    content text NOT NULL CHECK (length(btrim(content)) > 0),
                    importance double precision NOT NULL CHECK (importance BETWEEN 0 AND 1),
                    terms text[] NOT NULL,
                    embedding double precision[] NOT NULL CHECK (cardinality(embedding) = {self._dimensions}),
                    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (user_id, id)
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS agent_memory_user_session_recent_idx
                ON agent_long_term_memory (user_id, session_id, updated_at DESC, id)
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS agent_memory_terms_idx
                ON agent_long_term_memory USING gin (terms)
            """)

    @staticmethod
    def _scope(user_id: str, session_id: str | None) -> tuple[str, tuple[str, ...]]:
        if not user_id.strip() or (session_id is not None and not session_id.strip()):
            raise ValueError("user_id and supplied session_id must be non-empty")
        if session_id is None:
            return "user_id = %s", (user_id,)
        return "user_id = %s AND session_id = %s", (user_id, session_id)

    def _vector(self, values: list[float]) -> list[float]:
        if len(values) != self._dimensions:
            raise ValueError(f"embedding must have {self._dimensions} dimensions")
        vector = [float(value) for value in values]
        if not all(math.isfinite(value) for value in vector) or not any(vector):
            raise ValueError("embedding must be finite and nonzero")
        scale = max(map(abs, vector))
        scaled = [value / scale for value in vector]
        norm = math.hypot(*scaled)
        return [value / norm for value in scaled]

    def save(
        self,
        user_id: str,
        session_id: str,
        content: str,
        *,
        importance: float = 0.5,
        memory_id: UUID | None = None,
    ) -> Memory:
        """Insert a memory, or update the same ID within its original session."""
        self._scope(user_id, session_id)
        content = content.strip()
        if not content or not 0 <= importance <= 1:
            raise ValueError("content is required and importance must be between 0 and 1")
        vector = self._vector(self._embeddings.embed_documents([content])[0])
        with self._connect() as conn:
            row = conn.execute(
                f"""
                INSERT INTO agent_long_term_memory
                    (id, user_id, session_id, content, importance, terms, embedding)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (user_id, id) DO UPDATE SET
                    content = EXCLUDED.content,
                    importance = EXCLUDED.importance,
                    terms = EXCLUDED.terms,
                    embedding = EXCLUDED.embedding,
                    updated_at = CURRENT_TIMESTAMP
                WHERE agent_long_term_memory.session_id = EXCLUDED.session_id
                RETURNING {_FIELDS}
                """,
                (memory_id or uuid4(), user_id, session_id, content, importance, _tokenize(content), vector),
            ).fetchone()
            if row is None:
                raise ValueError("memory ID belongs to a different session")
            return Memory(*row)

    def get(self, user_id: str, memory_id: UUID, *, session_id: str | None = None) -> Memory | None:
        """Read one memory owned by the given user."""
        scope, params = self._scope(user_id, session_id)
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {_FIELDS} FROM agent_long_term_memory WHERE {scope} AND id = %s",
                (*params, memory_id),
            ).fetchone()
        return Memory(*row) if row else None

    def list_memories(
        self, user_id: str, *, session_id: str | None = None, limit: int = 20
    ) -> list[Memory]:
        """Read recent memories for a session, or across the user's sessions."""
        if limit < 1:
            raise ValueError("limit must be positive")
        scope, params = self._scope(user_id, session_id)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT {_FIELDS} FROM agent_long_term_memory WHERE {scope}
                ORDER BY updated_at DESC, id LIMIT %s
                """,
                (*params, limit),
            ).fetchall()
        return [Memory(*row) for row in rows]

    def search(
        self,
        user_id: str,
        query: str,
        *,
        session_id: str | None = None,
        mode: SearchMode = "hybrid",
        limit: int = 5,
        candidate_limit: int | None = None,
    ) -> list[MemoryHit]:
        """Retrieve candidates and optionally rerank with an injected cross-encoder."""
        if mode not in ("hybrid", "semantic", "bm25"):
            raise ValueError("mode must be hybrid, semantic, or bm25")
        query = query.strip()
        if not query or limit < 1 or (candidate_limit is not None and candidate_limit < limit):
            raise ValueError("query is required, and candidate_limit must be at least limit")
        scope, params = self._scope(user_id, session_id)
        candidates = candidate_limit if candidate_limit is not None else max(20, limit * 4)
        vector = self._vector(self._embeddings.embed_query(query)) if mode != "bm25" else None
        terms = list(dict.fromkeys(_tokenize(query))) if mode != "semantic" else []

        with self._connect() as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            semantic = []
            if vector is not None:
                # For normalized vectors the dot product equals cosine similarity.
                similarity = (
                    "(1 - (embedding::vector <=> %s::double precision[]::vector))"
                    if self._use_pgvector
                    else "(SELECT sum(x * y) FROM unnest(embedding, %s::double precision[]) AS pair(x, y))"
                )
                semantic = conn.execute(
                    f"""
                    SELECT id, {similarity} AS score
                    FROM agent_long_term_memory WHERE {scope}
                    ORDER BY score DESC, id LIMIT %s
                    """,
                    (vector, *params, candidates),
                ).fetchall()
            bm25 = []
            if terms:
                bm25 = conn.execute(
                    _BM25_SQL.format(scope=scope),
                    (*params, *params, terms, terms, candidates),
                ).fetchall()
            ids = list(dict.fromkeys(memory_id for memory_id, _ in semantic + bm25))
            if not ids:
                return []
            rows = conn.execute(
                f"SELECT {_FIELDS} FROM agent_long_term_memory WHERE {scope} AND id = ANY(%s::uuid[])",
                (*params, ids),
            ).fetchall()

        semantic_scores = dict(semantic)
        bm25_scores = dict(bm25)
        scores: dict[UUID, float] = {}
        if mode == "hybrid":
            for ranking in (semantic, bm25):
                for rank, (memory_id, _) in enumerate(ranking, start=1):
                    scores[memory_id] = scores.get(memory_id, 0.0) + 1 / (60 + rank)
        else:
            scores = semantic_scores if mode == "semantic" else bm25_scores

        hits = [
            MemoryHit(Memory(*row), scores[row[0]], semantic_scores.get(row[0]), bm25_scores.get(row[0]))
            for row in rows
        ]
        hits.sort(key=lambda hit: (-hit.score, -hit.memory.importance, hit.memory.id))
        hits = hits[:candidates]
        if self._reranker is not None:
            relevance = self._reranker.score([(query, hit.memory.content) for hit in hits])
            if len(relevance) != len(hits) or not all(math.isfinite(score) for score in relevance):
                raise ValueError("reranker must return one finite score per candidate")
            ranked = sorted(zip(hits, relevance), key=lambda item: -item[1])
            hits = [replace(hit, rerank_score=float(score)) for hit, score in ranked]
        return hits[:limit]
