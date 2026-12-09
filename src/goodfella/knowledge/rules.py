"""
Carregamento e vetorização de Regras e Anti-Patterns.

Formato de um arquivo de regra (as regras do usuário podem ser texto livre; o formato só melhora
a busca e a citação):

    # Título
    **Aplica-se a:** ...           <- preâmbulo: vai junto de qualquer seção usada no review
    **Não se aplica a:** ...

    ## SOLID-SRP · Responsabilidade Única    <- seção com ID: unidade de busca, citação e desativação
    ...

Uma regra é identificada pelo nome do arquivo sem extensão (ex: "solid", "god_class"); uma seção,
pelo ID antes do "·" (ex: "SOLID-SRP"). Ambos podem ser desativados por projeto
(ver core/project_config.py).
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple, Union

from langchain_text_splitters import Language, RecursiveCharacterTextSplitter

from goodfella.core.config import get_global_rules_dir
from goodfella.core.env import GOODFELLA_DIR
from goodfella.core.logs import get_logger
from goodfella.core.project_config import get_disabled_rules
from goodfella.rag.db import get_chunk_settings, get_client, get_collection

SCOPE_BUILTIN = "builtin"
SCOPE_GLOBAL = "global"
SCOPE_LOCAL = "local"
ANTI_PATTERNS_DIR = "anti_patterns"

_SECTION_ID = re.compile(r"^([A-Z0-9][A-Z0-9_-]*)\s*·")


@dataclass(frozen=True)
class RuleSection:
    heading: str  # texto do "## ..." sem os marcadores
    text: str  # a seção inteira, com o cabeçalho

    @property
    def id(self) -> str:
        match = _SECTION_ID.match(self.heading)
        return match.group(1) if match else ""


@dataclass
class RuleFile:
    path: Path
    scope: str
    kind: str  # "rule" ou "anti_pattern"
    preamble: str
    sections: List[RuleSection] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.path.stem

    @property
    def label(self) -> str:
        return rule_label(str(self.path))

    @property
    def title(self) -> str:
        """Primeira linha "# ..." do arquivo (dá contexto a cada seção indexada)."""
        for line in self.preamble.splitlines():
            if line.startswith("# "):
                return line
        return f"# {self.label}"

    def is_disabled(self, disabled: Set[str]) -> bool:
        return self.name.lower() in disabled

    def active_sections(self, disabled: Set[str]) -> List[RuleSection]:
        return [s for s in self.sections if not (s.id and s.id.lower() in disabled)]

    def render(self, disabled: Set[str] = frozenset(), only: Optional[Iterable[str]] = None) -> str:
        """
        Preâmbulo + seções ativas. Com `only` (cabeçalhos de seção), só as seções escolhidas,
        na ordem do arquivo: é o que o /review manda ao modelo no lugar do arquivo inteiro.
        """
        chosen = set(only) if only is not None else None
        sections = [
            s for s in self.active_sections(disabled)
            if chosen is None or s.heading in chosen
        ]
        parts = [self.preamble.strip()] if self.preamble.strip() else []
        parts += [s.text.strip() for s in sections]
        return "\n\n".join(parts)


def rule_label(file_path: str) -> str:
    """solid.md -> SOLID, god_class.md -> GOD CLASS."""
    return Path(file_path).stem.replace("_", " ").upper()


def parse_rule_text(text: str) -> Tuple[str, List[RuleSection]]:
    """Separa o preâmbulo e as seções "## ". Cabeçalhos dentro de blocos de código são ignorados."""
    preamble: List[str] = []
    sections: List[Tuple[str, List[str]]] = []
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        if not in_fence and line.startswith("## "):
            sections.append((line[3:].strip(), [line]))
        elif sections:
            sections[-1][1].append(line)
        else:
            preamble.append(line)
    return "\n".join(preamble).strip(), [RuleSection(h, "\n".join(lines).strip()) for h, lines in sections]


def get_rules_directories(workspace_dir: Union[Path, str] = None) -> List[Path]:
    """
    Retorna a lista de diretórios onde as regras em Markdown devem ser procuradas.
    1. Builtin: <package>/knowledge
    2. Global: ~/.goodfella_rules
    3. Local: <workspace>/.goodfella/rules
    """
    if workspace_dir is None:
        workspace_dir = Path.cwd()
    elif isinstance(workspace_dir, str):
        workspace_dir = Path(workspace_dir)

    builtin_rules_dir = Path(__file__).parent
    global_rules_dir = get_global_rules_dir()
    local_rules_dir = workspace_dir / GOODFELLA_DIR / "rules"

    return [builtin_rules_dir, global_rules_dir, local_rules_dir]


def load_rule_file(path: Path, scope: str = SCOPE_LOCAL, base_dir: Optional[Path] = None) -> RuleFile:
    """Lê e divide um arquivo de regra. Propaga erros de leitura (quem chama decide o que fazer)."""
    text = path.read_text(encoding="utf-8")
    preamble, sections = parse_rule_text(text)
    relative_parts = path.relative_to(base_dir).parts if base_dir else path.parts
    kind = "anti_pattern" if ANTI_PATTERNS_DIR in relative_parts[:-1] else "rule"
    return RuleFile(path=path, scope=scope, kind=kind, preamble=preamble, sections=sections)


def list_rule_files(workspace_dir: Union[Path, str] = None) -> List[RuleFile]:
    """Todas as regras disponíveis (inclusive as desativadas), na ordem builtin, global, local."""
    scopes = (SCOPE_BUILTIN, SCOPE_GLOBAL, SCOPE_LOCAL)
    found: List[RuleFile] = []
    for scope, r_dir in zip(scopes, get_rules_directories(workspace_dir)):
        if not r_dir.is_dir():
            continue
        for md_file in sorted(r_dir.glob("**/*.md")):
            try:
                rule = load_rule_file(md_file.absolute(), scope, r_dir)
            except (UnicodeDecodeError, OSError) as e:
                get_logger().warning("Regra não carregada (%s): %s", md_file, e)
                continue
            if rule.preamble or rule.sections:
                found.append(rule)
    return found


def list_active_rules(workspace_dir: Union[Path, str] = None) -> List[RuleFile]:
    """Regras que valem para o projeto (sem as desativadas no .goodfella/config.toml)."""
    disabled = get_disabled_rules(workspace_dir)
    return [r for r in list_rule_files(workspace_dir) if not r.is_disabled(disabled)]


def find_rules(name: str, workspace_dir: Union[Path, str] = None) -> Tuple[List[RuleFile], List[RuleSection]]:
    """Regras cujo nome é `name` e seções cujo ID é `name` (sem diferenciar maiúsculas)."""
    key = name.strip().lower().removesuffix(".md")
    files: List[RuleFile] = []
    sections: List[RuleSection] = []
    for rule in list_rule_files(workspace_dir):
        if rule.name.lower() == key:
            files.append(rule)
        sections += [s for s in rule.sections if s.id and s.id.lower() == key]
    return files, sections


def _rule_chunks(rule: RuleFile, disabled: Set[str], splitter: RecursiveCharacterTextSplitter) -> List[Tuple[str, str]]:
    """(seção, texto) de cada trecho a indexar. Cada seção leva o título do arquivo, para a busca."""
    chunks: List[Tuple[str, str]] = []
    if rule.preamble:
        chunks += [("", c) for c in splitter.split_text(rule.preamble)]
    for section in rule.active_sections(disabled):
        chunks += [(section.heading, c) for c in splitter.split_text(f"{rule.title}\n{section.text}")]
    return chunks


def sync_rules(workspace_dir: Union[Path, str] = None) -> int:
    """
    Lê os arquivos de regras (.md) dos diretórios builtin, globais e locais,
    quebra-os por seção e os insere no banco vetorial.

    Os chunks inseridos recebem a flag "is_rule": True e o cabeçalho da seção de origem
    ("section"): o /review busca por trecho, mas manda ao modelo a seção inteira.
    Regras e seções desativadas no projeto não são indexadas (e saem do banco).
    """
    if workspace_dir is None:
        workspace_dir = Path.cwd()
    elif isinstance(workspace_dir, str):
        workspace_dir = Path(workspace_dir)

    client = get_client(workspace_dir)
    collection = get_collection(client)
    disabled = get_disabled_rules(workspace_dir)

    docs_to_add = []
    metadatas_to_add = []
    ids_to_add = []

    # Mesmo limite do código: trechos maiores que o modelo de embeddings lê perdem o final.
    # As regras são reprocessadas a cada sync, então uma troca de tamanho vale na hora.
    chunk_size, chunk_overlap = get_chunk_settings()
    splitter = RecursiveCharacterTextSplitter.from_language(
        language=Language.MARKDOWN,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap
    )

    indexed_count = 0

    for rule in list_rule_files(workspace_dir):
        if rule.is_disabled(disabled):
            continue
        abs_path = str(rule.path)
        for i, (section, chunk) in enumerate(_rule_chunks(rule, disabled, splitter)):
            docs_to_add.append(chunk)
            metadatas_to_add.append({
                "file_path": abs_path,
                "is_rule": True,
                "chunk_index": i,
                "section": section,
            })
            ids_to_add.append(f"RULE::{abs_path}::{i}")
        indexed_count += 1

    if docs_to_add:
        batch_size = 5000
        for i in range(0, len(docs_to_add), batch_size):
            collection.upsert(
                documents=docs_to_add[i:i + batch_size],
                metadatas=metadatas_to_add[i:i + batch_size],
                ids=ids_to_add[i:i + batch_size]
            )

    # Remove regras órfãs (arquivos apagados, seções removidas ou regras desativadas)
    try:
        existing_rules = collection.get(where={"is_rule": True})
        if existing_rules and existing_rules.get("ids"):
            current_rule_ids = set(ids_to_add)
            orphan_rule_ids = [rid for rid in existing_rules["ids"] if rid not in current_rule_ids]
            if orphan_rule_ids:
                collection.delete(ids=orphan_rule_ids)
    except Exception as e:
        get_logger().warning("Falha ao remover regras órfãs: %s", e, exc_info=True)

    return indexed_count


def select_rule_sections(metadatas: Iterable[Dict]) -> Dict[str, Optional[Set[str]]]:
    """
    Agrupa os trechos recuperados por arquivo de regra: arquivo -> cabeçalhos das seções a usar.
    None significa "o arquivo inteiro" (trecho de um índice antigo, sem a seção registrada).
    A ordem dos arquivos segue a relevância (o primeiro trecho de cada um).
    """
    selected: Dict[str, Optional[Set[str]]] = {}
    for meta in metadatas:
        path = (meta or {}).get("file_path")
        if not path:
            continue
        sections = selected.setdefault(path, set())
        if sections is None:
            continue
        if "section" not in meta:
            selected[path] = None
        elif meta["section"]:
            sections.add(meta["section"])
    return selected
