"""
Módulo responsável pelos comandos utilitários da CLI.
"""

import os
import shlex
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import questionary
from rich.markup import escape
from rich.progress import BarColumn, DownloadColumn, Progress, TextColumn
from rich.prompt import Confirm, Prompt
from rich.table import Table

from goodfella.cli.files import add_line_numbers, expand_targets  # add_line_numbers: reexportado
from goodfella.cli.ui import console, show_spinner, show_timer_spinner
from goodfella.core.config import (
    DEFAULT_CONFIG,
    get_api_key,
    get_global_rules_dir,
    get_max_index_files,
    load_config,
    save_config,
)
from goodfella.core.env import GOODFELLA_DIR, init_environment
from goodfella.core.logs import get_logger
from goodfella.core.project_config import (
    get_disabled_rules,
    get_response_language,
    set_rule_disabled,
)
from goodfella.knowledge.rules import (
    SCOPE_BUILTIN,
    find_rules,
    list_active_rules,
    list_rule_files,
    load_rule_file,
    rule_label,
    select_rule_sections,
    sync_rules,
)
from goodfella.knowledge.signals import extract_code_signals
from goodfella.llm.context import estimate_tokens, get_context_window
from goodfella.llm.factory import is_provider_installed, provider_install_hint
from goodfella.llm.models import is_ollama_model_installed, list_provider_models, pull_ollama_model
from goodfella.rag.chunker import run_indexing_pipeline
from goodfella.rag.db import get_client, get_collection, get_collection_name, get_embedding_settings
from goodfella.rag.scanner import scan_workspace
from goodfella.rag.sync import WorkspaceTooLargeError

# Acima disso o /review pede confirmação: uma pasta ou glob amplo pode virar dezenas de arquivos
REVIEW_CONFIRM_FILES = 20
# Trechos de regra recuperados por arquivo revisado (cada trecho aponta uma seção)
RULE_RESULTS_PER_QUERY = 5


@dataclass(frozen=True)
class CommandInfo:
    name: str  # como aparece no /help
    description: str
    completions: Tuple[str, ...]  # o que o Tab completa


COMMANDS: Tuple[CommandInfo, ...] = (
    CommandInfo("/help", "Exibe mensagem de ajuda com todos os comandos.", ("/help",)),
    CommandInfo("/setup", "Configura provedor, modelo (lista os disponíveis), chave de API e idioma das respostas.", ("/setup",)),
    CommandInfo("/status", "Mostra o status atual: provedor, modelo, idioma, indexação e banco vetorial.", ("/status",)),
    CommandInfo("/refresh", "Força a sincronização dos arquivos do projeto com o banco vetorial local.", ("/refresh",)),
    CommandInfo("/rebuild", "Apaga fisicamente o banco vetorial e reconstrói do zero (útil para corrupções).", ("/rebuild",)),
    CommandInfo("/review [arquivos]", "Revisão com as regras do projeto. Aceita arquivos, pastas e globs: /review src/  ·  /review \"src/**/*.py\"", ("/review",)),
    CommandInfo("/deep-review", "Envia todo o projeto + regras ativas ao provedor (pode ser caro em nuvem).", ("/deep-review",)),
    CommandInfo("/rule add", "Adiciona uma regra ou anti-pattern (local ou global).", ("/rule",)),
    CommandInfo("/rule list", "Lista as regras, suas seções (IDs) e quais estão ativas no projeto.", ()),
    CommandInfo("/rule disable|enable <nome|ID>", "Desativa ou reativa uma regra (ex: ddd) ou seção (ex: SOLID-OCP) neste projeto.", ()),
    CommandInfo("/rule remove <nome>", "Apaga uma regra local ou global (as embutidas só podem ser desativadas).", ()),
    CommandInfo("@arquivo", "No chat, inclui o arquivo (ou @pasta/, @glob) inteiro no contexto. Ex: explique @src/app.py", ()),
    CommandInfo("/clear", "Limpa a tela do terminal.", ("/clear",)),
    CommandInfo("/reset", "Apaga o histórico de conversação atual.", ("/reset",)),
    CommandInfo("/exit ou /quit", "Encerra a aplicação.", ("/exit", "/quit")),
)


def command_names() -> List[str]:
    """Comandos que o Tab completa."""
    return [name for info in COMMANDS for name in info.completions]


def rule_completion_names() -> List[str]:
    """Nomes de regras e IDs de seções (para o Tab em /rule enable|disable|remove)."""
    names = set()
    for rule in list_rule_files():
        names.add(rule.name)
        names.update(s.id for s in rule.sections if s.id)
    return sorted(names)


def format_rules_context(rule_files: Dict[str, str]) -> str:
    """
    Formata as regras com rótulos identificáveis (solid.md → SOLID, god_class.md → GOD CLASS),
    cada uma entre delimitadores para o modelo referenciar.
    """
    if not rule_files:
        return "Nenhuma regra disponível."

    formatted_parts = []
    for file_path, content in rule_files.items():
        label = rule_label(file_path)
        formatted_parts.append(
            f"=== REGRA: {label} ===\n"
            f"{content.strip()}\n"
            f"=== FIM REGRA: {label} ==="
        )

    return '\n\n'.join(formatted_parts)


