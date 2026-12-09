"""
Entry point principal do Goodfella CLI.

Este módulo contém a função `main()` que é registrada como console_script
no pyproject.toml, permitindo invocar o Goodfella diretamente via terminal:

    $ goodfella

"""


import re
import sys
import time
from rich.markup import escape
from rich.prompt import Confirm
import logging
import warnings
import atexit
from pathlib import Path
from typing import Any, Optional

try:
    import readline
except ImportError:
    readline = None

# Suprime warnings e logs de bibliotecas de terceiros (ChromaDB, Langchain, Google GenAI, etc)
warnings.filterwarnings("ignore")
logging.getLogger("chromadb").setLevel(logging.ERROR)
logging.getLogger("httpx").setLevel(logging.ERROR)
logging.getLogger("google_genai").setLevel(logging.ERROR)

from langchain_core.messages import SystemMessage, HumanMessage

from goodfella.core.env import init_environment, unsafe_workspace_reason
from goodfella.rag.sync import WorkspaceTooLargeError
from goodfella.core.config import load_config, get_ollama_num_ctx
from goodfella.core.logs import get_logger
from goodfella.rag.chunker import run_indexing_pipeline
from goodfella.rag.db import get_client, get_collection
from goodfella.knowledge.rules import sync_rules
from goodfella.llm.factory import get_llm
from goodfella.llm.memory import load_history, save_message, clear_history
from goodfella.cli.ui import console, show_spinner, show_timer_spinner
from goodfella.cli.commands import handle_setup, handle_status, handle_refresh, handle_rebuild, handle_help, handle_review, handle_deep_review, handle_rule_add

_readline_initialized = False

def setup_readline(history_file: Optional[Path] = None, force: bool = False) -> None:
    """Configura o GNU readline para suporte a navegação de histórico via setas (Up/Down)."""
    global _readline_initialized
    if not readline or (_readline_initialized and not force):
        return
    _readline_initialized = True

    if history_file is None:
        history_file = Path.home() / ".goodfella_history"

    try:
        if history_file.exists():
            readline.read_history_file(str(history_file))
    except Exception as e:
        get_logger().debug("Não foi possível ler o histórico do readline: %s", e)

    try:
        readline.set_history_length(1000)
    except Exception as e:
        get_logger().debug("Não foi possível definir o tamanho do histórico do readline: %s", e)

    atexit.register(save_readline_history, history_file)

def save_readline_history(history_file: Optional[Path] = None) -> None:
    """Salva o histórico atual do readline no arquivo especificado."""
    if not readline:
        return
    if history_file is None:
        history_file = Path.home() / ".goodfella_history"
    try:
        readline.write_history_file(str(history_file))
    except Exception as e:
        get_logger().debug("Não foi possível salvar o histórico do readline: %s", e)

def extract_chunk_text(content: Any) -> str:
    """Extrai texto normalizado de um chunk do LLM, suportando strings e listas de blocos."""
    if isinstance(content, str):
        return content
    elif isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                parts.append(item.get("text", ""))
        return "".join(parts)
    return str(content) if content is not None else ""

def warn_if_context_exceeded(messages: list) -> None:
    """Avisa quando o prompt estimado excede a janela de contexto do Ollama (o excedente seria cortado em silêncio)."""
    config = load_config()
    if str(config.get("provider", "Ollama")).lower() != "ollama":
        return
    num_ctx = get_ollama_num_ctx(config)
    approx_tokens = sum(len(extract_chunk_text(m.content)) for m in messages) // 4
    if approx_tokens > num_ctx:
        console.print(
            f"[warning]⚠️  O prompt tem ~{approx_tokens} tokens, acima da janela de contexto configurada "
            f"({num_ctx}). O modelo local pode ignorar parte do conteúdo. "
            "Aumente 'ollama_num_ctx' em ~/.goodfella_config, revise menos arquivos ou use um provedor em nuvem.[/warning]"
        )

# Fragmentos de mensagem usados como último recurso, quando o tipo da exceção não basta.
_CONNECTION_ERROR_HINTS = (
    "connection refused", "errno 111", "winerror 10061", "actively refused",
    "failed to connect", "connecterror", "connection error",
)
_CONNECTION_ERROR_TYPE_NAMES = {"ConnectError", "ConnectTimeout", "APIConnectionError"}

