"""
Funções de embedding do RAG.

- Padrão: multilingual-e5-small (ONNX quantizado em int8), rodando localmente com
  onnxruntime + tokenizers. Multilíngue: perguntas em português encontram código com nomes
  em inglês. O all-MiniLM-L6-v2, usado antes, só entendia inglês: numa avaliação com perguntas
  em português sobre o próprio Goodfella, o arquivo certo vinha entre os 3 primeiros trechos
  em 6 de 12 perguntas; com o e5, em 11 de 12, na mesma velocidade.
- Ollama: delega ao servidor local (`ollama pull <modelo>`).

O e5 foi treinado com prefixos: "query: " na pergunta e "passage: " no texto indexado. Por isso
a função expõe embed_query e embed_documents; o banco escolhe o método conforme o uso.

onnxruntime e tokenizers são importados só quando o modelo é usado pela primeira vez,
para não pesar na inicialização da CLI.
"""

import hashlib
import os
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import Callable, List, Optional, Sequence

import numpy as np

from goodfella.core.logs import get_logger

MODEL_NAME = "multilingual-e5-small"
# Revisão fixa do repositório: o arquivo de uma URL "main" pode mudar sem aviso
_MODEL_REPO_URL = "https://huggingface.co/Xenova/multilingual-e5-small/resolve/761b726dd34fb83930e26aab4e9ac3899aa1fa78"
# Arquivo local -> (caminho no repositório, SHA256)
MODEL_FILES = {
    "model.onnx": ("onnx/model_quantized.onnx", "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193"),
    "tokenizer.json": ("tokenizer.json", "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"),
}
# Resolvido na importação (os testes trocam Path.home() depois e devem continuar usando o cache real)
_CACHE_ROOT = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
MODEL_CACHE_DIR = _CACHE_ROOT / "goodfella" / "models" / MODEL_NAME
_DOWNLOAD_ATTEMPTS = 3
_DOWNLOAD_TIMEOUT_SECONDS = 60

DIMENSIONS = 384
_MAX_TOKENS = 512
QUERY_PREFIX = "query: "
DOCUMENT_PREFIX = "passage: "


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# (arquivo, bytes baixados, total em bytes ou None quando o servidor não informa)
ProgressCallback = Callable[[str, int, Optional[int]], None]


def _normalize(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms[norms == 0] = 1e-12
    return (vectors / norms).astype(np.float32)


class DefaultEmbeddingFunction:
    """Embedding padrão (multilingual-e5-small, 384 dimensões), baixado na primeira execução."""

    def __init__(self, cache_dir: Optional[Path] = None) -> None:
        self._cache_dir = Path(cache_dir) if cache_dir else MODEL_CACHE_DIR
        self._lock = threading.Lock()
        self._session = None
        self._tokenizer = None
        self._input_names: frozenset = frozenset()

    @staticmethod
    def name() -> str:
        return "default"

    def _download(self, remote_path: str, dest: Path, sha256: str, on_progress: Optional[ProgressCallback] = None) -> None:
        url = f"{_MODEL_REPO_URL}/{remote_path}"
        last_error: Optional[Exception] = None
        for _ in range(_DOWNLOAD_ATTEMPTS):
            fd, tmp_name = tempfile.mkstemp(dir=self._cache_dir, suffix=".part")
            tmp = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as out, urllib.request.urlopen(url, timeout=_DOWNLOAD_TIMEOUT_SECONDS) as resp:
                    length = resp.headers.get("Content-Length") if getattr(resp, "headers", None) else None
                    total = int(length) if length and str(length).isdigit() else None
                    done = 0
                    for block in iter(lambda: resp.read(1 << 20), b""):
                        out.write(block)
                        done += len(block)
                        if on_progress:
                            on_progress(dest.name, done, total)
                if _sha256(tmp) != sha256:
                    raise ValueError("o arquivo baixado não confere com o SHA256 esperado (download corrompido)")
                tmp.replace(dest)
                return
            except Exception as e:  # rede instável ou arquivo corrompido: tenta de novo
                last_error = e
                tmp.unlink(missing_ok=True)
        raise RuntimeError(f"Não foi possível baixar o modelo de embeddings {MODEL_NAME} ({dest.name}): {last_error}")

    def is_downloaded(self) -> bool:
        # O arquivo só chega ao destino depois de conferido (ver _download): se existe, está íntegro
        return all((self._cache_dir / name).is_file() for name in MODEL_FILES)

    def _ensure_model_files(self, on_progress: Optional[ProgressCallback] = None) -> Path:
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        for local_name, (remote_path, sha256) in MODEL_FILES.items():
            dest = self._cache_dir / local_name
            if not dest.is_file():
                get_logger().info("Baixando %s do modelo de embeddings %s para %s", local_name, MODEL_NAME, self._cache_dir)
                self._download(remote_path, dest, sha256, on_progress)
        return self._cache_dir

    def download(self, on_progress: Optional[ProgressCallback] = None) -> None:
        """Baixa o modelo agora (com progresso), em vez de na primeira busca do RAG."""
        with self._lock:
            self._ensure_model_files(on_progress)

    def _load(self) -> None:
        with self._lock:
            if self._session is not None:
                return
            import onnxruntime as ort
            from tokenizers import Tokenizer

            model_dir = self._ensure_model_files()
            tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
            tokenizer.enable_truncation(max_length=_MAX_TOKENS)
            tokenizer.no_padding()

            options = ort.SessionOptions()
            options.log_severity_level = 3  # silencia avisos do onnxruntime
            options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            # CoreML é pior otimizado que a CPU para este tipo de modelo
            providers = [p for p in ort.get_available_providers() if p != "CoreMLExecutionProvider"]
            session = ort.InferenceSession(str(model_dir / "model.onnx"), sess_options=options, providers=providers)
            self._input_names = frozenset(i.name for i in session.get_inputs())
            self._tokenizer = tokenizer
            self._session = session

    def _embed(self, texts: List[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, DIMENSIONS), dtype=np.float32)
        self._load()
        # Um texto por vez, sem preenchimento. No modelo quantizado (int8 dinâmico) a escala é
        # calculada sobre o tensor inteiro: em lote, o vetor de um trecho mudaria conforme os
        # vizinhos de lote e o tamanho do preenchimento. Sem lote o resultado é determinístico
        # e ainda mais rápido (no próprio Goodfella: 14,8 s contra 25,7 s com lotes de 32).
        pooled = np.empty((len(texts), DIMENSIONS), dtype=np.float32)
        for i, encoded in enumerate(self._tokenizer.encode_batch(texts)):
            input_ids = np.array([encoded.ids], dtype=np.int64)
            feed = {"input_ids": input_ids, "attention_mask": np.ones_like(input_ids)}
            if "token_type_ids" in self._input_names:
                feed["token_type_ids"] = np.zeros_like(input_ids)
            pooled[i] = self._session.run(None, feed)[0][0].mean(axis=0)  # mean pooling
        return _normalize(pooled)

    def embed_documents(self, input: Sequence[str]) -> np.ndarray:
        return self._embed([DOCUMENT_PREFIX + t for t in input])

    def embed_query(self, input: Sequence[str]) -> np.ndarray:
        return self._embed([QUERY_PREFIX + t for t in input])

    def __call__(self, input: Sequence[str]) -> np.ndarray:
        return self.embed_documents(input)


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