def parse_review_args(args: str) -> List[str]:
    """
    Converte os argumentos de /review em alvos, sem duplicatas e na ordem dada.
    Aceita aspas para nomes com espaço (ex: "minha pasta/a.py") e vírgula como separador.
    """
    try:
        tokens = shlex.split(args)
    except ValueError:
        # Aspas desbalanceadas: cai para a divisão simples por espaço
        tokens = args.split()
    files: List[str] = []
    for token in tokens:
        for name in token.split(","):
            name = name.strip()
            if name and name not in files:
                files.append(name)
    return files


SEVERITY_GUIDE = (
    "GRAVIDADE\n"
    "- ALTA: causa bug, perda de dados ou falha de segurança, ou impede testar ou evoluir uma parte central do sistema.\n"
    "- MÉDIA: dificulta manter ou testar o código de forma concreta hoje.\n"
    "- BAIXA: melhoria de design ou legibilidade sem impacto imediato.\n"
    "Parta da gravidade padrão da regra e ajuste pelo impacto real no código analisado."
)

REVIEW_FORMAT = (
    "FORMATO DA RESPOSTA\n"
    "## Veredito\n"
    "<uma ou duas frases sobre o estado geral do código>\n\n"
    "## Problemas\n"
    "<um bloco por problema, do mais grave para o menos grave>\n\n"
    "### <ALTA|MÉDIA|BAIXA> <título curto do problema>\n"
    "- **Arquivo:** <caminho>:L<linha ou intervalo>\n"
    "- **Regra Violada:** <ID da seção da regra (ex: SOLID-SRP), ou o nome da regra se ela não tiver ID>\n"
    "- **Problema:** <o que está errado e por que importa, citando o código>\n"
    "- **Correção:** <a mudança concreta sugerida>\n\n"
    "Sem problemas, a seção Problemas contém apenas a frase: Nenhum problema estrutural encontrado."
)

REVIEW_EXAMPLE = (
    "EXEMPLO DE RESPOSTA (de um arquivo hipotético; mostra o formato, não o conteúdo esperado)\n"
    "## Veredito\n"
    "O serviço funciona, mas cria a própria conexão com o banco, o que impede testá-lo isoladamente.\n\n"
    "## Problemas\n\n"
    "### MÉDIA Serviço cria a própria conexão com o banco\n"
    "- **Arquivo:** app/orders.py:L12-L14\n"
    "- **Regra Violada:** COUPLING-CONCRETE\n"
    "- **Problema:** `OrderService.__init__` instancia `PostgresRepository()`, então nenhum teste roda sem um Postgres.\n"
    "- **Correção:** Receber um `OrderRepository` pelo construtor e montar o `PostgresRepository` no main."
)


def build_review_prompt(
    code_blocks: List[str],
    rules_context: str,
    file_names: List[str],
    is_deep: bool = False,
    language: Optional[str] = None,
) -> str:
    """
    Monta o system prompt para /review ou /deep-review.

    As instruções dizem o que fazer (não só o que evitar), definem a escala de gravidade e
    trazem um exemplo preenchido: modelos pequenos seguem um exemplo melhor que regras em caixa alta.
    """
    combined_code = '\n\n'.join(code_blocks)
    files_list = ', '.join(f'`{f}`' for f in file_names)
    language = language or get_response_language()

    if is_deep:
        scope_rule = (
            "ESCOPO: você recebeu o código-fonte completo do projeto. Além dos problemas de cada arquivo, "
            "procure problemas entre módulos: dependências na direção errada, ciclos de import e "
            "responsabilidades duplicadas em arquivos diferentes."
        )
    else:
        scope_rule = (
            f"ESCOPO: analise somente os arquivos enviados: {files_list}. Cite apenas esses caminhos. "
            "Quando o código usar algo definido fora deles, chame de 'dependência externa' "
            "em vez de supor o nome de outro arquivo."
        )

    return (
        "Você é o Goodfella, um revisor de arquitetura de software criterioso e objetivo. "
        f"Responda em {language}.\n\n"
        f"{scope_rule}\n\n"
        "COMO REVISAR\n"
        "1. Cada regra abaixo diz a que código se aplica ('Aplica-se a') e o que não conta como violação "
        "('Não é violação'). Aplique a regra só quando o código estiver dentro do escopo dela; "
        "não critique o projeto por não adotar uma arquitetura que ele não declara.\n"
        "2. Aponte só problemas que você consegue mostrar no código enviado, citando o arquivo e as linhas "
        "exatas (L10 ou L10-L15) e os nomes de classes e funções como aparecem no código.\n"
        "3. Se o mesmo problema ocorre em vários pontos, descreva-o uma vez e cite todos os trechos.\n"
        "4. Concluir que o código está bom é um resultado tão válido quanto encontrar problemas. "
        "Na dúvida, não aponte.\n"
        "5. Responda só com as seções do formato abaixo, começando em '## Veredito'.\n\n"
        f"{SEVERITY_GUIDE}\n\n"
        "REGRAS DO PROJETO\n"
        f"{rules_context}\n\n"
        "CÓDIGO PARA ANÁLISE (cada linha começa com o número dela)\n"
        f"{combined_code}\n\n"
        f"{REVIEW_FORMAT}\n\n"
        f"{REVIEW_EXAMPLE}\n"
    )