def is_connection_error(error: BaseException) -> bool:
    """
    Detecta falha de conexão com o provedor pelo tipo da exceção (e de suas causas encadeadas),
    pois a mensagem varia entre bibliotecas e sistemas operacionais
    (ex: o cliente do Ollama lança ConnectionError("Failed to connect to Ollama..."),
    o httpx no Windows reporta "WinError 10061").
    """
    seen = set()
    current: Optional[BaseException] = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ConnectionError):
            return True
        if any(cls.__name__ in _CONNECTION_ERROR_TYPE_NAMES for cls in type(current).__mro__):
            return True
        if any(hint in str(current).lower() for hint in _CONNECTION_ERROR_HINTS):
            return True
        current = current.__cause__ or current.__context__
    return False

def _http_status(error: BaseException) -> Optional[int]:
    """Status HTTP exposto pelos SDKs (openai/anthropic/ollama: status_code; httpx: response.status_code)."""
    candidates = (
        getattr(error, "status_code", None),
        getattr(getattr(error, "response", None), "status_code", None),
        getattr(error, "code", None),
    )
    for value in candidates:
        if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
            return value
    return None

def classify_llm_error(error: BaseException) -> str:
    """
    Classifica a falha do provedor em: connection, auth, rate_limit, not_found ou unknown.
    Prioriza dados estruturados (tipo, status HTTP, nome da classe); no texto, códigos só
    contam como palavra inteira, para "4013 tokens" não virar erro 401.
    """
    if is_connection_error(error):
        return "connection"

    status = _http_status(error)
    if status in (401, 403):
        return "auth"
    if status == 429:
        return "rate_limit"
    if status == 404:
        return "not_found"

    class_names = " ".join(cls.__name__.lower() for cls in type(error).__mro__)
    text = f"{class_names} {str(error).lower()}"
    if re.search(r"authenticationerror|permissiondeniederror|\bunauthorized\b|\b401\b|invalid api key|invalid x-api-key", text):
        return "auth"
    if re.search(r"ratelimiterror|resourceexhausted|\btoo many requests\b|\b429\b|\bquota\b", text):
        return "rate_limit"
    if re.search(r"notfounderror|\b404\b|model\b.*\bnot found|not found.*\bmodel\b", text):
        return "not_found"
    return "unknown"


def print_welcome():
    config = load_config()
    provider = config.get("provider", "Ollama").lower()
    
    console.print("\n[bold magenta]🎩 Goodfella AI Pair Programmer[/bold magenta]")
    
    if provider == "ollama":
        console.print("[warning]⚠️  Lembre-se de manter seu servidor LLM rodando (ex: 'ollama serve'), senão a aplicação não funcionará![/warning]")
        console.print("[success]💡 Dica: Se o seu computador possui placa de vídeo (GPU) dedicada, instale a versão com suporte a GPU do Ollama. Os modelos locais rodarão mais rápido![/success]")
    else:
        console.print(f"[info]Provedor de Nuvem Ativo: {escape(provider.capitalize())}[/info]")
        
    console.print("[info]Digite /help para ver a lista de comandos disponíveis.[/info]\n")

