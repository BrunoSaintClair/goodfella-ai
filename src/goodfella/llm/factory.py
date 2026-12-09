"""
Fábrica de Provedores de LLM .
"""

import importlib
import importlib.util
from typing import Optional

from langchain_core.language_models.chat_models import BaseChatModel

from goodfella.core.config import load_config, get_api_key, get_ollama_num_ctx, DEFAULT_CONFIG
from goodfella.core.constants import DEFAULT_OLLAMA_MODEL

# Provedores pagos são extras opcionais (pip install "goodfella[openai]"), para que quem usa só o
# Ollama não instale os SDKs de todos. provedor -> (módulo python, pacote pip, extra do goodfella)
OPTIONAL_PROVIDERS = {
    "openai": ("langchain_openai", "langchain-openai", "openai"),
    "deepseek": ("langchain_openai", "langchain-openai", "deepseek"),
    "gemini": ("langchain_google_genai", "langchain-google-genai", "gemini"),
    "anthropic": ("langchain_anthropic", "langchain-anthropic", "anthropic"),
}

class ProviderNotInstalledError(ValueError):
    """O pacote de integração do provedor escolhido não está instalado."""

def is_provider_installed(provider: str) -> bool:
    """Ollama sempre está disponível; os demais dependem do extra correspondente."""
    spec = OPTIONAL_PROVIDERS.get(provider.lower())
    return spec is None or importlib.util.find_spec(spec[0]) is not None

def provider_install_hint(provider: str) -> Optional[str]:
    """Comandos para instalar o suporte ao provedor (None se não houver o que instalar)."""
    spec = OPTIONAL_PROVIDERS.get(provider.lower())
    if spec is None:
        return None
    _, package, extra = spec
    return f'pipx inject goodfella {package}  (ou: pip install "goodfella[{extra}]")'

def _import_provider(provider: str):
    """Importa o módulo do provedor, trocando o ImportError genérico por instruções de instalação."""
    module_name = OPTIONAL_PROVIDERS[provider][0]
    try:
        return importlib.import_module(module_name)
    except ImportError as e:
        # Só o pacote ausente vira a mensagem amigável; outros erros de import continuam visíveis
        if (e.name or "").split(".")[0] != module_name:
            raise
        raise ProviderNotInstalledError(
            f"Suporte ao provedor {provider} não instalado. Instale com: {provider_install_hint(provider)}"
        ) from e

def get_llm() -> BaseChatModel:
    """
    Constrói e retorna a instância do modelo de linguagem (LangChain ChatModel)
    com base na configuração ativa global.
    Assegura que os modelos sejam instanciados com suporte a streaming 
    para uma melhor UX no terminal.
    """
    config = load_config()
    provider = str(config.get("provider", "Ollama")).lower()
    models = config.get("models", {})
    
    if provider == "openai":
        ChatOpenAI = _import_provider("openai").ChatOpenAI
        api_key = get_api_key(config, "openai")
        if not api_key:
            raise ValueError("Chave de API da OpenAI não configurada. Use /setup ou defina a variável de ambiente correspondente.")
        model_name = models.get("openai", DEFAULT_CONFIG["models"]["openai"])
        if not model_name or not isinstance(model_name, str):
            raise ValueError("Modelo da OpenAI inválido ou vazio. Verifique 'models' no ~/.goodfella_config")
        # stream_usage: sem ele a OpenAI não informa os tokens usados em respostas por stream
        return ChatOpenAI(api_key=api_key, model=model_name, streaming=True, stream_usage=True)
        
    elif provider == "gemini":
        import logging
        logging.getLogger("google_genai").setLevel(logging.ERROR)
        ChatGoogleGenerativeAI = _import_provider("gemini").ChatGoogleGenerativeAI
        api_key = get_api_key(config, "gemini")
        if not api_key:
            raise ValueError("Chave de API do Gemini não configurada. Use /setup ou defina a variável de ambiente correspondente.")
        model_name = models.get("gemini", DEFAULT_CONFIG["models"]["gemini"])
        if not model_name or not isinstance(model_name, str):
            raise ValueError("Modelo do Gemini inválido ou vazio. Verifique 'models' no ~/.goodfella_config")
        return ChatGoogleGenerativeAI(google_api_key=api_key, model=model_name, streaming=True)
        
    elif provider == "anthropic":
        ChatAnthropic = _import_provider("anthropic").ChatAnthropic
        api_key = get_api_key(config, "anthropic")
        if not api_key:
            raise ValueError("Chave de API da Anthropic não configurada. Use /setup ou defina ANTHROPIC_API_KEY.")
        model_name = models.get("anthropic", DEFAULT_CONFIG["models"]["anthropic"])
        if not model_name or not isinstance(model_name, str):
            raise ValueError("Modelo da Anthropic inválido ou vazio. Verifique 'models' no ~/.goodfella_config")
        return ChatAnthropic(api_key=api_key, model_name=model_name, streaming=True)
        
    elif provider == "deepseek":
        ChatOpenAI = _import_provider("deepseek").ChatOpenAI
        api_key = get_api_key(config, "deepseek")
        if not api_key:
            raise ValueError("Chave de API do DeepSeek não configurada. Use /setup ou defina DEEPSEEK_API_KEY.")
        model_name = models.get("deepseek", DEFAULT_CONFIG["models"]["deepseek"])
        if not model_name or not isinstance(model_name, str):
            raise ValueError("Modelo do DeepSeek inválido ou vazio. Verifique 'models' no ~/.goodfella_config")
        return ChatOpenAI(
            api_key=api_key,
            base_url="https://api.deepseek.com",
            model=model_name,
            streaming=True,
            stream_usage=True,
        )
        
    else:
        # Fallback: Ollama
        from langchain_ollama import ChatOllama
        model_name = models.get("ollama", DEFAULT_OLLAMA_MODEL)
        if not model_name or not isinstance(model_name, str):
            raise ValueError("Modelo do Ollama inválido ou vazio. Verifique 'models' no ~/.goodfella_config")
        return ChatOllama(model=model_name, num_ctx=get_ollama_num_ctx(config))
