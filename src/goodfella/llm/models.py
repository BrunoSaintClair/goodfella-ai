"""
Descoberta de modelos para o /setup: em vez de pedir que o usuário digite o nome exato do modelo,
pergunta ao provedor quais existem (Ollama: os instalados; nuvem: os liberados para a chave).

Toda falha (servidor fora do ar, chave inválida, SDK ausente, rede) devolve None: o /setup volta
a pedir o nome digitado, como antes. O motivo vai para o log.
"""

from typing import Callable, Iterator, List, Optional, Tuple

from goodfella.core.logs import get_logger

LIST_TIMEOUT_SECONDS = 10

# OpenAI: a lista traz também embeddings, áudio, imagem e moderação, que não servem para chat
_OPENAI_CHAT_PREFIXES = ("gpt-", "o1", "o3", "o4", "chatgpt-")
_OPENAI_NON_CHAT_MARKERS = (
    "audio", "realtime", "tts", "transcribe", "image", "embedding", "moderation",
    "search", "instruct", "dall-e", "whisper", "davinci", "babbage",
)


def _ollama_client(host: Optional[str] = None):
    from ollama import Client

    # Sem host, o cliente usa OLLAMA_HOST ou localhost:11434, como o ChatOllama
    return Client(host=host, timeout=LIST_TIMEOUT_SECONDS) if host else Client(timeout=LIST_TIMEOUT_SECONDS)


def list_ollama_models(host: Optional[str] = None) -> Optional[List[str]]:
    try:
        response = _ollama_client(host).list()
        return sorted({m.model for m in response.models if m.model})
    except Exception as e:
        get_logger().info("Não foi possível listar os modelos do Ollama: %s", e)
        return None


def pull_ollama_model(
    name: str,
    on_progress: Optional[Callable[[str, Optional[int], Optional[int]], None]] = None,
    host: Optional[str] = None,
) -> None:
    """Baixa um modelo no Ollama. on_progress(status, concluído, total) a cada atualização."""
    from ollama import Client

    client = Client(host=host) if host else Client()  # sem timeout: o download pode levar minutos
    stream: Iterator = client.pull(name, stream=True)
    for update in stream:
        if on_progress:
            on_progress(update.status or "", update.completed, update.total)


def _list_openai_compatible(api_key: str, base_url: Optional[str], only_chat: bool) -> List[str]:
    from openai import OpenAI

    client = OpenAI(api_key=api_key, base_url=base_url, timeout=LIST_TIMEOUT_SECONDS, max_retries=0)
    ids = [m.id for m in client.models.list()]
    if only_chat:
        ids = [
            i for i in ids
            if i.startswith(_OPENAI_CHAT_PREFIXES) and not any(marker in i for marker in _OPENAI_NON_CHAT_MARKERS)
        ]
    return ids


def _list_anthropic(api_key: str) -> List[str]:
    from anthropic import Anthropic

    client = Anthropic(api_key=api_key, timeout=LIST_TIMEOUT_SECONDS, max_retries=0)
    return [m.id for m in client.models.list(limit=100)]


def _list_gemini(api_key: str) -> List[str]:
    from google import genai

    client = genai.Client(api_key=api_key)
    names = []
    for model in client.models.list():
        actions = getattr(model, "supported_actions", None) or []
        if actions and "generateContent" not in actions:
            continue  # embeddings, imagem etc.
        name = (model.name or "").removeprefix("models/")
        if name:
            names.append(name)
    return names


_LISTERS = {
    "openai": lambda key: _list_openai_compatible(key, None, only_chat=True),
    "deepseek": lambda key: _list_openai_compatible(key, "https://api.deepseek.com", only_chat=False),
    "anthropic": _list_anthropic,
    "gemini": _list_gemini,
}


def list_provider_models(provider: str, api_key: str = "") -> Optional[List[str]]:
    """Modelos disponíveis no provedor (ordenados), ou None se não foi possível consultar."""
    provider = provider.lower()
    if provider == "ollama":
        return list_ollama_models()
    lister = _LISTERS.get(provider)
    if lister is None or not api_key:
        return None
    try:
        models = sorted(set(lister(api_key)), reverse=provider != "deepseek")  # mais novos primeiro
        return models or None
    except Exception as e:
        get_logger().info("Não foi possível listar os modelos de %s: %s", provider, e)
        return None


def split_model_name(name: str) -> Tuple[str, str]:
    """Ollama: "qwen2.5-coder" e "qwen2.5-coder:latest" são o mesmo modelo."""
    base, _, tag = name.partition(":")
    return base, tag or "latest"


def is_ollama_model_installed(name: str, installed: List[str]) -> bool:
    return split_model_name(name) in {split_model_name(m) for m in installed}