def main() -> None:
    """Ponto de entrada principal do comando `goodfella`.

    Inicializa o ambiente, sincroniza a base vetorial e
    inicia o loop REPL interativo com o usuário.
    """
    try:
        # 1. Setup do ambiente, readline e Banco de Dados
        setup_readline()

        reason = unsafe_workspace_reason()
        if reason:
            console.print(f"[warning]Você está executando o Goodfella em {escape(reason)}.[/warning]")
            console.print("[info]Ele criaria .goodfella/ e .gitignore aqui e indexaria tudo abaixo. Rode na raiz de um projeto.[/info]")
            if not Confirm.ask("Continuar mesmo assim?", default=False):
                return

        init_environment()

        try:
            with show_spinner("Sincronizando base de código e regras..."):
                sync_rules()
                run_indexing_pipeline()
        except WorkspaceTooLargeError as e:
            console.print(f"\n[warning]Indexação ignorada: {escape(str(e))}[/warning]")
        except KeyboardInterrupt:
            console.print("\n[warning]Sincronização interrompida. O chat segue sem contexto atualizado; use /refresh quando quiser sincronizar.[/warning]")
        except Exception as e:
            get_logger().error("Falha ao sincronizar a base vetorial: %s", e, exc_info=True)
            console.print(f"\n[warning]Não foi possível sincronizar a base vetorial: {escape(str(e))}[/warning]")
            console.print("[info]O chat segue sem contexto atualizado. Se usa embeddings via Ollama, verifique se o modelo foi baixado. Detalhes em .goodfella/goodfella.log[/info]")
            
        # 2. Inicialização da Instância LangChain
        llm = None
        try:
            llm = get_llm()
        except ValueError as e:
            console.print(f"\n[warning]Aviso de Configuração: {escape(str(e))}[/warning]")
            console.print("[info]Use o comando /setup para configurar seu provedor antes de interagir.[/info]")
        
        print_welcome()
        
        # 3. Loop REPL Interativo
        while True:
            try:
                user_input = console.input("[bold blue]❯[/bold blue] ")
            except (KeyboardInterrupt, EOFError):
                break
                
            try:
                if not user_input.strip():
                    continue
                
                raw_input = user_input.strip()
                # Apenas o roteamento ignora maiúsculas; argumentos (ex: nomes de arquivo) preservam o case.
                cmd = raw_input.lower()
                if cmd.startswith("/"):
                    if cmd in ["/exit", "/quit"]:
                        break
                    elif cmd == "/clear":
                        console.clear()
                        print_welcome()
                        continue
                    elif cmd == "/reset":
                        clear_history()
                        console.print("[info]Histórico apagado.[/info]\n")
                        continue
                    elif cmd == "/setup":
                        handle_setup()
                        try:
                            llm = get_llm()
                            console.print("[success]Provedor LLM atualizado com sucesso.[/success]\n")
                        except ValueError as e:
                            console.print(f"[warning]Aviso: {escape(str(e))}[/warning]\n")
                        continue
                    elif cmd == "/status":
                        handle_status()
                        continue
                    elif cmd == "/refresh":
                        handle_refresh()
                        continue
                    elif cmd == "/rebuild":
                        handle_rebuild()
                        continue
                    elif cmd == "/help":
                        handle_help()
                        continue
                    elif cmd == "/rule add" or cmd.startswith("/rule add "):
                        handle_rule_add()
                        continue
                    elif not (cmd == "/review" or cmd.startswith("/review ") or cmd == "/deep-review" or cmd.startswith("/deep-review ")):
                        console.print("[warning]Comando não reconhecido. Use /help para ver a lista de comandos possíveis.[/warning]\n")
                        continue
                
                if not llm:
                    try:
                        llm = get_llm()
                    except ValueError as e:
                        console.print(f"\n[danger]Configuração Incompleta: {escape(str(e))}[/danger]")
                        console.print("[info]Dica: Use o comando /setup para configurar seu provedor.[/info]\n")
                        continue
            
                # Prepara a janela de contexto
                history = load_history()
            
                is_review_cmd = False
            
                if cmd == "/review" or cmd.startswith("/review "):
                    is_review_cmd = True
                    user_msg, sys_prompt = handle_review(raw_input)
                    if not user_msg:
                        continue
                    user_input = user_msg
                    system_prompt = sys_prompt
                elif cmd == "/deep-review" or cmd.startswith("/deep-review "):
                    is_review_cmd = True
                    user_msg, sys_prompt = handle_deep_review(raw_input)
                    if not user_msg:
                        continue
                    user_input = user_msg
                    system_prompt = sys_prompt
                else:
                    # Busca contexto relevante do projeto via RAG para enriquecer o chat
                    rag_context = ""
                    try:
                        client = get_client()
                        col = get_collection(client)
                        rag_results = col.query(query_texts=[user_input], n_results=3)
                        if rag_results and rag_results.get("documents") and rag_results["documents"][0]:
                            rag_context = "\n\n".join(rag_results["documents"][0])
                    except Exception as e:
                        get_logger().warning("Falha ao consultar o RAG no chat: %s", e, exc_info=True)
                        console.print("[warning]Contexto do projeto (RAG) indisponível nesta resposta. Detalhes em .goodfella/goodfella.log[/warning]")
                
                    if rag_context:
                        system_prompt = (
                            "Você é o Goodfella, um AI Pair Programmer local-first.\n"
                            "Responda em português, de forma direta.\n\n"
                            "CONTEXTO DO PROJETO (fragmentos relevantes recuperados via RAG):\n"
                            f"{rag_context}\n\n"
                            "Use o contexto acima para embasar suas respostas quando relevante. "
                            "Se o contexto não for relevante para a pergunta, ignore-o."
                        )
                    else:
                        system_prompt = (
                            "Você é o Goodfella, um AI Pair Programmer local-first.\n"
                            "Responda em português, de forma direta."
                        )
            
                messages = [SystemMessage(content=system_prompt)]
                messages.extend(history)
                messages.append(HumanMessage(content=user_input))
            
                warn_if_context_exceeded(messages)
                console.print("\n[bold magenta]❖[/bold magenta] ", end="")
                full_response = ""
            
                try:
                    start_time = time.time()
                    stream_iter = llm.stream(messages)
                
                    try:
                        if is_review_cmd:
                            with show_timer_spinner("Avaliando arquitetura e escrevendo Code Review..."):
                                first_chunk = next(stream_iter)
                        else:
                            with show_spinner("Pensando..."):
                                first_chunk = next(stream_iter)
                    
                        ttft_end = time.time()
                        first_text = extract_chunk_text(first_chunk.content)
                        print(first_text, end="", flush=True)
                        full_response += first_text
                        chunk_count = 1
                    
                        for chunk in stream_iter:
                            chunk_text = extract_chunk_text(chunk.content)
                            print(chunk_text, end="", flush=True)
                            full_response += chunk_text
                            chunk_count += 1
                        
                        total_time = time.time() - start_time
                        gen_time = time.time() - ttft_end
                        tps = chunk_count / gen_time if gen_time > 0 else 0
                    
                        console.print(f"\n\n[info]✓ Concluído em {total_time:.1f}s (Preparo: {ttft_end - start_time:.1f}s) | ~{chunk_count} tokens | Vel: {tps:.1f} t/s[/info]")
                    except StopIteration:
                        get_logger().warning("O provedor retornou uma resposta vazia.")
                        console.print("\n[warning]O modelo não retornou nenhuma resposta. Tente novamente ou verifique o modelo configurado.[/warning]")
                        continue
                except Exception as e:
                    error_msg = str(e)
                    error_kind = classify_llm_error(e)
                    get_logger().warning("Falha do provedor LLM (%s): %s", error_kind, e, exc_info=True)
                
                    # Falhas de conexão (geralmente Ollama)
                    if error_kind == "connection":
                        if str(load_config().get("provider", "Ollama")).lower() == "ollama":
                            console.print("\n[danger]Erro de Conexão: Não foi possível alcançar o provedor local (Ollama).[/danger]")
                            console.print("[info]Dica: Verifique se o servidor Ollama está rodando ('ollama serve').[/info]")
                            console.print("[info]Se deseja usar provedores em nuvem (OpenAI, Gemini), mude no comando /setup.[/info]")
                        else:
                            console.print("\n[danger]Erro de Conexão: Não foi possível alcançar o provedor de nuvem.[/danger]")
                            console.print("[info]Dica: Verifique sua conexão com a internet, proxy ou firewall.[/info]")
                
                    # Erros de Autenticação / Chave Inválida
                    elif error_kind == "auth":
                        console.print("\n[danger]Erro de Autenticação: A chave de API fornecida é inválida ou expirou.[/danger]")
                        console.print("[info]Dica: Rode /setup para inserir uma chave de API válida para o provedor selecionado.[/info]")
                
                    # Erros de Limite de Cota (Rate Limit)
                    elif error_kind == "rate_limit":
                        console.print("\n[danger]Erro de Cota (Rate Limit): O limite de requisições ou cota do provedor foi excedido.[/danger]")
                        console.print("[info]Dica: Verifique seu saldo na plataforma do provedor ou aguarde alguns instantes antes de tentar novamente.[/info]")
                
                    # Erro de Modelo Inexistente
                    elif error_kind == "not_found":
                        console.print("\n[danger]Erro de Modelo: O modelo especificado não foi encontrado no provedor.[/danger]")
                        console.print("[info]Dica: Se estiver usando Ollama, certifique-se de ter feito o pull do modelo (ex: 'ollama pull qwen2.5-coder:1.5b').[/info]")
                        console.print("[info]Ou edite manualmente o arquivo ~/.goodfella_config para ajustar o nome do modelo.[/info]")
                
                    # Fallback para erros genéricos
                    else:
                        console.print(f"\n[danger]Erro inesperado do LLM: {escape(error_msg)}[/danger]")
                        console.print("[info]Dica: Verifique se sua conexão de internet está ativa e se os parâmetros estão corretos.[/info]")
                    continue
                print("\n")
            
                save_message("user", user_input)
                save_message("ai", full_response)
            except KeyboardInterrupt:
                # Ctrl+C cancela só a operação atual (resposta, review, /setup...), não a CLI
                console.print("\n[warning]Operação interrompida.[/warning]\n")
                continue
            except Exception as e:
                # Nenhuma falha de comando pode derrubar o chat (antes virava "Erro Fatal" + exit 1)
                get_logger().error("Falha ao processar a entrada: %s", e, exc_info=True)
                console.print(f"\n[danger]Erro: {escape(str(e))}[/danger]")
                console.print("[info]O chat continua ativo. Detalhes em .goodfella/goodfella.log[/info]\n")
                continue
            
        save_readline_history()
    except KeyboardInterrupt:
        console.print("\n[info]Encerrado.[/info]")
    except Exception as e:
        get_logger().critical("Erro fatal: %s", e, exc_info=True)
        console.print(f"\n[danger]Erro Fatal: {escape(str(e))}[/danger]")
        sys.exit(1)

if __name__ == "__main__":
    main()