def _choose_model(provider: str, current_model: str, api_key: str) -> Optional[str]:
    """
    Escolha do modelo: lista os disponíveis no provedor; se a lista não vier (servidor fora do ar,
    chave inválida, sem rede), pede o nome digitado. None = cancelado.
    """
    with show_spinner(f"Consultando os modelos disponíveis em {provider}..."):
        available = list_provider_models(provider, api_key)

    other_label = "Outro (digitar o nome)"
    pull_label = "Baixar um modelo novo (ollama pull)"
    if available:
        choices = list(available)
        if provider == "ollama":
            choices.append(pull_label)
        choices.append(other_label)
        default = current_model if current_model in available else choices[0]
        picked = questionary.select(f"Escolha o modelo de {provider}:", choices=choices, default=default).ask()
        if picked is None:
            return None
        if picked not in (other_label, pull_label):
            return picked
    elif available is not None:
        console.print(f"[warning]Nenhum modelo disponível em {escape(provider)}.[/warning]")
    else:
        hint = "o servidor Ollama não respondeu" if provider == "ollama" else "não foi possível consultar a lista (confira a chave)"
        console.print(f"[warning]Lista de modelos indisponível: {hint}.[/warning]")

    console.print(f"[info]Digite o nome exatamente como o {escape(provider)} o reconhece (Enter mantém o atual).[/info]")
    model = Prompt.ask(f"Modelo para {escape(provider)}", default=current_model).strip()
    if provider == "ollama" and model and available is not None and not is_ollama_model_installed(model, available):
        if Confirm.ask(f"O modelo {escape(model)} não está instalado no Ollama. Baixar agora?", default=True):
            _pull_with_progress(model)
    return model or current_model


def _pull_with_progress(model: str) -> None:
    columns = (TextColumn("[bold cyan]{task.description}"), BarColumn(), DownloadColumn())
    try:
        with Progress(*columns, console=console, transient=True) as progress:
            task = progress.add_task(f"ollama pull {model}", total=None)

            def update(status: str, completed: Optional[int], total: Optional[int]) -> None:
                progress.update(task, description=f"{model}: {status}", completed=completed or 0, total=total)

            pull_ollama_model(model, update)
        console.print(f"[success]Modelo {escape(model)} baixado.[/success]")
    except Exception as e:
        get_logger().warning("Falha no ollama pull %s: %s", model, e, exc_info=True)
        console.print(f"[danger]Não foi possível baixar {escape(model)}:[/danger] {escape(str(e))}")
        console.print(f"[info]Tente no terminal: ollama pull {escape(model)}[/info]")


def handle_setup() -> None:
    """
    Assistente de configuração: provedor, chave de API (nuvem), modelo e idioma das respostas.
    A chave vem antes do modelo porque é ela que permite listar os modelos disponíveis.
    """
    config = load_config()

    console.print("\n[bold magenta]=== Configuração do Goodfella ===[/bold magenta]")

    valid_providers = list(DEFAULT_CONFIG["models"].keys())
    current_provider = config.get("provider", "ollama").lower()

    default_idx = valid_providers.index(current_provider) if current_provider in valid_providers else 0

    provider = questionary.select(
        "Escolha o provedor padrão:",
        choices=valid_providers,
        default=valid_providers[default_idx]
    ).ask()

    if not provider:
        console.print("[warning]Operação cancelada.[/warning]\n")
        return

    config["provider"] = provider

    installed = is_provider_installed(provider)
    if not installed:
        # A configuração é salva mesmo assim: o usuário pode instalar o suporte depois
        console.print(f"[warning]O suporte ao provedor {escape(provider)} não está instalado.[/warning]")
        console.print(f"[info]Instale com:[/info] {escape(provider_install_hint(provider))}")

    if provider != "ollama":
        current_key = config["api_keys"].get(provider, "")
        prompt_msg = f"Digite a API Key para {provider}"
        if current_key:
            prompt_msg += " (deixe em branco para manter a atual; ou use a variável de ambiente)"

        console.print("[dim]🔒 Por segurança, a chave digitada não será exibida no terminal.[/dim]")
        key = Prompt.ask(prompt_msg, password=True, default="", show_default=False)
        if key.strip():
            config["api_keys"][provider] = key.strip()

    current_model = config["models"].get(provider, "")
    if installed:
        model = _choose_model(provider, current_model, get_api_key(config, provider))
        if model is None:
            console.print("[warning]Operação cancelada.[/warning]\n")
            return
    else:
        model = Prompt.ask(f"Digite o modelo para {escape(provider)}", default=current_model).strip()
    if model:
        config["models"][provider] = model

    current_language = str(config.get("language") or get_response_language())
    language = Prompt.ask("Idioma das respostas", default=current_language).strip()
    if language:
        config["language"] = language

    save_config(config)
    console.print("[success]Configuração salva com sucesso![/success]\n")


