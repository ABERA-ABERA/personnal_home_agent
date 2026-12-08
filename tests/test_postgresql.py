"""Integration tests using a temporary PostgreSQL instance or a supplied test DSN.

Set MEMORY_TEST_REAL_EMBEDDING=1 to use the configured embedding API, or
MEMORY_TEST_LOCAL_MODEL to use a local BGE model directory (ONNX + tokenizer).
When available, the model cached in .venv/memory-test-model is used locally.
"""

import os
import re
import shutil
import socket
import subprocess
import sys
import time
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import psycopg
from dotenv import dotenv_values
from langchain_core.embeddings import Embeddings
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from app.Tools.postgreSqlOperation import PostgresMemoryStore


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PREFERENCE_FILE = PROJECT_ROOT / "Nouse" / "code_artifact.md"
DEFAULT_MODEL_DIR = PROJECT_ROOT / ".venv" / "memory-test-model"
SEMANTIC_CASES = (
    ("我平常用哪款编辑器？我想在同一个工具里写代码、设断点和跑测试。", 13),
    ("阶段性学习目标太大时，我习惯怎么拆分并确认每一步完成了？", 12),
    ("如果一条信息只是猜测、还没核实，我希望回答时怎么说明？", 28),
)


class FixtureEmbeddings(Embeddings):
    """Stable vectors for testing search wiring, with known matching concepts."""

    CONCEPTS = (
        ("VS Code", "哪款编辑器"),
        ("阶段性学习目标",),
        ("推测信息", "只是猜测"),
    )

    def embed_query(self, text: str) -> list[float]:
        matches = [float(any(term in text for term in terms)) for terms in self.CONCEPTS]
        return [*matches, float(not any(matches))]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(text) for text in texts]


class LocalBgeEmbeddings(Embeddings):
    """Use a BGE Chinese ONNX model locally, without uploading the fixture."""

    def __init__(self, directory: Path):
        import onnxruntime
        from tokenizers import Tokenizer

        self._model = onnxruntime.InferenceSession(
            str(directory / "model_quantized.onnx"), providers=["CPUExecutionProvider"]
        )
        self._tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        self._tokenizer.enable_padding()
        self._tokenizer.enable_truncation(max_length=256)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        import numpy as np

        vectors = []
        for offset in range(0, len(texts), 8):
            tokens = self._tokenizer.encode_batch(texts[offset:offset + 8])
            features = {
                "input_ids": [token.ids for token in tokens],
                "attention_mask": [token.attention_mask for token in tokens],
                "token_type_ids": [token.type_ids for token in tokens],
            }
            inputs = {item.name: np.array(features[item.name], dtype=np.int64) for item in self._model.get_inputs()}
            vectors.extend(self._model.run(None, inputs)[0][:, 0, :].tolist())
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents(["为这个句子生成表示以用于检索相关文章：" + text])[0]


class CachedEmbeddings(Embeddings):
    def __init__(self, backend: Embeddings, documents: list[str]):
        self._backend = backend
        self._vectors = dict(zip(documents, backend.embed_documents(documents), strict=True))

    @property
    def dimensions(self) -> int:
        return len(next(iter(self._vectors.values())))

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vectors[text] for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._backend.embed_query(text)


def make_embeddings(model_dir: Path | None) -> tuple[Embeddings, str]:
    if model_dir is not None:
        return LocalBgeEmbeddings(model_dir), "本地 BGE 模型"
    if os.getenv("MEMORY_TEST_REAL_EMBEDDING") == "1":
        from langchain_openai import OpenAIEmbeddings

        settings = {**dotenv_values(PROJECT_ROOT / ".env"), **os.environ}
        return OpenAIEmbeddings(
            model=settings["EMBEDDING_MODEL"],
            base_url=settings.get("EMBEDDING_BASE_URL") or settings.get("LLM_BASE_URL"),
            api_key=settings.get("EMBEDDING_API_KEY") or settings.get("LLM_API_KEY"),
            check_embedding_ctx_length=False,
            chunk_size=10,
            request_timeout=30,
            max_retries=1,
        ), settings["EMBEDDING_MODEL"]
    return FixtureEmbeddings(), "确定性测试向量（仅校验检索流程）"


