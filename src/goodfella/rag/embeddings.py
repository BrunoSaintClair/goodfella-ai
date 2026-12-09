"""
Funções de embedding do RAG.

- Padrão: all-MiniLM-L6-v2 em ONNX, rodando localmente com onnxruntime + tokenizers.
  É o mesmo modelo, o mesmo arquivo e o mesmo pré/pós-processamento que o ChromaDB usava,
  então os vetores são idênticos e o cache já baixado (~/.cache/chroma) é reaproveitado.
- Ollama: delega ao servidor local (`ollama pull <modelo>`).

onnxruntime e tokenizers são importados só quando o modelo é usado pela primeira vez,
para não pesar na inicialização da CLI.
"""

import hashlib
import os
import tarfile
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import List, Optional, Sequence

import numpy as np

from goodfella.core.logs import get_logger

MODEL_NAME = "all-MiniLM-L6-v2"
# Mesmo diretório usado pelo ChromaDB: quem já tinha o modelo baixado não baixa de novo.
# Resolvido na importação (os testes trocam Path.home() depois e devem continuar usando o cache real).
MODEL_CACHE_DIR = Path.home() / ".cache" / "chroma" / "onnx_models" / MODEL_NAME
MODEL_DOWNLOAD_URL = "https://chroma-onnx-models.s3.amazonaws.com/all-MiniLM-L6-v2/onnx.tar.gz"
MODEL_SHA256 = "913d7300ceae3b2dbc2c50d1de4baacab4be7b9380491c27fab7418616a16ec3"
_EXTRACTED_FOLDER = "onnx"
_ARCHIVE_NAME = "onnx.tar.gz"
_DOWNLOAD_ATTEMPTS = 3
_DOWNLOAD_TIMEOUT_SECONDS = 60

# sentence-transformers usa 256 tokens para este modelo (o Chroma seguia o mesmo valor)
_MAX_TOKENS = 256
_BATCH_SIZE = 32


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _normalize(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms[norms == 0] = 1e-12
    return (vectors / norms).astype(np.float32)


class DefaultEmbeddingFunction:
    """Embedding padrão (all-MiniLM-L6-v2, 384 dimensões), baixado na primeira execução."""

    def __init__(self, cache_dir: Optional[Path] = None) -> None:
        self._cache_dir = Path(cache_dir) if cache_dir else MODEL_CACHE_DIR
        self._lock = threading.Lock()
        self._session = None
        self._tokenizer = None

    @staticmethod
    def name() -> str:
        return "default"

    def _download_archive(self, archive: Path) -> None:
        get_logger().info("Baixando o modelo de embeddings %s para %s", MODEL_NAME, self._cache_dir)
        last_error: Optional[Exception] = None
        for _ in range(_DOWNLOAD_ATTEMPTS):
            fd, tmp_name = tempfile.mkstemp(dir=self._cache_dir, suffix=".part")
            tmp = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as out, urllib.request.urlopen(
                    MODEL_DOWNLOAD_URL, timeout=_DOWNLOAD_TIMEOUT_SECONDS
                ) as resp:
                    for block in iter(lambda: resp.read(1 << 20), b""):
                        out.write(block)
                if _sha256(tmp) != MODEL_SHA256:
                    raise ValueError("o arquivo baixado não confere com o SHA256 esperado (download corrompido)")
                tmp.replace(archive)
                return
            except Exception as e:  # rede instável ou arquivo corrompido: tenta de novo
                last_error = e
                tmp.unlink(missing_ok=True)
        raise RuntimeError(f"Não foi possível baixar o modelo de embeddings {MODEL_NAME}: {last_error}")

    def _ensure_model_files(self) -> Path:
        model_dir = self._cache_dir / _EXTRACTED_FOLDER
        if (model_dir / "model.onnx").is_file() and (model_dir / "tokenizer.json").is_file():
            return model_dir

        self._cache_dir.mkdir(parents=True, exist_ok=True)
        archive = self._cache_dir / _ARCHIVE_NAME
        if not archive.is_file() or _sha256(archive) != MODEL_SHA256:
            self._download_archive(archive)
        with tarfile.open(archive, "r:gz") as tar:
            if hasattr(tarfile, "data_filter"):
                tar.extractall(self._cache_dir, filter="data")
            else:  # Python < 3.11.4
                tar.extractall(self._cache_dir)
        # O pacote compactado (~80 MB) não é mais necessário depois de extraído
        archive.unlink(missing_ok=True)
        return model_dir

    def _load(self) -> None:
        with self._lock:
            if self._session is not None:
                return
            import onnxruntime as ort
            from tokenizers import Tokenizer

            model_dir = self._ensure_model_files()
            tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
            tokenizer.enable_truncation(max_length=_MAX_TOKENS)
            tokenizer.enable_padding(pad_id=0, pad_token="[PAD]", length=_MAX_TOKENS)

            options = ort.SessionOptions()
            options.log_severity_level = 3  # silencia avisos do onnxruntime
            options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            # CoreML é pior otimizado que a CPU para este modelo (mesma escolha do Chroma)
            providers = [p for p in ort.get_available_providers() if p != "CoreMLExecutionProvider"]
            self._session = ort.InferenceSession(
                str(model_dir / "model.onnx"), sess_options=options, providers=providers
            )
            self._tokenizer = tokenizer

    def __call__(self, input: Sequence[str]) -> np.ndarray:
        texts = list(input)
        if not texts:
            return np.zeros((0, 384), dtype=np.float32)
        self._load()
        batches: List[np.ndarray] = []
        for start in range(0, len(texts), _BATCH_SIZE):
            encoded = self._tokenizer.encode_batch(texts[start:start + _BATCH_SIZE])
            input_ids = np.array([e.ids for e in encoded], dtype=np.int64)
            attention_mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
            hidden = self._session.run(None, {
                "input_ids": input_ids,
                "attention_mask": attention_mask,
                "token_type_ids": np.zeros_like(input_ids),
            })[0]
            # Mean pooling ponderado pela máscara de atenção
            mask = attention_mask[..., np.newaxis].astype(np.float32)
            pooled = (hidden * mask).sum(axis=1) / np.clip(mask.sum(axis=1), 1e-9, None)
            batches.append(_normalize(pooled))
        return np.concatenate(batches)


_default_instance: Optional[DefaultEmbeddingFunction] = None
_default_lock = threading.Lock()


def get_default_embedding_function() -> DefaultEmbeddingFunction:
    """Instância única por processo: o modelo é carregado em memória uma só vez."""
    global _default_instance
    with _default_lock:
        if _default_instance is None:
            _default_instance = DefaultEmbeddingFunction()
        return _default_instance


class OllamaEmbeddingFunction:
    """Embeddings gerados pelo servidor Ollama local."""

    def __init__(self, url: str, model_name: str, timeout: int = 60) -> None:
        from ollama import Client

        base_url = url.rstrip("/")
        if base_url.endswith("/api/embeddings"):
            base_url = base_url[: -len("/api/embeddings")]
        self.url = base_url
        self.model_name = model_name
        self._client = Client(host=base_url, timeout=timeout)

    @staticmethod
    def name() -> str:
        return "ollama"

    def __call__(self, input: Sequence[str]) -> np.ndarray:
        texts = list(input)
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        response = self._client.embed(model=self.model_name, input=texts)
        return np.array(response["embeddings"], dtype=np.float32)