def handle_status(indexing_status: Optional[str] = None) -> None:
    """
    Exibe o status do banco de dados, provedor e configuração atual.
    """
    config = load_config()
    provider = config.get("provider", "ollama").lower()
    model = config["models"].get(provider, "N/A")
    has_key = bool(get_api_key(config, provider))

    console.print("\n[bold magenta]=== Status do Goodfella ===[/bold magenta]")
    console.print(f"[info]Provedor Ativo:[/info] {escape(provider)}")
    console.print(f"[info]Modelo Ativo:[/info] {escape(str(model))}")
    window = get_context_window(config)
    console.print(f"[info]Janela de contexto:[/info] {f'{window:,} tokens'.replace(',', '.') if window else 'desconhecida'}")
    console.print(f"[info]Idioma das respostas:[/info] {escape(get_response_language())}")

    if provider != "ollama":
        key_status = "[success]Configurada[/success]" if has_key else "[danger]Não Configurada[/danger]"
        console.print(f"[info]API Key ({escape(provider)}):[/info] {key_status}")
        if not is_provider_installed(provider):
            console.print(f"[danger]Suporte ao provedor não instalado.[/danger] Instale com: {escape(provider_install_hint(provider))}")

    embedding = get_embedding_settings()
    embedding_label = "padrão (multilingual-e5-small, ONNX embutido)" if embedding["provider"] != "ollama" else f"Ollama ({escape(embedding['model'])})"
    console.print(f"[info]Embeddings:[/info] {embedding_label}")
    if indexing_status:
        console.print(f"[info]Indexação:[/info] {escape(indexing_status)}")

    disabled = sorted(get_disabled_rules())
    if disabled:
        console.print(f"[info]Regras desativadas no projeto:[/info] {escape(', '.join(disabled))}")

    try:
        client = get_client()
        col = get_collection(client)
        count = col.count()
        console.print(f"[info]Vetores na base local:[/info] {count}")
    except Exception as e:
        console.print(f"[danger]Erro ao acessar banco vetorial:[/danger] {escape(str(e))}")
    console.print()

def handle_refresh() -> None:
    """
    Força a sincronização do banco vetorial local (RAG).
    """
    console.print()
    try:
        with show_spinner("Sincronizando base de código e regras..."):
            sync_rules()
            run_indexing_pipeline()
    except WorkspaceTooLargeError as e:
        console.print(f"[danger]Sincronização abortada:[/danger] {escape(str(e))}\n")
        return
    except Exception as e:
        # Ex: Ollama de embeddings fora do ar. Não pode derrubar a CLI.
        get_logger().error("Falha no /refresh: %s", e, exc_info=True)
        console.print(f"[danger]Não foi possível sincronizar a base vetorial:[/danger] {escape(str(e))}")
        console.print("[info]Se usa embeddings via Ollama, verifique se o servidor está rodando e o modelo foi baixado. Detalhes em .goodfella/goodfella.log[/info]\n")
        return
    console.print("[success]Sincronização concluída![/success]\n")

def handle_rebuild() -> None:
    """
    Apaga completamente o banco vetorial local e força uma recriação.
    """
    console.print("\n[bold red]ATENÇÃO:[/bold red] Isso apagará fisicamente o banco vetorial do projeto.")
    console.print("Ele será reconstruído do zero, o que pode levar algum tempo.\n")

    if Confirm.ask("Deseja realmente prosseguir?"):
        try:
            client = get_client()
            try:
                client.delete_collection(get_collection_name())
            except Exception as e:
                get_logger().info("Coleção não removida no /rebuild (provavelmente inexistente): %s", e)

            console.print("[info]Banco apagado. Reconstruindo...[/info]")

            # Recria o diretório se necessário e roda a pipeline
            init_environment()
            try:
                with show_spinner("Reconstruindo base vetorial..."):
                    sync_rules()
                    run_indexing_pipeline()
            except WorkspaceTooLargeError as e:
                console.print(f"[danger]Reconstrução abortada:[/danger] {escape(str(e))}\n")
                return
            console.print("[success]Base reconstruída com sucesso![/success]\n")
        except Exception as e:
            console.print(f"[danger]Erro ao reconstruir base:[/danger] {escape(str(e))}\n")
    else:
        console.print("[info]Operação cancelada.[/info]\n")

def handle_help() -> None:
    """
    Exibe a lista de comandos disponíveis e suas descrições.
    """
    console.print("\n[bold magenta]=== Comandos Disponíveis ===[/bold magenta]")
    for info in COMMANDS:
        console.print(f"  [bold cyan]{escape(info.name)}[/bold cyan] - {escape(info.description)}")
    console.print("[dim]  Tab completa comandos, caminhos e nomes de regras.[/dim]")
    console.print()


