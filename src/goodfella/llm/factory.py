"""
Fábrica de Provedores de LLM .
"""

from langchain_core.language_models.chat_models import BaseChatModel

from goodfella.core.config import load_config, get_api_key, DEFAULT_CONFIG
from goodfella.core.constants import DEFAULT_OLLAMA_MODEL, DEFAULT_OLLAMA_NUM_CTX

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
        from langchain_openai import ChatOpenAI
        api_key = get_api_key(config, "openai")
        if not api_key:
            raise ValueError("Chave de API da OpenAI não configurada. Use /setup ou defina a variável de ambiente correspondente.")
        model_name = models.get("openai", DEFAULT_CONFIG["models"]["openai"])
        if not model_name or not isinstance(model_name, str):
            raise ValueError("Modelo da OpenAI inválido ou vazio. Verifique 'models' no ~/.goodfella_config")
        return ChatOpenAI(api_key=api_key, model=model_name, streaming=True)
        
    elif provider == "gemini":
        import logging
        logging.getLogger("google_genai").setLevel(logging.ERROR)
        from langchain_google_genai import ChatGoogleGenerativeAI
        api_key = get_api_key(config, "gemini")
        if not api_key:
            raise ValueError("Chave de API do Gemini não configurada. Use /setup ou defina a variável de ambiente correspondente.")
        model_name = models.get("gemini", DEFAULT_CONFIG["models"]["gemini"])
        if not model_name or not isinstance(model_name, str):
            raise ValueError("Modelo do Gemini inválido ou vazio. Verifique 'models' no ~/.goodfella_config")
        return ChatGoogleGenerativeAI(google_api_key=api_key, model=model_name, streaming=True)
        
    elif provider == "anthropic":
        from langchain_anthropic import ChatAnthropic
        api_key = get_api_key(config, "anthropic")
        if not api_key:
            raise ValueError("Chave de API da Anthropic não configurada. Use /setup ou defina ANTHROPIC_API_KEY.")
        model_name = models.get("anthropic", DEFAULT_CONFIG["models"]["anthropic"])
        if not model_name or not isinstance(model_name, str):
            raise ValueError("Modelo da Anthropic inválido ou vazio. Verifique 'models' no ~/.goodfella_config")
        return ChatAnthropic(api_key=api_key, model_name=model_name, streaming=True)
        
    elif provider == "deepseek":
        from langchain_openai import ChatOpenAI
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
            streaming=True
        )
        
    else:
        # Fallback: Ollama
        from langchain_ollama import ChatOllama
        model_name = models.get("ollama", DEFAULT_OLLAMA_MODEL)
        if not model_name or not isinstance(model_name, str):
            raise ValueError("Modelo do Ollama inválido ou vazio. Verifique 'models' no ~/.goodfella_config")
        num_ctx = config.get("ollama_num_ctx", DEFAULT_OLLAMA_NUM_CTX)
        if not isinstance(num_ctx, int) or isinstance(num_ctx, bool) or num_ctx <= 0:
            num_ctx = DEFAULT_OLLAMA_NUM_CTX
        return ChatOllama(model=model_name, num_ctx=num_ctx)
