"""DataSaver 模块的直接集成测试：使用测试 Markdown 和独立 Qdrant collection。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from qdrant_client import QdrantClient, models

from app.RAG import DataSaver


TEST_MARKDOWN = Path(__file__).resolve().parent / "test_file" / "virtual_user_long_term_memory.md"
TEST_LOG_PATH = TEST_MARKDOWN.parent / "test_DataSaver.log"
LOCAL_QDRANT_URL = "http://localhost:6333"


LOGGER = logging.getLogger("tests.test_DataSaver")
LOGGER.setLevel(logging.INFO)
LOGGER.propagate = False


def setUpModule():
    """测试开始时将测试过程写入 test_file 下的 UTF-8 日志。"""
    TEST_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(TEST_LOG_PATH, mode="a", encoding="utf-8")
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    )
    LOGGER.addHandler(handler)
    LOGGER.info("========== DataSaver 测试开始 ==========")
    LOGGER.info("测试文件：%s", TEST_MARKDOWN.name)


def tearDownModule():
    """测试结束时刷新并关闭日志文件。"""
    LOGGER.info("========== DataSaver 测试模块结束 ==========")
    for handler in LOGGER.handlers[:]:
        handler.flush()
        handler.close()
        LOGGER.removeHandler(handler)


class _LoggedTestCase(unittest.TestCase):
    """为每个测试记录开始和结束事件。"""

    def setUp(self):
        LOGGER.info("开始：%s", self.id())

    def tearDown(self):
        LOGGER.info("结束：%s", self.id())


class DataSaverModuleImportTests(_LoggedTestCase):
    """验证直接导入 DataSaver 后，LangChain 检索工具和描述可用。"""

    def test_module_exports_described_rag_tools(self):
        expected_names = {
            "rag_search",
            "rag_search_by_payload",
            "rag_search_by_time_range",
        }
        actual_names = {rag_tool.name for rag_tool in DataSaver.rag_tools}

        self.assertEqual(actual_names, expected_names)
        self.assertTrue(all(rag_tool.description.strip() for rag_tool in DataSaver.rag_tools))


class DataSaverQdrantIntegrationTests(_LoggedTestCase):
    """直接调用 DataSaver 的函数，对测试 Markdown 执行写入、查询和删除。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.document_id = None
        cls.collection_name = f"test_datasaver_{uuid4().hex}"
        cls.collection_created = False

        # Rag_Add 固定连接本机 6333 端口；其他被测接口则使用 QDRANT_URL。
        # 测试中统一指向本地服务，并用独立 collection 隔离用户数据。
        cls.qdrant_url_patch = patch.dict(
            os.environ,
            {"QDRANT_URL": LOCAL_QDRANT_URL, "QDRANT_API_KEY": ""},
        )
        cls.qdrant_url_patch.start()

        if not TEST_MARKDOWN.is_file():
            cls.qdrant_url_patch.stop()
            raise unittest.SkipTest(f"找不到测试 Markdown 文件：{TEST_MARKDOWN}")
        if not os.getenv("LLM_Embedding_APIKEY"):
            cls.qdrant_url_patch.stop()
            raise unittest.SkipTest("缺少 LLM_Embedding_APIKEY，无法调用 Rag_Add 的嵌入模型。")
        required_chat_settings = ("LLM_HyDE", "LLM_BASE_URL", "LLM_API_KEY")
        missing_chat_settings = [name for name in required_chat_settings if not os.getenv(name)]
        if missing_chat_settings:
            cls.qdrant_url_patch.stop()
            raise unittest.SkipTest(
                "缺少真实 HyDE/重排模型配置：" + ", ".join(missing_chat_settings)
            )

        cls.qdrant = QdrantClient(host="localhost", port=6333)
        # 先确认本地 Qdrant 可连接；没有启动服务时跳过需要数据库的集成测试。
        try:
            cls.qdrant.get_collections()
        except Exception as exc:
            cls.qdrant.close()
            cls.qdrant_url_patch.stop()
            raise unittest.SkipTest(f"本地 Qdrant 不可用（localhost:6333）：{exc}") from exc

        try:
            # 每次运行都新建唯一名称的测试集合，测试后仅删除该集合。
            cls.qdrant.create_collection(
                collection_name=cls.collection_name,
                vectors_config=models.VectorParams(
                    size=1024,
                    distance=models.Distance.COSINE,
                ),
            )
            cls.collection_created = True

            # 不复制切分或写入逻辑，直接使用被测的 Rag_Add 读取指定文件。
            LOGGER.info("调用 Rag_Add 导入 fixture，collection=%s", cls.collection_name)
            with patch("builtins.print"):
                cls.document_id = asyncio.run(
                    DataSaver.Rag_Add(str(TEST_MARKDOWN), collection_name=cls.collection_name)
                )
            cls.added_documents = asyncio.run(
                DataSaver.Rag_Query_By_Payload(
                    "document_id",
                    cls.document_id,
                    collection_name=cls.collection_name,
                    limit=5000,
                )
            )
            if not cls.added_documents:
                raise AssertionError("文件调入成功，但没有找到对应的 Qdrant 片段。")
            LOGGER.info("Rag_Add 完成，写入片段数=%d", len(cls.added_documents))
        except Exception:
            LOGGER.exception("初始化测试 collection 或导入 fixture 失败")
            # 初始化失败时清理本次创建的测试 collection，不留下半成品数据。
            if cls.collection_created:
                cls.qdrant.delete_collection(cls.collection_name)
                cls.collection_created = False
            cls.qdrant.close()
            cls.qdrant_url_patch.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        try:
            if getattr(cls, "collection_created", False):
                cls.qdrant.delete_collection(cls.collection_name)
        finally:
            if hasattr(cls, "qdrant"):
                cls.qdrant.close()
            cls.qdrant_url_patch.stop()
            super().tearDownClass()

    def test_01_rag_add_imports_fixture_and_writes_chunks(self):
        """Rag_Add 应能导入指定 Markdown，并写入带 document_id 的文档片段。"""
        self.assertTrue(TEST_MARKDOWN.is_file())
        self.assertTrue(self.document_id)
        self.assertGreater(len(self.added_documents), 0)
        self.assertEqual(
            {document.metadata["document_id"] for document in self.added_documents},
            {self.document_id},
        )
        self.assertEqual(
            {document.metadata["source"] for document in self.added_documents},
            {TEST_MARKDOWN.name},
        )

    def test_02_payload_search_returns_only_this_document(self):
        """按 document_id 筛选应只返回本次 Rag_Add 写入的片段。"""
        results = asyncio.run(
            DataSaver.Rag_Query_By_Payload(
                "document_id",
                self.document_id,
                collection_name=self.collection_name,
                limit=5000,
            )
        )

        self.assertEqual(len(results), len(self.added_documents))
        self.assertTrue(all(item.metadata["document_id"] == self.document_id for item in results))

    def test_03_time_range_search_includes_fixture_chunks(self):
        """按 created_at 闭区间检索应能找回本次写入的片段。"""
        timestamps = [int(item.metadata["created_at"]) for item in self.added_documents]
        results = asyncio.run(
            DataSaver.Rag_Query_By_Time_Range(
                min(timestamps),
                max(timestamps),
                time_field="created_at",
                collection_name=self.collection_name,
                limit=10000,
            )
        )
        fixture_results = [
            item for item in results if item.metadata.get("document_id") == self.document_id
        ]

        self.assertEqual(len(fixture_results), len(self.added_documents))

    def _assert_rag_query_results(self, mode):
        """调用真实聊天模型、embedding、Qdrant 检索与模型重排流程。"""
        query_text = "林远洲喜欢做什么？有什么工程习惯？"
        query_input = {
            "query": query_text,
            "collection_name": self.collection_name,
            "k": 3,
            "mode": mode,
        }
        # 记录本次真实查询的完整输入，便于对比不同检索模式。
        LOGGER.info(
            "Rag_Query 输入：\n%s",
            json.dumps(query_input, ensure_ascii=False, indent=2),
        )
        results = asyncio.run(
            DataSaver.Rag_Query(
                query_text,
                collection_name=self.collection_name,
                k=3,
                mode=mode,
            )
        )

        # 记录每条返回文档的正文和 metadata，方便直接检查召回内容与排序字段。
        query_output = [
            {
                "rank": rank,
                "page_content": document.page_content,
                "metadata": document.metadata,
            }
            for rank, document in enumerate(results, start=1)
        ]
        LOGGER.info(
            "Rag_Query 输出：\n%s",
            json.dumps(query_output, ensure_ascii=False, indent=2, default=str),
        )

        self.assertGreater(len(results), 0)
        # 真实 HyDE 的有效改写数量会变化：检索分支为原问题加最多五条改写。
        rank_query_counts = {
            document.metadata["rank_query_count"] for document in results
        }
        self.assertEqual(len(rank_query_counts), 1)
        rank_query_count = next(iter(rank_query_counts))
        self.assertGreaterEqual(rank_query_count, 1)
        self.assertLessEqual(rank_query_count, 6)
        LOGGER.info("HyDE 实际检索分支数：%d", rank_query_count)

        LOGGER.info("Rag_Query 完成，mode=%s，返回片段数=%d", mode, len(results))
        for document in results:
            self.assertIn("qdrant_point_id", document.metadata)
            self.assertIn("rrf_score", document.metadata)
            self.assertIn("average_rank", document.metadata)
            self.assertIn("rank_appearances", document.metadata)
            self.assertLessEqual(document.metadata["rank_appearances"], rank_query_count)
            self.assertEqual(document.metadata["document_id"], self.document_id)

    def test_04_rag_query_uses_hyde_rrf_and_model_reranking(self):
        """用真实 Qdrant BM25 查询验证 HyDE、RRF 去重与模型重排结果。"""
        self._assert_rag_query_results("bm25")

    def test_05_rag_query_semantic_mode(self):
        """验证语义检索模式会调用真实 embedding 和 Qdrant 向量查询。"""
        self._assert_rag_query_results("semantic")

    def test_06_rag_query_hybrid_mode(self):
        """验证混合检索模式会融合语义向量与 BM25 查询结果。"""
        self._assert_rag_query_results("hybrid")

    def test_99_rag_delete_removes_only_this_document(self):
        """Rag_Delete 应删除指定 document_id 的片段。"""
        deleted = asyncio.run(
            DataSaver.Rag_Delete(
                document_id=self.document_id,
                collection_name=self.collection_name,
            )
        )
        self.assertTrue(deleted)
        LOGGER.info("Rag_Delete 返回：%s", deleted)

        remaining = asyncio.run(
            DataSaver.Rag_Query_By_Payload(
                "document_id",
                self.document_id,
                collection_name=self.collection_name,
                limit=10,
            )
        )
        self.assertEqual(remaining, [])
        self.__class__.document_id = None


if __name__ == "__main__":
    unittest.main()