def retrieve_review_rules(queries: List[str]) -> Dict[str, str]:
    """
    Busca as seções de regra mais próximas dos sinais do código e devolve arquivo -> texto a enviar
    (preâmbulo da regra + só as seções recuperadas, não o arquivo inteiro). Propaga falhas do banco.
    """
    col = get_collection(get_client())
    results = col.query(
        query_texts=queries,
        n_results=RULE_RESULTS_PER_QUERY,
        where={"is_rule": True}
    )
    # Intercala os resultados das consultas por posição: a regra mais relevante de cada arquivo vem antes
    per_query = [m for m in (results or {}).get("metadatas") or [] if m]
    flattened = []
    for rank in range(max((len(m) for m in per_query), default=0)):
        flattened += [metas[rank] for metas in per_query if rank < len(metas)]

    disabled = get_disabled_rules()
    rule_texts: Dict[str, str] = {}
    for file_path, sections in select_rule_sections(flattened).items():
        if sections is not None and not sections:
            continue  # só o preâmbulo casou: nenhuma seção específica é relevante
        try:
            rule = load_rule_file(Path(file_path))
        except (OSError, UnicodeDecodeError) as e:
            get_logger().warning("Regra recuperada não pôde ser lida (%s): %s", file_path, e)
            continue
        if rule.is_disabled(disabled):
            continue
        text = rule.render(disabled, only=sections)
        if text.strip():
            rule_texts[file_path] = text
    return rule_texts


def handle_review(cmd: str) -> Tuple[Optional[str], Optional[str]]:
    """
    Inicia o fluxo do comando /review.
    - Sem argumentos: menu interativo para escolher arquivos.
    - Com argumentos: arquivos, pastas e globs (ex: /review src/ "tests/**/*.py").
    Lê os arquivos, extrai sinais semânticos para a busca, recupera as seções de regra
    relevantes e monta o prompt de review com código numerado.
    """
    parts = cmd.split(maxsplit=1)
    files_to_review = []

    if len(parts) == 1:
        valid_files = scan_workspace()
        if not valid_files:
            console.print("[warning]Nenhum arquivo encontrado no projeto para revisão.[/warning]")
            return None, None

        choices = [str(p.relative_to(Path.cwd())) for p in valid_files]
        selected = questionary.checkbox(
            "Selecione os arquivos para review (Espaço para marcar, Enter para confirmar):",
            choices=choices
        ).ask()

        if not selected:
            console.print("[info]Review cancelado.[/info]\n")
            return None, None
        files_to_review = selected
    else:
        targets = parse_review_args(parts[1])
        if not targets:
            console.print("[warning]Nenhum arquivo informado.[/warning]")
            return None, None
        expanded = expand_targets(targets)
        for missing in expanded.missing:
            console.print(f"[warning]Arquivo {escape(missing)} não encontrado.[/warning]")
        files_to_review = expanded.files
        if len(files_to_review) > REVIEW_CONFIRM_FILES and not Confirm.ask(
            f"Os alvos somam {len(files_to_review)} arquivos. Revisar todos de uma vez?", default=False
        ):
            console.print("[info]Review cancelado.[/info]\n")
            return None, None

    # Lê e numera os arquivos selecionados
    code_blocks = []
    raw_contents = {}
    for f in files_to_review:
        f_path = Path.cwd() / f
        if f_path.exists() and f_path.is_file():
            try:
                content = f_path.read_text(encoding="utf-8")
                raw_contents[f] = content
                numbered = add_line_numbers(content)
                code_blocks.append(f"--- Arquivo: {f} ---\n{numbered}")
            except Exception:
                console.print(f"[warning]Erro ao ler {escape(f)}[/warning]")
        else:
            console.print(f"[warning]Arquivo {escape(f)} não encontrado.[/warning]")

    if not code_blocks:
        return None, None

    # Gera 1 query semântica por arquivo (nomes de classes, funções, imports)
    queries = []
    for filename, content in raw_contents.items():
        signal = extract_code_signals(content, filename)
        queries.append(f"{filename}: {signal}")

    if not queries:
        queries = ["regras arquiteturais boas práticas"]

    try:
        with show_timer_spinner("Buscando regras no Banco Vetorial...") as renderable:
            # Abrir o banco fica dentro do try: se falhar, o review segue sem regras.
            rule_texts = retrieve_review_rules(queries)
            elapsed = time.time() - renderable.start_time
        sections_note = f", {len(rule_texts)} regra(s) relevante(s)" if rule_texts else ""
        console.print(f"[info]Busca concluída em {elapsed:.1f}s usando {len(queries)} queries semânticas{sections_note}[/info]")
        rules_context = format_rules_context(rule_texts)
    except Exception as e:
        console.print(f"[warning]Aviso: Falha ao buscar regras no RAG: {escape(str(e))}[/warning]")
        rules_context = "Nenhuma regra disponível."

    # Só os arquivos efetivamente lidos entram no escopo: citar um arquivo ausente
    # no prompt estrito induziria o modelo a alucinar sobre um código que não recebeu.
    reviewed_files = list(raw_contents.keys())

    system_prompt = build_review_prompt(
        code_blocks=code_blocks,
        rules_context=rules_context,
        file_names=reviewed_files,
        is_deep=False
    )

    user_message = f"/review {', '.join(reviewed_files)}"

    return user_message, system_prompt