def postgres_bin() -> Path:
    if configured := os.getenv("MEMORY_TEST_PG_BIN"):
        return Path(configured)
    if initdb := shutil.which("initdb"):
        return Path(initdb).parent
    if os.name == "nt":
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services") as services:
            for index in range(winreg.QueryInfoKey(services)[0]):
                service = winreg.EnumKey(services, index)
                if not service.casefold().startswith("postgresql"):
                    continue
                with winreg.OpenKey(services, service) as key:
                    image, _ = winreg.QueryValueEx(key, "ImagePath")
                executable = re.match(r'^"([^"]+)"|^(\S+)', os.path.expandvars(image))
                if executable:
                    directory = Path(executable.group(1) or executable.group(2)).parent
                    if (directory / "initdb.exe").is_file():
                        return directory
    raise unittest.SkipTest("Set MEMORY_TEST_DATABASE_URL or MEMORY_TEST_PG_BIN to run PostgreSQL tests")


@contextmanager
def temporary_database() -> Iterator[str]:
    bin_dir = postgres_bin()
    suffix = ".exe" if os.name == "nt" else ""
    creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

    def command(name: str, *args: str) -> list[str]:
        return [str(bin_dir / (name + suffix)), *args]

    with TemporaryDirectory(prefix="agent-memory-tests-") as temporary:
        directory = Path(temporary)
        data_dir = str(directory / "data")
        password = uuid4().hex
        password_file = directory / "password"
        password_file.write_text(password + "\n", encoding="ascii")
        init = subprocess.run(
            command(
                "initdb", "-D", data_dir, "-U", "memory_test", "--auth=scram-sha-256",
                f"--pwfile={password_file}", "--locale=C", "--encoding=UTF8", "--no-sync",
            ),
            capture_output=True, text=True, errors="replace", timeout=30, creationflags=creation_flags,
        )
        password_file.unlink()
        if init.returncode:
            raise RuntimeError(f"Temporary PostgreSQL initialization failed: {init.stderr.strip()}")

        with socket.socket() as port_probe:
            port_probe.bind(("127.0.0.1", 0))
            port = port_probe.getsockname()[1]
        dsn = make_conninfo(
            host="127.0.0.1", port=port, dbname="postgres", user="memory_test",
            password=password, connect_timeout=2,
        )
        log_path = directory / "postgres.log"
        with log_path.open("wb") as log:
            server = subprocess.Popen(
                command("postgres", "-D", data_dir, "-h", "127.0.0.1", "-p", str(port)),
                stdout=log, stderr=subprocess.STDOUT, creationflags=creation_flags,
            )
            try:
                deadline = time.monotonic() + 10
                while server.poll() is None and time.monotonic() < deadline:
                    try:
                        with psycopg.connect(dsn):
                            pass
                    except psycopg.OperationalError:
                        time.sleep(0.1)
                    else:
                        break
                else:
                    raise RuntimeError(f"Temporary PostgreSQL did not start: {log_path.read_text(errors='replace')}")
                yield dsn
            finally:
                if server.poll() is None:
                    try:
                        subprocess.run(
                            command("pg_ctl", "-D", data_dir, "-m", "fast", "-w", "stop"),
                            capture_output=True, timeout=12, creationflags=creation_flags,
                        )
                    finally:
                        if server.poll() is None:
                            server.terminate()
                        server.wait(timeout=10)


class PostgresMemoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        dsn = os.getenv("MEMORY_TEST_DATABASE_URL") or cls.enterClassContext(temporary_database())

        preferences = [
            (int(number), text.strip())
            for number, text in re.findall(
                r"^([0-9]+)\.[ \t]+(.+)$", PREFERENCE_FILE.read_text(encoding="utf-8"), re.M
            )
        ]
        if not preferences:
            raise ValueError(f"No numbered memories found in {PREFERENCE_FILE}")

        cls.user_a, cls.user_b = str(uuid4()), str(uuid4())
        cls.private_note = "用户 B 专属记录：记忆隔离标记 crimson-orbit。"
        model_dir = None
        if configured_model := os.getenv("MEMORY_TEST_LOCAL_MODEL"):
            model_dir = Path(configured_model)
        elif os.getenv("MEMORY_TEST_REAL_EMBEDDING") != "1" and all(
            (DEFAULT_MODEL_DIR / name).is_file() for name in ("model_quantized.onnx", "tokenizer.json")
        ):
            model_dir = DEFAULT_MODEL_DIR
        if model_dir is not None and (dependencies := model_dir / "dependencies").is_dir():
            cls.enterClassContext(patch.object(sys, "path", [*sys.path, str(dependencies.resolve())]))
        backend, cls.embedding_label = make_embeddings(model_dir)
        embeddings = CachedEmbeddings(backend, [text for _, text in preferences] + [cls.private_note])

        schema = f"memory_test_{uuid4().hex}"
        with psycopg.connect(dsn) as connection:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        cls.addClassCleanup(cls.drop_test_schema, dsn, schema)
        existing_options = conninfo_to_dict(dsn).get("options", "")
        isolated_dsn = make_conninfo(dsn, options=f"{existing_options} -csearch_path={schema}".strip())

        cls.store = PostgresMemoryStore(isolated_dsn, embeddings, embeddings.dimensions)
        cls.store.setup()
        cls.expected_text = dict(preferences)
        cls.memories = {
            number: cls.store.save(cls.user_a, str(uuid4()), text, importance=0.8)
            for number, text in preferences
        }
        cls.numbers = {memory.id: number for number, memory in cls.memories.items()}
        # The same session ID under another user must still be isolated.
        cls.shared_session = cls.memories[13].session_id
        cls.private_memory = cls.store.save(cls.user_b, cls.shared_session, cls.private_note)

    @staticmethod
    def drop_test_schema(dsn: str, schema: str) -> None:
        with psycopg.connect(dsn) as connection:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

    def test_01_same_user_write_and_read_across_sessions(self):
        memories = self.store.list_memories(self.user_a, limit=len(self.memories) + 1)
        self.assertEqual({memory.id for memory in memories}, set(self.numbers))
        self.assertEqual(len({memory.session_id for memory in memories}), len(self.memories))
        for number, saved in self.memories.items():
            with self.subTest(memory=number):
                read = self.store.get(self.user_a, saved.id, session_id=saved.session_id)
                self.assertEqual(read, saved)
                self.assertEqual(read.content, self.expected_text[number])
                self.assertEqual(read.importance, 0.8)

    def test_02_same_user_keyword_search(self):
        for query, expected in (("VS Code", 13), ("Markdown", 17)):
            with self.subTest(query=query):
                hits = self.store.search(self.user_a, query, mode="bm25")
                self.assertTrue(hits)
                self.assertEqual(hits[0].memory, self.memories[expected])

        hits = self.store.search(self.user_a, "Markdown", session_id=self.shared_session, mode="bm25")
        self.assertEqual(hits, [])

    def test_03_same_user_semantic_search(self):
        print(f"\n[语义检索] Embedding：{self.embedding_label}", flush=True)
        for question, expected in SEMANTIC_CASES:
            with self.subTest(question=question):
                hits = self.store.search(self.user_a, question, mode="semantic", limit=3)
                print(f"\n问题：{question}\n预期命中：#{expected}", flush=True)
                for rank, hit in enumerate(hits, start=1):
                    number = self.numbers[hit.memory.id]
                    print(f"  {rank}. #{number} 相似度={hit.semantic_score:.4f} {hit.memory.content}", flush=True)
                self.assertIn(self.memories[expected].id, [hit.memory.id for hit in hits])

    def test_04_other_user_cannot_read_or_search_private_memories(self):
        self.assertIsNone(self.store.get(self.user_b, self.memories[13].id))
        self.assertIsNone(self.store.get(self.user_a, self.private_memory.id))
        self.assertEqual(
            self.store.list_memories(self.user_b, session_id=self.shared_session),
            [self.private_memory],
        )
        self.assertEqual(
            self.store.list_memories(self.user_a, session_id=self.shared_session),
            [self.memories[13]],
        )
        for mode in ("bm25", "semantic", "hybrid"):
            with self.subTest(mode=mode):
                hits_a = self.store.search(self.user_a, "crimson-orbit", mode=mode)
                hits_b = self.store.search(self.user_b, "VS Code", mode=mode)
                self.assertTrue(all(hit.memory.user_id == self.user_a for hit in hits_a))
                self.assertTrue(all(hit.memory.user_id == self.user_b for hit in hits_b))
                if mode == "bm25":
                    self.assertEqual(hits_a, [])
                    self.assertEqual(hits_b, [])
                else:
                    self.assertTrue(hits_a)
                    self.assertEqual([hit.memory for hit in hits_b], [self.private_memory])
        self.assertEqual(
            self.store.search(self.user_b, "crimson-orbit", mode="bm25")[0].memory,
            self.private_memory,
        )


if __name__ == "__main__":
    unittest.main()
