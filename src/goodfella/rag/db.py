"""
Configuração do banco de dados vetorial embutido (SQLite + numpy, ver rag/store.py).
"""

import hashlib
import re
import shutil
from pathlib import Path
from typing import Optional, Union

from goodfella.core.config import load_config, DEFAULT_CONFIG
from goodfella.core.constants import LEGACY_CHROMA_DIR, VECTOR_DB_DIR
from goodfella.core.env import GOODFELLA_DIR
from goodfella.core.logs import get_logger
from goodfella.rag.embeddings import OllamaEmbeddingFunction
from goodfella.rag.store import Collection, VectorStore

def get_db_path(workspace_dir: Union[Path, str, None] = None) -> Path:
    """
    Retorna o caminho absoluto onde o banco vetorial persistirá os dados:
    <workspace>/.goodfella/vector_db (workspace padrão = diretório atual).
    O banco fica junto do workspace indexado, como o histórico e o registro de arquivos ignorados.
    """
    base = Path.cwd() if workspace_dir is None else Path(workspace_dir).absolute()
    return base / GOODFELLA_DIR / VECTOR_DB_DIR

def _remove_legacy_chroma_db(db_path: Path) -> None:
    """
    Versões anteriores guardavam o índice no formato do ChromaDB (.goodfella/chroma_db),
    que o banco atual não lê. É só um cache: o sync reindexa o projeto no novo banco
    (o modelo de embeddings é o mesmo), então a pasta antiga vira espaço desperdiçado.
    """
    legacy = db_path.parent / LEGACY_CHROMA_DIR
    if legacy.is_dir() and not legacy.is_symlink():
        try:
            shutil.rmtree(legacy)
            get_logger().info("Índice antigo do ChromaDB removido (%s); o projeto será reindexado.", legacy)
        except OSError as e:
            get_logger().warning("Não foi possível remover o índice antigo do ChromaDB (%s): %s", legacy, e)

def get_client(workspace_dir: Union[Path, str, None] = None) -> VectorStore:
    """
    Abre e retorna o banco vetorial persistente do workspace informado (padrão: diretório atual).
    """
    db_path = get_db_path(workspace_dir)
    _remove_legacy_chroma_db(db_path)
    return VectorStore(db_path)

BASE_COLLECTION_NAME = "goodfella_codebase"

def get_embedding_settings() -> dict:
    """Configuração de embeddings ativa (provider/model/url), com padrões seguros."""
    cfg = load_config().get("embedding")
    cfg = cfg if isinstance(cfg, dict) else {}
    defaults = DEFAULT_CONFIG["embedding"]
    return {
        "provider": str(cfg.get("provider") or defaults["provider"]).lower(),
        "model": str(cfg.get("model") or defaults["model"]),
        "url": str(cfg.get("url") or defaults["url"]),
    }

def get_collection_name() -> str:
    """
    Nome da coleção ativa. Embeddings diferentes geram vetores incompatíveis
    (dimensões distintas), então cada configuração usa a sua própria coleção.
    """
    settings = get_embedding_settings()
    if settings["provider"] == "ollama":
        model = settings["model"]
        safe_model = re.sub(r"[^A-Za-z0-9._-]", "-", model)
        if len(safe_model) <= 30 and safe_model[-1:].isalnum():
            # Nome legível, mantido estável entre versões
            return f"{BASE_COLLECTION_NAME}__ollama_{safe_model}"
        # Nomes longos (truncados) ou terminados em símbolo recebem um hash do nome original:
        # evita colisão entre modelos com o mesmo prefixo e mantém nome curto e com final alfanumérico
        digest = hashlib.sha1(model.encode("utf-8")).hexdigest()[:8]
        return f"{BASE_COLLECTION_NAME}__ollama_{safe_model[:26]}-{digest}"
    return BASE_COLLECTION_NAME

def get_embedding_function():
    """
    Retorna a função de embedding configurada, ou None para usar o padrão (all-MiniLM-L6-v2 em ONNX).
    """
    settings = get_embedding_settings()
    if settings["provider"] == "ollama":
        return OllamaEmbeddingFunction(url=settings["url"], model_name=settings["model"])
    return None

def get_collection(client: VectorStore, collection_name: Optional[str] = None) -> Collection:
    """
    Retorna a coleção principal de vetores ou cria uma nova se não existir.
    """
    kwargs = {}
    embedding_function = get_embedding_function()
    if embedding_function is not None:
        kwargs["embedding_function"] = embedding_function
    return client.get_or_create_collection(
        name=collection_name or get_collection_name(),
        metadata={"hnsw:space": "cosine"},  # Usa similaridade de cosseno, melhor para texto/código
        **kwargs,
    )