def get_editor_commands() -> List[List[str]]:
    """
    Lista os editores candidatos, em ordem de preferência, como argv prontos para o subprocess.

    - $VISUAL/$EDITOR podem conter argumentos (ex: "code --wait"), então são quebrados com shlex.
    - O executável é resolvido no PATH com shutil.which, o que também encontra wrappers .cmd/.bat
      no Windows (ex: code.cmd), que o subprocess não acha sozinho.
    - No Windows, onde nano/vim/vi raramente existem, o notepad é o fallback.
    """
    is_windows = os.name == "nt"
    raw_candidates = [os.environ.get("VISUAL"), os.environ.get("EDITOR")]
    raw_candidates += ["notepad"] if is_windows else ["nano", "vim", "vi"]

    commands: List[List[str]] = []
    for raw in raw_candidates:
        if not raw or not raw.strip():
            continue
        try:
            # posix=False preserva barras invertidas de caminhos do Windows; as aspas são removidas depois
            argv = [part.strip('"') for part in shlex.split(raw, posix=not is_windows)]
        except ValueError:
            continue
        if not argv:
            continue
        executable = shutil.which(argv[0])
        if executable and [executable, *argv[1:]] not in commands:
            commands.append([executable, *argv[1:]])
    return commands

def handle_rule_add() -> None:
    """
    Inicia o fluxo do comando /rule add.
    Permite escolher o escopo (global ou local), o método de entrada
    (digitação manual ou importação de arquivo .md) e sincroniza
    a base de regras no banco vetorial.
    """
    import tempfile
    import subprocess

    console.print("\n[bold magenta]=== Adicionar Regra / Anti-pattern ===[/bold magenta]")
    
    # 1. Escopo
    scope = questionary.select(
        "Escolha o escopo da regra:",
        choices=[
            questionary.Choice("Local (apenas para o projeto atual)", "local"),
            questionary.Choice("Global (para todos os projetos da máquina)", "global")
        ]
    ).ask()
    
    if not scope:
        console.print("[warning]Operação cancelada.[/warning]\n")
        return
        
    # 2. Tipo (Regra ou Anti-pattern)
    doc_type = questionary.select(
        "Selecione o tipo de diretriz:",
        choices=[
            questionary.Choice("Regra (Diretriz arquitetural recomendada)", "rules"),
            questionary.Choice("Anti-pattern (Prática a ser evitada)", "anti_patterns")
        ]
    ).ask()
    
    if not doc_type:
        console.print("[warning]Operação cancelada.[/warning]\n")
        return
        
    global_rules_dir = get_global_rules_dir()
    local_rules_dir = Path.cwd() / GOODFELLA_DIR / "rules"
    base_dir = local_rules_dir if scope == "local" else global_rules_dir
    target_dir = base_dir if doc_type == "rules" else base_dir / doc_type
    
    # 3. Método de entrada
    method = questionary.select(
        "Como deseja adicionar?",
        choices=[
            "Digitar manualmente (abre editor de texto)",
            "Importar arquivo existente (.md)"
        ]
    ).ask()
    
    if not method:
        console.print("[warning]Operação cancelada.[/warning]\n")
        return
        
    rule_name = ""
    rule_content = ""
    
    if method == "Digitar manualmente (abre editor de texto)":
        rule_name = Prompt.ask("Digite o nome da regra (ex: evitar_eval.md)").strip()
        if not rule_name:
            console.print("[warning]Operação cancelada por falta de nome.[/warning]\n")
            return
        if not rule_name.endswith(".md"):
            rule_name += ".md"
            
        initial_content = (
            f"# {rule_name.replace('.md', '').replace('_', ' ').title()}\n\n"
            "## Descrição\n"
            "Descreva aqui a regra ou anti-pattern...\n\n"
            "## Exemplos\n"
            "Insira exemplos de código correto e incorreto...\n"
        )
        
        editors = get_editor_commands()

        with tempfile.NamedTemporaryFile(suffix=".md", mode='w', delete=False, encoding='utf-8') as tf:
            tf.write(initial_content)
            tf_path = tf.name
            
        success = False
        for editor in editors:
            try:
                subprocess.call([*editor, tf_path])
                success = True
                break
            except OSError:
                continue

        if not success:
            fallback_names = "notepad" if os.name == "nt" else "nano, vim, vi"
            console.print(f"[danger]Nenhum editor de texto encontrado ($VISUAL, $EDITOR, {fallback_names}).[/danger]")
            console.print("[info]Configure a variável de ambiente $EDITOR ou use a opção de importação de arquivo.[/info]\n")
            try:
                os.unlink(tf_path)
            except OSError:
                pass
            return
            
        rule_content = Path(tf_path).read_text(encoding="utf-8")
        try:
            os.unlink(tf_path)
        except OSError:
            pass
            
        if not rule_content.strip() or rule_content == initial_content:
            console.print("[warning]Nenhuma alteração detectada. Regra não salva.[/warning]\n")
            return

    else:
        # Importar arquivo
        path_str = Prompt.ask("Digite o caminho do arquivo .md a ser importado").strip()
        if not path_str:
            console.print("[warning]Operação cancelada.[/warning]\n")
            return
            
        import_path = Path(path_str).expanduser().resolve()
        if not import_path.exists() or not import_path.is_file():
            console.print("[danger]Arquivo não encontrado ou inválido.[/danger]\n")
            return
            
        if import_path.suffix.lower() != ".md":
            console.print("[danger]Apenas arquivos Markdown (.md) são suportados.[/danger]\n")
            return
            
        try:
            rule_content = import_path.read_text(encoding="utf-8")
        except Exception as e:
            console.print(f"[danger]Erro ao ler o arquivo: {escape(str(e))}[/danger]\n")
            return
            
        suggested_name = import_path.name
        rule_name = Prompt.ask("Digite o nome de destino", default=suggested_name).strip()
        if not rule_name:
            rule_name = suggested_name
        if not rule_name.endswith(".md"):
            rule_name += ".md"
            
    # Salvar no destino
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        dest_path = target_dir / rule_name
        dest_path.write_text(rule_content, encoding="utf-8")
        console.print(f"[success]Regra salva em: {escape(str(dest_path.relative_to(Path.cwd()) if scope == 'local' else dest_path))}[/success]")
    except Exception as e:
        console.print(f"[danger]Erro ao salvar arquivo de regra: {escape(str(e))}[/danger]\n")
        return
        
    # Re-vetorizar (RAG Sync)
    with show_spinner("Sincronizando novas regras no banco vetorial..."):
        try:
            sync_rules()
        except Exception as e:
            console.print(f"[danger]Erro na sincronização de regras: {escape(str(e))}[/danger]\n")
            return
            
    console.print("[success]Regras sincronizadas com sucesso![/success]\n")



