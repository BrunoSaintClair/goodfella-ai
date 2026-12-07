"""
Configuração do banco de dados vetorial embutido (ChromaDB).
"""

import hashlib
import re
from pathlib import Path
from typing import Optional, Union
import chromadb
from chromadb.config import Settings

from goodfella.core.config import load_config, DEFAULT_CONFIG
from goodfella.core.env import GOODFELLA_DIR

def get_db_path(workspace_dir: Union[Path, str, None] = None) -> Path:
    """
    Retorna o caminho absoluto onde o ChromaDB persistirá os dados:
    <workspace>/.goodfella/chroma_db (workspace padrão = diretório atual).
    O banco fica junto do workspace indexado, como o histórico e o registro de arquivos ignorados.
    """
    base = Path.cwd() if workspace_dir is None else Path(workspace_dir).absolute()
    return base / GOODFELLA_DIR / "chroma_db"

def get_client(workspace_dir: Union[Path, str, None] = None) -> chromadb.PersistentClient:
    """
    Inicializa e retorna o cliente ChromaDB em modo embutido e persistente,
    usando o banco do workspace informado (padrão: diretório atual).
    """
    db_path = get_db_path(workspace_dir)
    
    # Garante que os diretórios necessários existem antes de invocar o Chroma
    db_path.mkdir(parents=True, exist_ok=True)
    
    client = chromadb.PersistentClient(
        path=str(db_path),
        settings=Settings(
            anonymized_telemetry=False,
            is_persistent=True
        )
    )
    return client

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
            # Nome legível, mantido como antes para preservar coleções já existentes
            return f"{BASE_COLLECTION_NAME}__ollama_{safe_model}"
        # Nomes longos (truncados) ou terminados em símbolo recebem um hash do nome original:
        # evita colisão entre modelos com o mesmo prefixo e garante final alfanumérico (exigido pelo Chroma)
        digest = hashlib.sha1(model.encode("utf-8")).hexdigest()[:8]
        return f"{BASE_COLLECTION_NAME}__ollama_{safe_model[:26]}-{digest}"
    return BASE_COLLECTION_NAME

def get_embedding_function():
    """
    Retorna a função de embedding configurada, ou None para usar o padrão do Chroma.
    """
    settings = get_embedding_settings()
    if settings["provider"] == "ollama":
        from chromadb.utils.embedding_functions import OllamaEmbeddingFunction
        return OllamaEmbeddingFunction(url=settings["url"], model_name=settings["model"])
    return None

def get_collection(client: chromadb.PersistentClient, collection_name: Optional[str] = None):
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
