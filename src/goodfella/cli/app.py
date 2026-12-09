"""
Entry point principal do Goodfella CLI.

A função `cli()` é registrada como console_script no pyproject.toml, permitindo invocar o
Goodfella diretamente via terminal:

    $ goodfella            # abre o chat no projeto atual
    $ goodfella --version

"""


import argparse
import re
import sys
import time
from rich.markup import escape
from rich.prompt import Confirm
import logging
import warnings
import atexit
from pathlib import Path
from typing import Any, List, Optional, Tuple

try:
    import readline
except ImportError:
    readline = None

# Suprime warnings e logs de bibliotecas de terceiros (Langchain, Google GenAI, etc)
warnings.filterwarnings("ignore")
logging.getLogger("httpx").setLevel(logging.ERROR)
logging.getLogger("google_genai").setLevel(logging.ERROR)

from langchain_core.messages import SystemMessage, HumanMessage
from langchain_core.messages.ai import add_usage
from rich.live import Live
from rich.markdown import Markdown
from rich.text import Text

from goodfella import __version__
from goodfella.core.env import init_environment, unsafe_workspace_reason
from goodfella.core.config import load_config, get_ollama_num_ctx
from goodfella.core.logs import get_logger
from goodfella.core.project_config import get_response_language
from goodfella.rag.chunker import run_indexing_pipeline
from goodfella.rag.db import get_client, get_collection
from goodfella.rag.context import retrieve_chat_context
from goodfella.knowledge.rules import sync_rules
from goodfella.llm.context import CHARS_PER_TOKEN, get_context_window
from goodfella.llm.factory import get_llm
from goodfella.llm.memory import load_history, save_message, clear_history
from goodfella.cli.completion import Completer, install_completer
from goodfella.cli.files import build_files_context, extract_mentions
from goodfella.cli.indexing import IndexingJob
from goodfella.cli.ui import console, show_spinner, show_timer_spinner
from goodfella.cli.commands import (
    command_names,
    handle_deep_review,
    handle_help,
    handle_rebuild,
    handle_refresh,
    handle_review,
    handle_rule,
    handle_setup,
    handle_status,
    rule_completion_names,
)

_readline_initialized = False

def setup_readline(history_file: Optional[Path] = None, force: bool = False) -> None:
    """Configura o GNU readline: histórico via setas (Up/Down) e autocompletar com Tab."""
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

    try:
        install_completer(readline, Completer(command_names(), rule_completion_names))
    except Exception as e:
        get_logger().debug("Não foi possível ativar o autocompletar: %s", e)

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

def chunk_usage(chunk: Any) -> Optional[dict]:
    """Uso de tokens informado pelo provedor no pedaço do stream (None se não houver)."""
    usage = getattr(chunk, "usage_metadata", None)
    return usage if isinstance(usage, dict) else None

def format_completion_stats(total_time: float, ttft: float, usage: Optional[dict]) -> str:
    """
    Linha de conclusão. Tokens e velocidade vêm do uso informado pelo provedor: contar os
    pedaços do stream não serve, pois cada provedor agrupa um número diferente de tokens por pedaço.
    """
    line = f"✓ Concluído em {total_time:.1f}s (Preparo: {ttft:.1f}s)"
    output_tokens = (usage or {}).get("output_tokens") or 0
    if output_tokens:
        input_tokens = (usage or {}).get("input_tokens") or 0
        gen_time = total_time - ttft
        line += f" | {input_tokens} tokens de entrada · {output_tokens} de saída"
        if gen_time > 0:
            line += f" | Vel: {output_tokens / gen_time:.1f} t/s"
    return line

def warn_if_context_exceeded(messages: list) -> None:
    """
    Avisa quando o prompt estimado excede a janela de contexto do modelo ativo. No Ollama o
    excedente é cortado em silêncio; na nuvem o provedor recusa o pedido (depois da espera).
    """
    config = load_config()
    window = get_context_window(config)
    if not window:
        return  # modelo de janela desconhecida: sem base para avisar
    approx_tokens = sum(len(extract_chunk_text(m.content)) for m in messages) // CHARS_PER_TOKEN
    if approx_tokens <= window:
        return
    if str(config.get("provider", "Ollama")).lower() == "ollama":
        console.print(
            f"[warning]⚠️  O prompt tem ~{approx_tokens} tokens, acima da janela de contexto configurada "
            f"({get_ollama_num_ctx(config)}). O modelo local pode ignorar parte do conteúdo. "
            "Aumente 'ollama_num_ctx' em ~/.goodfella_config, revise menos arquivos ou use um provedor em nuvem.[/warning]"
        )
    else:
        console.print(
            f"[warning]⚠️  O prompt tem ~{approx_tokens} tokens, acima da janela do modelo ativo (~{window}). "
            "O provedor deve recusar o pedido. Revise menos arquivos ou escolha um modelo com janela maior. "
            "Se o limite real do modelo for maior, informe-o em 'context_windows' no ~/.goodfella_config.[/warning]"
        )