def handle_deep_review(cmd: str) -> Tuple[Optional[str], Optional[str]]:
    """
    Inicia o fluxo do comando /deep-review ("Curinga da Nuvem").
    Faz o bypass do banco vetorial e carrega fisicamente todo o repositório
    mais as regras ativas do projeto. Usa o prompt compartilhado com
    modo cross-file habilitado.
    """
    console.print("\n[bold magenta]=== Iniciando Deep Review ===[/bold magenta]")
    console.print("[info]Fazendo varredura completa do repositório (bypass RAG)...[/info]")

    valid_files = scan_workspace()

    if not valid_files:
        console.print("[warning]Nenhum arquivo válido encontrado no projeto.[/warning]")
        return None, None

    # Mesmo limite da indexação: evita ler (e enviar ao LLM) uma pasta gigante por engano
    config = load_config()
    limit = get_max_index_files(config)
    if len(valid_files) > limit:
        console.print(f"[danger]Deep Review abortado:[/danger] {escape(str(WorkspaceTooLargeError(len(valid_files), limit)))}\n")
        return None, None

    code_blocks = []
    file_names = []
    skipped_files = []
    total_chars = 0

    for f_path in valid_files:
        try:
            content = f_path.read_text(encoding="utf-8")
            rel_path = str(f_path.relative_to(Path.cwd()))
            numbered = add_line_numbers(content)
            formatted_content = f"--- Arquivo: {rel_path} ---\n{numbered}"
            code_blocks.append(formatted_content)
            file_names.append(rel_path)
            total_chars += len(formatted_content)
        except Exception as e:
            skipped_files.append(str(f_path))
            get_logger().warning("Arquivo ignorado no /deep-review (%s): %s", f_path, e)

    if skipped_files:
        console.print(f"[warning]{len(skipped_files)} arquivo(s) não puderam ser lidos e ficaram fora do Deep Review (detalhes em .goodfella/goodfella.log).[/warning]")

    # Todas as regras ativas, inteiras (bypass RAG), sem as seções desativadas no projeto
    disabled = get_disabled_rules()
    rule_files = {}
    for rule in list_active_rules():
        text = rule.render(disabled)
        if text.strip():
            rule_files[str(rule.path)] = text
            total_chars += len(text)

    rules_context = format_rules_context(rule_files)

    total_files = len(file_names)  # só os arquivos efetivamente lidos (os ilegíveis ficam de fora)
    approx_tokens = estimate_tokens(total_chars)

    console.print(f"\n[warning]O projeto contém {total_files} arquivos e ~{approx_tokens} tokens (incluindo as regras).[/warning]")
    window = get_context_window(config)
    if window and approx_tokens > window:
        console.print(
            f"[danger]Isso passa da janela de contexto do modelo ativo (~{window} tokens).[/danger] "
            "O provedor deve recusar o pedido (nuvem) ou cortar parte do conteúdo (Ollama). "
            "Prefira /review em pastas específicas, ou um modelo com janela maior."
        )
    console.print("Este comando enviará TODO O REPOSITÓRIO como contexto para o LLM.")
    console.print("Dependendo do provedor (ex: OpenAI, Anthropic, Gemini), isso pode [bold red]incorrer em altos custos[/bold red].")

    if not Confirm.ask("Deseja realmente prosseguir e realizar o Deep Review?"):
        console.print("[info]Operação cancelada.[/info]\n")
        return None, None

    # Monta o prompt usando a função compartilhada (modo deep: cross-file habilitado)
    system_prompt = build_review_prompt(
        code_blocks=code_blocks,
        rules_context=rules_context,
        file_names=file_names,
        is_deep=True
    )

    user_message = "/deep-review"

    return user_message, system_prompt


