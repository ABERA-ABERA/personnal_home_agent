"""Local Chinese BGE embeddings backed by an ONNX model."""

from pathlib import Path

from langchain_core.embeddings import Embeddings


class LocalEmbeddingError(RuntimeError):
    """The local embedding model could not load or run."""


class LocalBgeEmbeddings(Embeddings):
    def __init__(self, directory: Path) -> None:
        try:
            import onnxruntime
            from tokenizers import Tokenizer
        except ImportError as error:
            raise LocalEmbeddingError("本地 Embedding 依赖缺失，请运行 uv sync --extra local-embedding。") from error

        model = directory / "model_quantized.onnx"
        tokenizer = directory / "tokenizer.json"
        if not model.is_file() or not tokenizer.is_file():
            raise LocalEmbeddingError("本地 BGE 模型或 tokenizer 文件不存在。")
        try:
            self._model = onnxruntime.InferenceSession(str(model), providers=["CPUExecutionProvider"])
            self._tokenizer = Tokenizer.from_file(str(tokenizer))
        except Exception as error:
            raise LocalEmbeddingError("本地 BGE 模型加载失败。") from error
        self._tokenizer.enable_padding()
        self._tokenizer.enable_truncation(max_length=256)
        self._input_names = [item.name for item in self._model.get_inputs()]

    @property
    def dimensions(self) -> int:
        width = self._model.get_outputs()[0].shape[-1]
        return width if isinstance(width, int) else len(self.embed_query("向量维度检测"))

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        import numpy as np

        vectors: list[list[float]] = []
        for offset in range(0, len(texts), 8):
            tokens = self._tokenizer.encode_batch(texts[offset:offset + 8])
            features = {
                "input_ids": [token.ids for token in tokens],
                "attention_mask": [token.attention_mask for token in tokens],
                "token_type_ids": [token.type_ids for token in tokens],
            }
            inputs = {name: np.asarray(features[name], dtype=np.int64) for name in self._input_names}
            try:
                output = self._model.run(None, inputs)[0]
            except Exception as error:
                raise LocalEmbeddingError("本地 BGE 模型推理失败。") from error
            vectors.extend(output[:, 0, :].tolist())
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents(["为这个句子生成表示以用于检索相关文章：" + text])[0]