def files_context_budget() -> int:
    """Caracteres disponíveis para arquivos inteiros no chat: metade da janela do modelo."""
    window = get_context_window(load_config())
    return (window * CHARS_PER_TOKEN // 2) if window else 400_000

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

def print_llm_error(error: BaseException) -> None:
    error_kind = classify_llm_error(error)
    get_logger().warning("Falha do provedor LLM (%s): %s", error_kind, error, exc_info=True)

    if error_kind == "connection":
        if str(load_config().get("provider", "Ollama")).lower() == "ollama":
            console.print("\n[danger]Erro de Conexão: Não foi possível alcançar o provedor local (Ollama).[/danger]")
            console.print("[info]Dica: Verifique se o servidor Ollama está rodando ('ollama serve').[/info]")
            console.print("[info]Se deseja usar provedores em nuvem (OpenAI, Gemini), mude no comando /setup.[/info]")
        else:
            console.print("\n[danger]Erro de Conexão: Não foi possível alcançar o provedor de nuvem.[/danger]")
            console.print("[info]Dica: Verifique sua conexão com a internet, proxy ou firewall.[/info]")
    elif error_kind == "auth":
        console.print("\n[danger]Erro de Autenticação: A chave de API fornecida é inválida ou expirou.[/danger]")
        console.print("[info]Dica: Rode /setup para inserir uma chave de API válida para o provedor selecionado.[/info]")
    elif error_kind == "rate_limit":
        console.print("\n[danger]Erro de Cota (Rate Limit): O limite de requisições ou cota do provedor foi excedido.[/danger]")
        console.print("[info]Dica: Verifique seu saldo na plataforma do provedor ou aguarde alguns instantes antes de tentar novamente.[/info]")
    elif error_kind == "not_found":
        console.print("\n[danger]Erro de Modelo: O modelo especificado não foi encontrado no provedor.[/danger]")
        console.print("[info]Dica: Rode /setup para escolher um dos modelos disponíveis (no Ollama, ele também oferece o download).[/info]")
    else:
        console.print(f"\n[danger]Erro inesperado do LLM: {escape(str(error))}[/danger]")
        console.print("[info]Dica: Verifique se sua conexão de internet está ativa e se os parâmetros estão corretos.[/info]")


def print_welcome():
    config = load_config()
    provider = config.get("provider", "Ollama").lower()

    console.print("\n[bold magenta]🎩 Goodfella AI Pair Programmer[/bold magenta]")

    if provider == "ollama":
        console.print("[warning]⚠️  Lembre-se de manter seu servidor LLM rodando (ex: 'ollama serve'), senão a aplicação não funcionará![/warning]")
        console.print("[success]💡 Dica: Se o seu computador possui placa de vídeo (GPU) dedicada, instale a versão com suporte a GPU do Ollama. Os modelos locais rodarão mais rápido![/success]")
    else:
        console.print(f"[info]Provedor de Nuvem Ativo: {escape(provider.capitalize())}[/info]")

    console.print("[info]Digite /help para ver a lista de comandos disponíveis. Tab completa comandos e caminhos.[/info]\n")


# ---------------------------------------------------------------- prompts do chat

CHAT_IDENTITY = "Você é o Goodfella, um AI Pair Programmer local-first."

def build_chat_system_prompt(language: str, files_context: str = "", rag_context: str = "") -> str:
    """Prompt do chat livre: arquivos inteiros (mencionados ou do último review) e trechos do RAG."""
    prompt = f"{CHAT_IDENTITY}\nResponda em {language}, de forma direta."
    if files_context:
        prompt += (
            "\n\nARQUIVOS EM FOCO (conteúdo completo; cada linha começa com o número dela):\n"
            f"{files_context}\n\n"
            "Estes arquivos foram mencionados pelo usuário ou revisados por último. "
            "Ao se referir a eles, cite o caminho e as linhas."
        )
    if rag_context:
        prompt += (
            "\n\nCONTEXTO DO PROJETO (fragmentos relevantes recuperados via RAG):\n"
            f"{rag_context}\n\n"
            "Cada <trecho> indica o arquivo e as linhas de onde veio; cada <regra>, a regra "
            "arquitetural do projeto. Use o contexto para embasar a resposta quando for relevante "
            "e cite o arquivo e as linhas ao se referir a um trecho. "
            "Se o contexto não tiver relação com a pergunta, ignore-o."
        )
    return prompt


_REVIEW_PROBLEM = re.compile(r"^###\s+(ALTA|MÉDIA|MEDIA|BAIXA)\s+(.+)$", re.MULTILINE | re.IGNORECASE)
_REVIEW_FIELD = re.compile(r"^-\s+\*\*(Arquivo|Regra Violada):\*\*\s*(.+)$", re.MULTILINE)
REVIEW_SUMMARY_FALLBACK_CHARS = 1500

def summarize_review(user_message: str, response: str) -> str:
    """
    Resumo do review para o histórico do chat: veredito e uma linha por problema.
    Guardar o review inteiro gastaria o contexto das próximas perguntas; o código revisado
    continua disponível ao chat como arquivo em foco.
    """
    target = user_message.removeprefix("/review").removeprefix("/deep-review").strip() or "todo o projeto"
    verdict_match = re.search(r"##\s*Veredito\s*\n+(.+?)(?:\n\s*\n|\n##|\Z)", response, re.DOTALL)
    problems = list(_REVIEW_PROBLEM.finditer(response))
    if not verdict_match and not problems:
        clipped = response[:REVIEW_SUMMARY_FALLBACK_CHARS]
        return f"[Review de {target}]\n{clipped}" + ("…" if len(response) > len(clipped) else "")

    lines = [f"[Review de {target}]"]
    if verdict_match:
        lines.append(f"Veredito: {' '.join(verdict_match.group(1).split())}")
    if problems:
        lines.append("Problemas apontados:")
        for i, match in enumerate(problems, start=1):
            block_end = problems[i].start() if i < len(problems) else len(response)
            fields = dict(_REVIEW_FIELD.findall(response[match.end():block_end]))
            details = ", ".join(v.strip() for k, v in (("Arquivo", fields.get("Arquivo")), ("Regra", fields.get("Regra Violada"))) if v)
            lines.append(f"{i}. [{match.group(1).upper()}] {match.group(2).strip()}" + (f" ({details})" if details else ""))
    else:
        lines.append("Nenhum problema apontado.")
    return "\n".join(lines)


# ---------------------------------------------------------------- saída em streaming

class _StreamRenderer:
    """
    Mostra a resposta enquanto ela chega. No terminal, renderiza Markdown ao vivo (só o fim do texto,
    quando ele passa da altura da tela) e imprime a resposta inteira formatada ao terminar.
    Fora de um terminal (pipe, testes), escreve o texto cru, como chega.
    """

    def __init__(self) -> None:
        self.text = ""
        self._live: Optional[Live] = None

    def __enter__(self) -> "_StreamRenderer":
        if console.is_terminal:
            self._live = Live(console=console, refresh_per_second=8, transient=True,
                              vertical_overflow="crop", get_renderable=self._renderable)
            self._live.start()
        return self

    def _renderable(self):
        height = max(console.size.height - 4, 5)
        lines = self.text.split("\n")
        if len(lines) <= height:
            return Markdown(self.text)
        # Markdown parcial pode abrir um bloco de código sem fechar: o fim vai como texto simples
        return Text("…\n" + "\n".join(lines[-height:]), style="dim")

    def feed(self, chunk: str) -> None:
        self.text += chunk
        if self._live is None:
            print(chunk, end="", flush=True)

    def __exit__(self, *exc) -> None:
        if self._live is not None:
            self._live.stop()
            if self.text:
                console.print(Markdown(self.text))


def stream_response(llm, messages: list, spinner_message: str, timer: bool) -> Optional[Tuple[str, float, float, Optional[dict]]]:
    """
    Envia as mensagens e mostra a resposta. Retorna (texto, tempo total, tempo até o 1º pedaço, uso)
    ou None se o modelo não respondeu nada. Erros do provedor são propagados.
    """
    start_time = time.time()
    stream_iter = llm.stream(messages)
    spinner = show_timer_spinner if timer else show_spinner
    try:
        with spinner(spinner_message):
            first_chunk = next(stream_iter)
    except StopIteration:
        return None
    ttft = time.time() - start_time

    # Os provedores informam o uso em pedaços (ex: Anthropic manda a entrada no
    # primeiro e a saída no último); add_usage soma como o próprio LangChain faz
    usage = chunk_usage(first_chunk)
    with _StreamRenderer() as renderer:
        renderer.feed(extract_chunk_text(first_chunk.content))
        for chunk in stream_iter:
            renderer.feed(extract_chunk_text(chunk.content))
            if chunk_usage(chunk):
                usage = add_usage(usage, chunk_usage(chunk))
    return renderer.text, time.time() - start_time, ttft, usage


# ---------------------------------------------------------------- indexação em segundo plano

def _sync_rules_step(workspace: Path) -> None:
    sync_rules(workspace)

def _index_step(workspace: Path):
    return run_indexing_pipeline(workspace)

def ensure_embedding_model() -> None:
    """
    Na primeira execução o modelo de embeddings padrão (~135 MB) é baixado. Isso acontece aqui,
    com barra de progresso, e não escondido dentro da indexação em segundo plano.
    """
    import goodfella.rag.db as rag_db
    if rag_db.get_embedding_function() is not None:
        return  # embeddings via Ollama (ou outro): nada a baixar
    from goodfella.rag.embeddings import get_default_embedding_function
    model = get_default_embedding_function()
    if model.is_downloaded():
        return
    from rich.progress import BarColumn, DownloadColumn, Progress, TextColumn, TransferSpeedColumn

    console.print("[info]Primeira execução: baixando o modelo de embeddings (~135 MB, só desta vez).[/info]")
    columns = (TextColumn("[bold cyan]{task.description}"), BarColumn(), DownloadColumn(), TransferSpeedColumn())
    with Progress(*columns, console=console, transient=True) as progress:
        tasks = {}

        def update(name: str, done: int, total: Optional[int]) -> None:
            if name not in tasks:
                tasks[name] = progress.add_task(name, total=total)
            progress.update(tasks[name], completed=done)

        model.download(update)
    console.print("[success]Modelo de embeddings pronto.[/success]")

def start_indexing(workspace: Path) -> IndexingJob:
    return IndexingJob(workspace, _sync_rules_step, _index_step).start()

def print_indexing_report(job: Optional[IndexingJob]) -> None:
    report = job.take_report() if job else None
    if report:
        level, message = report
        console.print(f"[{level}]{message}[/{level}]")

def wait_for_indexing(job: Optional[IndexingJob], rules_only: bool = False) -> None:
    """Espera a sincronização em andamento (Ctrl+C cancela o comando, não a indexação)."""
    if job is None or not job.running:
        return
    if rules_only and job.rules_ready.is_set():
        return
    event = job.rules_ready if rules_only else job.done
    with show_spinner("Aguardando a indexação em segundo plano..."):
        while not event.wait(0.1):
            pass
    print_indexing_report(job)


# ---------------------------------------------------------------- REPL

class Session:
    """Estado da conversa que não vai para o histórico em disco."""

    def __init__(self) -> None:
        self.review_files: List[str] = []  # arquivos do último /review: o chat continua vendo o código


def main() -> None:
    """Ponto de entrada do REPL.

    Inicializa o ambiente, dispara a sincronização da base vetorial em segundo plano e
    inicia o loop REPL interativo com o usuário.
    """
    job: Optional[IndexingJob] = None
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
        workspace = Path.cwd().absolute()

        try:
            ensure_embedding_model()
        except KeyboardInterrupt:
            console.print("\n[warning]Download interrompido. Ele recomeça na próxima busca do RAG.[/warning]")
        except Exception as e:
            get_logger().error("Falha ao baixar o modelo de embeddings: %s", e, exc_info=True)
            console.print(f"[warning]Não foi possível baixar o modelo de embeddings: {escape(str(e))}[/warning]")

        job = start_indexing(workspace)

        # 2. Inicialização da Instância LangChain
        llm = None
        try:
            llm = get_llm()
        except ValueError as e:
            console.print(f"\n[warning]Aviso de Configuração: {escape(str(e))}[/warning]")
            console.print("[info]Use o comando /setup para configurar seu provedor antes de interagir.[/info]")

        print_welcome()
        if job.running:
            console.print("[info]Indexando o projeto em segundo plano; você já pode conversar.[/info]\n")
        session = Session()

        # 3. Loop REPL Interativo
        while True:
            print_indexing_report(job)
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
                command = cmd.split(maxsplit=1)[0] if cmd.startswith("/") else ""
                if command:
                    if command in ("/exit", "/quit"):
                        break
                    elif cmd == "/clear":
                        console.clear()
                        print_welcome()
                        continue
                    elif cmd == "/reset":
                        clear_history()
                        session.review_files = []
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
                        handle_status(job.status_text() if job else None)
                        continue
                    elif cmd == "/refresh":
                        wait_for_indexing(job)
                        handle_refresh()
                        continue
                    elif cmd == "/rebuild":
                        wait_for_indexing(job)
                        handle_rebuild()
                        continue
                    elif cmd == "/help":
                        handle_help()
                        continue
                    elif command == "/rule":
                        wait_for_indexing(job)
                        handle_rule(raw_input)
                        continue
                    elif command not in ("/review", "/deep-review"):
                        console.print("[warning]Comando não reconhecido. Use /help para ver a lista de comandos possíveis.[/warning]\n")
                        continue

                if not llm:
                    try:
                        llm = get_llm()
                    except ValueError as e:
                        console.print(f"\n[danger]Configuração Incompleta: {escape(str(e))}[/danger]")
                        console.print("[info]Dica: Use o comando /setup para configurar seu provedor.[/info]\n")
                        continue

                language = get_response_language()
                is_review_cmd = command in ("/review", "/deep-review")
                if is_review_cmd:
                    if command == "/review":
                        wait_for_indexing(job, rules_only=True)  # a busca de regras precisa delas
                        user_msg, system_prompt = handle_review(raw_input)
                    else:
                        user_msg, system_prompt = handle_deep_review(raw_input)
                    if not user_msg:
                        continue
                    user_input = user_msg
                    # Sem histórico: reviews anteriores gastariam o contexto e misturariam arquivos
                    messages = [SystemMessage(content=system_prompt), HumanMessage(content=user_input)]
                else:
                    mentioned, missing = extract_mentions(user_input)
                    for name in missing:
                        console.print(f"[warning]@{escape(name)} não encontrado; a mensagem segue sem ele.[/warning]")
                    focus = mentioned + [f for f in session.review_files if f not in mentioned]
                    files_context = ""
                    if focus:
                        files_context, included, omitted = build_files_context(focus, files_context_budget())
                        if omitted:
                            console.print(
                                f"[warning]Fora do contexto (grande demais ou ilegível): {escape(', '.join(omitted))}[/warning]"
                            )

                    # Busca contexto relevante do projeto via RAG para enriquecer o chat
                    rag_context = ""
                    try:
                        rag_context = retrieve_chat_context(get_collection(get_client()), user_input)
                    except Exception as e:
                        get_logger().warning("Falha ao consultar o RAG no chat: %s", e, exc_info=True)
                        console.print("[warning]Contexto do projeto (RAG) indisponível nesta resposta. Detalhes em .goodfella/goodfella.log[/warning]")

                    system_prompt = build_chat_system_prompt(language, files_context, rag_context)
                    messages = [SystemMessage(content=system_prompt), *load_history(), HumanMessage(content=user_input)]

                warn_if_context_exceeded(messages)
                console.print("\n[bold magenta]❖[/bold magenta] ", end="")

                try:
                    spinner_message = "Avaliando arquitetura e escrevendo Code Review..." if is_review_cmd else "Pensando..."
                    result = stream_response(llm, messages, spinner_message, timer=is_review_cmd)
                except Exception as e:
                    print_llm_error(e)
                    continue
                if result is None:
                    get_logger().warning("O provedor retornou uma resposta vazia.")
                    console.print("\n[warning]O modelo não retornou nenhuma resposta. Tente novamente ou verifique o modelo configurado.[/warning]")
                    continue
                full_response, total_time, ttft, usage = result
                console.print(f"\n\n[info]{format_completion_stats(total_time, ttft, usage)}[/info]")
                print("\n")

                if is_review_cmd:
                    save_message("user", user_input)
                    save_message("ai", summarize_review(user_input, full_response))
                    if command == "/review":
                        session.review_files = [f.strip() for f in user_input.removeprefix("/review").split(",") if f.strip()]
                else:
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
    finally:
        _finish_indexing(job)

def _finish_indexing(job: Optional[IndexingJob]) -> None:
    """Ao sair: mostra o resultado da indexação se ela terminar logo; senão, ela fica para a próxima vez."""
    if job is None:
        return
    try:
        job.wait(timeout=1.0)
        print_indexing_report(job)
    except KeyboardInterrupt:
        pass


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="goodfella",
        description="Strict Pair Programmer CLI: revisa arquitetura (SOLID, Clean Architecture, DDD...) "
                    "com IA local (Ollama) ou em nuvem. Rode na raiz do projeto para abrir o chat.",
        epilog="Dentro do chat, digite /help para ver os comandos.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"goodfella {__version__}")
    return parser

def cli(argv: Optional[List[str]] = None) -> None:
    """Console script `goodfella`: trata --help/--version e abre o REPL."""
    build_arg_parser().parse_args(argv)
    main()

if __name__ == "__main__":
    cli()