RULE_USAGE = (
    "Uso: /rule add · /rule list · /rule disable <nome|ID> · /rule enable <nome|ID> · /rule remove <nome>"
)

_SCOPE_LABELS = {"builtin": "embutida", "global": "global", "local": "local"}


def _resync_rules() -> None:
    try:
        with show_spinner("Atualizando as regras no banco vetorial..."):
            sync_rules()
    except Exception as e:
        get_logger().warning("Falha ao sincronizar regras: %s", e, exc_info=True)
        console.print(f"[warning]As regras serão atualizadas no próximo /refresh: {escape(str(e))}[/warning]")


def handle_rule_list() -> None:
    rules = list_rule_files()
    disabled = get_disabled_rules()
    if not rules:
        console.print("[info]Nenhuma regra encontrada.[/info]\n")
        return

    table = Table(title="Regras do projeto", show_lines=False, header_style="bold magenta")
    table.add_column("Nome", style="bold cyan")
    table.add_column("Tipo")
    table.add_column("Escopo")
    table.add_column("Seções (IDs)")
    table.add_column("Status")
    for rule in rules:
        ids = []
        for section in rule.sections:
            if not section.id:
                continue
            ids.append(f"[dim strike]{section.id}[/dim strike]" if section.id.lower() in disabled else section.id)
        status = "[danger]desativada[/danger]" if rule.is_disabled(disabled) else "[success]ativa[/success]"
        table.add_row(
            escape(rule.name),
            "anti-pattern" if rule.kind == "anti_pattern" else "regra",
            _SCOPE_LABELS.get(rule.scope, rule.scope),
            ", ".join(ids) or "-",
            status,
        )
    console.print()
    console.print(table)
    console.print("[dim]Desative uma regra inteira ou só uma seção: /rule disable ddd  ·  /rule disable SOLID-OCP[/dim]\n")


def handle_rule_toggle(name: str, disable: bool) -> None:
    if not name:
        console.print(f"[warning]Informe o nome da regra ou o ID da seção.[/warning] {RULE_USAGE}\n")
        return
    files, sections = find_rules(name)
    if not files and not sections:
        console.print(f"[warning]Nenhuma regra ou seção chamada {escape(name)}. Veja os nomes em /rule list.[/warning]\n")
        return
    canonical = sections[0].id if sections and not files else files[0].name if files else name
    changed = set_rule_disabled(canonical, disable)
    action = "desativada" if disable else "reativada"
    if not changed:
        console.print(f"[info]{escape(canonical)} já estava {'desativada' if disable else 'ativa'} neste projeto.[/info]\n")
        return
    console.print(f"[success]{escape(canonical)} {action} neste projeto[/success] [dim](.goodfella/config.toml)[/dim]")
    _resync_rules()
    console.print()


def handle_rule_remove(name: str) -> None:
    if not name:
        console.print(f"[warning]Informe o nome da regra.[/warning] {RULE_USAGE}\n")
        return
    files, _ = find_rules(name)
    if not files:
        console.print(f"[warning]Nenhuma regra chamada {escape(name)}. Veja os nomes em /rule list.[/warning]\n")
        return
    removable = [r for r in files if r.scope != SCOPE_BUILTIN]
    if not removable:
        console.print(f"[warning]{escape(name)} é uma regra embutida e não pode ser apagada.[/warning]")
        console.print(f"[info]Para não usá-la neste projeto: /rule disable {escape(files[0].name)}[/info]\n")
        return

    target = removable[0]
    if len(removable) > 1:
        labels = {f"{_SCOPE_LABELS[r.scope]}: {r.path}": r for r in removable}
        picked = questionary.select("Há mais de uma regra com esse nome. Qual apagar?", choices=list(labels)).ask()
        if not picked:
            console.print("[info]Operação cancelada.[/info]\n")
            return
        target = labels[picked]

    if not Confirm.ask(f"Apagar a regra {_SCOPE_LABELS[target.scope]} {escape(str(target.path))}?", default=False):
        console.print("[info]Operação cancelada.[/info]\n")
        return
    try:
        target.path.unlink()
    except OSError as e:
        console.print(f"[danger]Não foi possível apagar a regra:[/danger] {escape(str(e))}\n")
        return
    console.print("[success]Regra apagada.[/success]")
    _resync_rules()
    console.print()


def handle_rule(cmd: str) -> None:
    """Roteia /rule <subcomando> [argumento]."""
    parts = cmd.split(maxsplit=2)
    sub = parts[1].lower() if len(parts) > 1 else ""
    arg = parts[2].strip() if len(parts) > 2 else ""
    if sub == "add":
        handle_rule_add()
    elif sub in ("list", "ls"):
        handle_rule_list()
    elif sub == "disable":
        handle_rule_toggle(arg, disable=True)
    elif sub == "enable":
        handle_rule_toggle(arg, disable=False)
    elif sub in ("remove", "rm"):
        handle_rule_remove(arg)
    else:
        console.print(f"[info]{RULE_USAGE}[/info]\n")
