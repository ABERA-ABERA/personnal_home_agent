from __future__ import annotations

import os
import unittest
from pathlib import Path
from dotenv import load_dotenv
from openai import OpenAI
from qdrant_client import QdrantClient, models
import logging
load_dotenv()

COLLECTION_NAME = "test_collection"


def get_embedding_client() -> OpenAI:
    api_key = os.getenv("LLM_Embedding_APIKEY")
    if not api_key:
        raise RuntimeError("缺少环境变量 LLM_Embedding_APIKEY")
    return OpenAI(
        api_key=api_key,
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
    )


def get_qdrant_client() -> QdrantClient:
    host = os.getenv("QDRANT_HOST", "localhost")
    port = int(os.getenv("QDRANT_PORT", "6333"))
    return QdrantClient(host=host, port=port)


def init_collection(client: QdrantClient, collection_name: str = COLLECTION_NAME) -> None:
    if not client.collection_exists(collection_name):
        client.create_collection(
            collection_name=collection_name,
            vectors_config=models.VectorParams(
                size=1024,
                distance=models.Distance.COSINE,
            ),
            payload=models.PayloadSchemaType(json_schema={
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                }, 
            }
            )
        )

    collections = client.get_collections()
    print("所有集合:", [c.name for c in collections.collections])

    info = client.get_collection(collection_name)
    print("集合状态:", info.status, "向量配置:", info.config.params.vectors)

    client.update_collection(
        collection_name=collection_name,
        optimizers_config=models.OptimizersConfigDiff(
            indexing_threshold=10000,
        ),
    )


class EmbeddingAndQdrantTests(unittest.TestCase):
    def test_aliyun_embedding(self) -> None:
        model = os.getenv("EMBEDDING_MODEL")
        self.assertTrue(model, "缺少环境变量 EMBEDDING_MODEL")

        client_emb = get_embedding_client()
        res = client_emb.embeddings.create(
            model=model,
            input="Hello, world!",
            dimensions=1024,
        )
        vec = res.data[0].embedding
        self.assertEqual(len(vec), 1024)
        logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
        logging.info("向量维度: %d", len(vec))
    def test_qdrant_collection(self) -> None:
        client_qdrant = get_qdrant_client()
        init_collection(client_qdrant)
        input_file = Path(__file__).resolve().parents[1] / "诗歌.txt"
        input_text = input_file.read_text(encoding="gb18030")
        client_qdrant.upsert(
            collection_name=COLLECTION_NAME,
            points=[
                models.PointStruct(
                    id=2,
                    vector = get_embedding_client().embeddings.create(
                        model=os.getenv("EMBEDDING_MODEL"),
                        input=input_text,
                    ).data[0].embedding,
                    payload={"text": input_text},
                )
            ],
        )
        self.assertTrue(client_qdrant.retrieve(
            collection_name=COLLECTION_NAME,
            ids=[2],
            with_payload=True,
            with_vectors=False,  # 向量较长时可设为 False 减少输出体积
        ))

if __name__ == "__main__":
    qdrant = get_qdrant_client()
    init_collection(qdrant)
    unittest.main()
