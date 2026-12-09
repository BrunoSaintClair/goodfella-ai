"""
Módulo responsável pelos comandos utilitários da CLI.
"""

import os
import re
import shlex
import shutil
import questionary
from rich.markup import escape
from rich.prompt import Prompt, Confirm
from pathlib import Path
from typing import Tuple, Optional, List, Dict

from goodfella.rag.scanner import scan_workspace

import time
from goodfella.core.logs import get_logger
from goodfella.cli.ui import console, show_spinner, show_timer_spinner
from goodfella.core.config import load_config, save_config, get_api_key, get_global_rules_dir, get_max_index_files, DEFAULT_CONFIG
from goodfella.core.env import init_environment, GOODFELLA_DIR
from goodfella.rag.db import get_client, get_collection, get_collection_name, get_embedding_settings
from goodfella.rag.chunker import run_indexing_pipeline
from goodfella.rag.sync import WorkspaceTooLargeError
from goodfella.knowledge.rules import sync_rules, get_rules_directories
from goodfella.llm.factory import is_provider_installed, provider_install_hint

def extract_code_signals(code: str) -> str:
    """
    Extrai sinais semânticos do código-fonte via regex para gerar
    queries mais relevantes na busca de regras no RAG.
    
    Captura: nomes de classes, funções, imports e docstrings.
    Retorna uma string descritiva para usar como query semântica.
    """
    signals = []
    
    # Classes
    classes = re.findall(r'^class\s+(\w+)', code, re.MULTILINE)
    if classes:
        signals.append(f"classes: {', '.join(classes)}")
        if len(classes) == 1:
            # Conta métodos da classe para detectar god class
            methods = re.findall(r'^    def\s+(\w+)', code, re.MULTILINE)
            if len(methods) > 10:
                signals.append(f"classe com {len(methods)} métodos (possível god class)")
    
    # Funções top-level
    functions = re.findall(r'^def\s+(\w+)', code, re.MULTILINE)
    if functions:
        signals.append(f"funções: {', '.join(functions[:10])}")
    
    # Imports (indica dependências e acoplamento)
    imports = re.findall(r'^(?:from\s+\S+\s+)?import\s+(.+)$', code, re.MULTILINE)
    if len(imports) > 8:
        signals.append(f"{len(imports)} imports (alto acoplamento)")
    
    if not signals:
        # Fallback: primeiras linhas significativas do código
        lines = [l.strip() for l in code.split('\n') if l.strip() and not l.strip().startswith('#')]
        signals.append(' '.join(lines[:5]))
    
    return ' | '.join(signals)


def add_line_numbers(content: str) -> str:
    """
    Adiciona numeração de linhas ao código-fonte.
    Ex: '1: def foo():'
    
    Permite que o LLM cite linhas específicas no review.
    """
    lines = content.split('\n')
    numbered = [f"{i+1}: {line}" for i, line in enumerate(lines)]
    return '\n'.join(numbered)


def format_rules_context(rule_files: Dict[str, str]) -> str:
    """
    Formata as regras recuperadas do RAG com labels identificáveis.
    
    Converte o file_path em um label legível:
      /path/to/solid.md → SOLID
      /path/to/god_class.md → GOD CLASS
    
    Cada regra é envolvida em delimitadores claros para o LLM referenciar.
    """
    if not rule_files:
        return "Nenhuma regra disponível."
    
    formatted_parts = []
    for file_path, content in rule_files.items():
        # Deriva o label do nome do arquivo
        filename = Path(file_path).stem  # 'solid', 'god_class', etc.
        label = filename.replace('_', ' ').upper()  # 'SOLID', 'GOD CLASS'
        
        formatted_parts.append(
            f"=== REGRA: {label} ===\n"
            f"{content.strip()}\n"
            f"=== FIM REGRA: {label} ==="
        )
    
    return '\n\n'.join(formatted_parts)


