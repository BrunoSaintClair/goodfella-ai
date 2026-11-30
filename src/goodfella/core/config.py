"""
Gerenciamento de configuração global do projeto Goodfella.
"""

import copy
import json
import os
from pathlib import Path
from typing import Any, Dict

from goodfella.core.constants import DEFAULT_EMBEDDING_MODEL, DEFAULT_OLLAMA_NUM_CTX, MAX_INDEXED_FILES

CONFIG_FILE_NAME = ".goodfella_config"

DEFAULT_CONFIG = {
    "provider": "Ollama",
    "ollama_num_ctx": DEFAULT_OLLAMA_NUM_CTX,
    "max_index_files": MAX_INDEXED_FILES,
    # Embeddings do RAG. "default" = modelo ONNX embutido do Chroma (baixado na 1ª execução);
    # "ollama" = 100% local via Ollama (requer `ollama pull <model>`).
    "embedding": {
        "provider": "default",
        "model": DEFAULT_EMBEDDING_MODEL,
        "url": "http://localhost:11434",
    },
    "models": {
        "ollama": "qwen2.5-coder:1.5b",
        "openai": "gpt-4o",
        "gemini": "gemini-2.5-pro",
        "anthropic": "claude-sonnet-5-5",
        "deepseek": "deepseek-chat"
    },
    "api_keys": {
        "openai": "",
        "gemini": "",
        "anthropic": "",
        "deepseek": ""
    }
}

GLOBAL_RULES_DIR_NAME = ".goodfella_rules"

def get_global_rules_dir() -> Path:
    """
    Retorna o diretório de regras globais (~/.goodfella_rules).

    Não pode ficar dentro de ~/.goodfella_config, pois este é um arquivo JSON.
    """
    return Path.home() / GLOBAL_RULES_DIR_NAME

API_KEY_ENV_VARS = {
    "openai": ("OPENAI_API_KEY",),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "deepseek": ("DEEPSEEK_API_KEY",),
}

def get_api_key(config: Dict[str, Any], provider: str) -> str:
    """
    Resolve a chave de API do provedor. Variáveis de ambiente têm precedência
    sobre o ~/.goodfella_config, permitindo não gravar a chave em disco.
    """
    for var in API_KEY_ENV_VARS.get(provider, ()):
        value = os.environ.get(var, "").strip()
        if value:
            return value
    return str((config.get("api_keys") or {}).get(provider, "") or "")

def get_ollama_num_ctx(config: Dict[str, Any]) -> int:
    """
    Janela de contexto do Ollama validada: valores ausentes, não inteiros ou
    não positivos caem no padrão em vez de quebrar quem os consome.
    """
    num_ctx = config.get("ollama_num_ctx", DEFAULT_OLLAMA_NUM_CTX)
    if not isinstance(num_ctx, int) or isinstance(num_ctx, bool) or num_ctx <= 0:
        return DEFAULT_OLLAMA_NUM_CTX
    return num_ctx

def get_config_path() -> Path:
    """
    Retorna o caminho absoluto do arquivo de configuração global.
    """
    return Path.home() / CONFIG_FILE_NAME

def load_config() -> Dict[str, Any]:
    """
    Carrega as configurações globais do arquivo ~/.goodfella_config.
    Se o arquivo não existir ou for inválido, retorna o fallback (Ollama).
    """
    config_path = get_config_path()
    
    if not config_path.exists():
        return copy.deepcopy(DEFAULT_CONFIG)
        
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            user_config = json.load(f)
            
            # Merge simples para garantir chaves padrão
            merged_config = copy.deepcopy(DEFAULT_CONFIG)
            merged_config.update(user_config)
            
            # Merge profundo dos sub-dicionários (models, api_keys e embedding)
            for sub_key in ["models", "api_keys", "embedding"]:
                if sub_key in user_config and isinstance(user_config[sub_key], dict):
                    merged_sub = copy.deepcopy(DEFAULT_CONFIG[sub_key])
                    merged_sub.update(user_config[sub_key])
                    merged_config[sub_key] = merged_sub
                
            return merged_config
    except (json.JSONDecodeError, IOError):
        # Em caso de falha de leitura ou JSON corrompido, evita quebrar a aplicação
        return copy.deepcopy(DEFAULT_CONFIG)

def save_config(config: Dict[str, Any]) -> None:
    """
    Salva o dicionário de configurações no arquivo global ~/.goodfella_config.
    """
    config_path = get_config_path()
    
    # O arquivo contém API keys: cria com permissão 0600 (somente o dono lê/escreve)
    fd = os.open(config_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=4, ensure_ascii=False)
    try:
        os.chmod(config_path, 0o600)  # corrige arquivos criados antes com permissão frouxa
    except OSError:
        pass
