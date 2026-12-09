"""
Janela de contexto do modelo ativo, para avisar antes de mandar um prompt que não cabe.

Ollama: o num_ctx configurado (o excedente é cortado em silêncio). Nuvem: o limite conhecido da
família do modelo (a API recusa o pedido, e o aviso evita a espera e o custo). O usuário pode
informar o valor de qualquer modelo em "context_windows" no ~/.goodfella_config:

    "context_windows": {"meu-modelo-custom": 32000}
"""

from typing import Any, Dict, Optional, Sequence

from goodfella.core.config import get_ollama_num_ctx

# Prefixo do nome do modelo -> janela em tokens. O prefixo mais longo que casar vence.
# Valores conservadores: errar para menos gera um aviso a mais; para mais, um erro da API.
KNOWN_CONTEXT_WINDOWS: Dict[str, int] = {
    "gpt-4o": 128_000,
    "gpt-4-turbo": 128_000,
    "gpt-4.1": 1_000_000,
    "gpt-5": 400_000,
    "o1": 200_000,
    "o3": 200_000,
    "o4": 200_000,
    "claude-": 200_000,
    "gemini-": 1_000_000,
    "deepseek-": 128_000,
}

CHARS_PER_TOKEN = 4  # estimativa usada em toda a CLI (sem tokenizer do provedor)


def estimate_tokens(text_or_length: Any) -> int:
    length = text_or_length if isinstance(text_or_length, int) else len(str(text_or_length))
    return length // CHARS_PER_TOKEN


def get_context_window(config: Dict[str, Any]) -> Optional[int]:
    """Janela de contexto do modelo ativo em tokens, ou None quando é desconhecida."""
    provider = str(config.get("provider", "ollama")).lower()
    model = str((config.get("models") or {}).get(provider, "") or "")

    overrides = config.get("context_windows")
    if isinstance(overrides, dict):
        value = overrides.get(model)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value

    if provider == "ollama":
        return get_ollama_num_ctx(config)

    matches = [prefix for prefix in KNOWN_CONTEXT_WINDOWS if model.lower().startswith(prefix)]
    if not matches:
        return None
    return KNOWN_CONTEXT_WINDOWS[max(matches, key=len)]


def prompt_tokens(texts: Sequence[str]) -> int:
    return sum(estimate_tokens(t) for t in texts)