def parse_review_args(args: str) -> List[str]:
    """
    Converte os argumentos de /review em caminhos, sem duplicatas e na ordem dada.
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


def build_review_prompt(
    code_blocks: List[str],
    rules_context: str,
    file_names: List[str],
    is_deep: bool = False
) -> str:
    """
    Monta o system prompt para /review ou /deep-review.
    
    Compartilha a mesma estrutura de saída entre ambos os comandos,
    variando apenas as restrições de escopo.
    """
    combined_code = '\n\n'.join(code_blocks)
    files_list = ', '.join(f'`{f}`' for f in file_names)
    
    # Restrição de escopo: /review é estrito, /deep-review permite cross-file
    if is_deep:
        scope_rule = (
            "Você tem acesso ao código-fonte INTEGRAL do projeto. "
            "Analise relações entre módulos e problemas cross-file."
        )
    else:
        scope_rule = (
            f"ATENÇÃO: Analise EXCLUSIVAMENTE os arquivos listados: {files_list}. "
            "NÃO mencione, cite ou invente nomes de arquivos que não estejam nessa lista. "
            "Se precisar referenciar algo externo, diga apenas 'dependência externa'."
        )
    
    system_prompt = (
        "Você é o Goodfella, um Arquiteto de Software rigoroso.\n\n"
        f"{scope_rule}\n\n"
        "REGRAS DE CONDUTA OBRIGATÓRIAS (LEIA ATENTAMENTE):\n"
        "1. ZERO ALUCINAÇÃO: Cite apenas classes, funções e linhas que existem exatamente no código enviado.\n"
        "2. AGRUPE PROBLEMAS: Nunca repita o mesmo problema. Se ocorrer em várias linhas, cite o intervalo (ex: L10-L15).\n"
        "3. USO vs DEFINIÇÃO: Apenas usar/importar uma classe não significa que ela foi definida sem implementação.\n"
        "4. NÃO DESOBEDEÇA O FORMATO: Você não tem permissão para criar seções como 'Recomendações' ou 'Exemplo'.\n"
        "5. NÃO REPITA INSTRUÇÕES: O seu output deve conter apenas a análise, não repita estas regras.\n\n"
        "REGRAS ARQUITETURAIS DO PROJETO:\n"
        f"{rules_context}\n\n"
        "CÓDIGO-FONTE PARA ANÁLISE:\n"
        f"{combined_code}\n\n"
        "Você DEVE responder ESTRITAMENTE no formato Markdown abaixo, preenchendo os campos entre < > com a sua análise:\n\n"
        "## Veredito\n"
        "<Sua frase de veredito aqui>\n\n"
        "## Problemas\n"
        "<Se não houver problemas, escreva apenas: 'Nenhum problema estrutural encontrado'>\n\n"
        "### <NÍVEL DE GRAVIDADE> <Nome do Problema>\n"
        "- **Arquivo:** <nome_do_arquivo>:L<linha>\n"
        "- **Regra Violada:** <Nome da regra>\n"
        "- **Problema:** <Descrição do problema>\n"
        "- **Correção:** <Sugestão de correção>\n\n"
    )
    
    return system_prompt

def handle_setup() -> None:
    """
    Inicia o assistente de configuração para definir provedor e chaves de API.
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

    if not is_provider_installed(provider):
        # A configuração é salva mesmo assim: o usuário pode instalar o suporte depois
        console.print(f"[warning]O suporte ao provedor {escape(provider)} não está instalado.[/warning]")
        console.print(f"[info]Instale com:[/info] {escape(provider_install_hint(provider))}")
    
    current_model = config["models"].get(provider, "")
    console.print(f"[info]Atenção: O nome do modelo deve ser escrito EXATAMENTE como exigido pelo {escape(provider)}.[/info]")
    console.print(f"[dim]💡 O valor entre parênteses é o modelo atual (pressione Enter para mantê-lo).[/dim]")
    model = Prompt.ask(f"Digite o modelo para {escape(provider)}", default=current_model)
    if model.strip():
        config["models"][provider] = model.strip()
    
    if provider != "ollama":
        current_key = config["api_keys"].get(provider, "")
        prompt_msg = f"Digite a API Key para {provider}"
        if current_key:
            prompt_msg += " (deixe em branco para manter a atual; ou use a variável de ambiente)"
            
        console.print("[dim]🔒 Por segurança, a chave digitada não será exibida no terminal.[/dim]")
        key = Prompt.ask(prompt_msg, password=True, default="", show_default=False)
        if key.strip():
            config["api_keys"][provider] = key.strip()
    
    save_config(config)
    console.print("[success]Configuração salva com sucesso![/success]\n")

def handle_status() -> None:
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
    
    if provider != "ollama":
        key_status = "[success]Configurada[/success]" if has_key else "[danger]Não Configurada[/danger]"
        console.print(f"[info]API Key ({escape(provider)}):[/info] {key_status}")
        if not is_provider_installed(provider):
            console.print(f"[danger]Suporte ao provedor não instalado.[/danger] Instale com: {escape(provider_install_hint(provider))}")
    
    embedding = get_embedding_settings()
    embedding_label = "padrão (all-MiniLM-L6-v2, ONNX embutido)" if embedding["provider"] != "ollama" else f"Ollama ({escape(embedding['model'])})"
    console.print(f"[info]Embeddings:[/info] {embedding_label}")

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
    
    commands = [
        ("/help", "Exibe mensagem de ajuda com todos os comandos."),
        ("/setup", "Configura provedor (Ollama, OpenAI, Gemini, Anthropic, DeepSeek) e chaves de API."),
        ("/status", "Mostra o status atual: provedor ativo, chaves e tamanho do banco vetorial."),
        ("/refresh", "Força a sincronização dos arquivos do projeto com o banco vetorial local."),
        ("/rebuild", "Apaga fisicamente o banco vetorial e reconstrói do zero (útil para corrupções)."),
        ("/review [arquivos]", "Inicia revisão de código cruzada com regras arquiteturais via RAG."),
        ("/deep-review", "Faz o bypass do RAG e envia todo o projeto + regras ao provedor ativo (pode ser caro em nuvem)."),
        ("/rule add", "Adiciona uma nova regra ou anti-pattern ao projeto (local ou global)."),
        ("/clear", "Limpa a tela do terminal."),
        ("/reset", "Apaga o histórico de conversação atual."),
        ("/exit ou /quit", "Encerra a aplicação.")
    ]
    
    for cmd, desc in commands:
        console.print(f"  [bold cyan]{escape(cmd)}[/bold cyan] - {escape(desc)}")
    console.print()

def handle_review(cmd: str) -> Tuple[Optional[str], Optional[str]]:
    """
    Inicia o fluxo do comando /review.
    - Se chamado sem argumentos, exibe menu interativo para escolha de arquivos.
    - Se chamado com argumentos, pega os caminhos passados.
    Lê os arquivos, extrai sinais semânticos para queries RAG, busca regras
    relevantes, e monta o prompt de review com código numerado.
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
        files_to_review = parse_review_args(parts[1])
        if not files_to_review:
            console.print("[warning]Nenhum arquivo informado.[/warning]")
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
        signal = extract_code_signals(content)
        queries.append(f"{filename}: {signal}")
    
    if not queries:
        queries = ["regras arquiteturais boas práticas"]
        
    try:
        with show_timer_spinner("Buscando regras no Banco Vetorial...") as renderable:
            # Busca regras relevantes no RAG usando sinais semânticos do código.
            # Abrir o banco fica dentro do try: se falhar, o review segue sem regras.
            col = get_collection(get_client())
            results = col.query(
                query_texts=queries,
                n_results=5,
                where={"is_rule": True}
            )
            elapsed = time.time() - renderable.start_time
        console.print(f"[info]Busca concluída em {elapsed:.1f}s usando {len(queries)} queries semânticas[/info]")
        
        # Deduplicação por file_path — evita trazer chunks do mesmo arquivo de regra
        unique_rule_files = {}
        if results and results.get("metadatas"):
            for meta_list in results["metadatas"]:
                if meta_list:
                    for meta in meta_list:
                        fp = meta.get("file_path", "")
                        if fp and fp not in unique_rule_files:
                            try:
                                content = Path(fp).read_text(encoding="utf-8")
                                unique_rule_files[fp] = content
                            except Exception as e:
                                get_logger().warning("Regra recuperada não pôde ser lida (%s): %s", fp, e)

        rules_context = format_rules_context(unique_rule_files)
    except Exception as e:
        console.print(f"[warning]Aviso: Falha ao buscar regras no RAG: {escape(str(e))}[/warning]")
        rules_context = "Nenhuma regra disponível."
    
    # Só os arquivos efetivamente lidos entram no escopo: citar um arquivo ausente
    # no prompt estrito induziria o modelo a alucinar sobre um código que não recebeu.
    reviewed_files = list(raw_contents.keys())

    # Monta o prompt usando a função compartilhada (modo estrito: só arquivos selecionados)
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
    mais os arquivos de regras (.md). Usa o prompt compartilhado com
    modo cross-file habilitado.
    """
    console.print("\n[bold magenta]=== Iniciando Deep Review ===[/bold magenta]")
    console.print("[info]Fazendo varredura completa do repositório (bypass RAG)...[/info]")
    
    valid_files = scan_workspace()
    
    if not valid_files:
        console.print("[warning]Nenhum arquivo válido encontrado no projeto.[/warning]")
        return None, None

    # Mesmo limite da indexação: evita ler (e enviar ao LLM) uma pasta gigante por engano
    limit = get_max_index_files(load_config())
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
            
    # Carrega TODAS as regras (bypass RAG)
    rule_files = {}
    rules_dirs = get_rules_directories()
    for r_dir in rules_dirs:
        if not r_dir.exists() or not r_dir.is_dir():
            continue
        for md_file in r_dir.glob("**/*.md"):
            try:
                content = md_file.read_text(encoding="utf-8")
                rule_files[str(md_file.absolute())] = content
                total_chars += len(content)
            except Exception as e:
                get_logger().warning("Regra ignorada no /deep-review (%s): %s", md_file, e)
    
    rules_context = format_rules_context(rule_files)
                
    total_files = len(file_names)  # só os arquivos efetivamente lidos (os ilegíveis ficam de fora)
    approx_tokens = total_chars // 4
    
    console.print(f"\n[warning]O projeto contém {total_files} arquivos e ~{approx_tokens} tokens (incluindo as regras).[/warning]")
    console.print("Este comando enviará TODO O REPOSITÓRIO como contexto para o LLM.")
    console.print("Dependendo do provedor (ex: OpenAI, Anthropic, Gemini), isso pode [bold red]incorrer em altos custos[/bold red].")
    console.print("Dica: Use LLMs que suportam 'Prompt Caching'.")
    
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
