"""
Arquivos citados pelo usuário: alvos do /review (arquivos, pastas e globs) e menções @arquivo no chat.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from pathspec import GitIgnoreSpec

from goodfella.rag.scanner import scan_workspace

_GLOB_CHARS = re.compile(r"[*?\[]")
# @caminho no início da mensagem ou depois de espaço/abertura de parênteses ou aspas
# (e-mails como a@b.com não casam)
_MENTION = re.compile(r"(?:(?<=[\s(\[{\"'`])|^)@([^\s,;]+)")
_TRAILING_PUNCTUATION = ".,;:!?)]}\"'"


def add_line_numbers(content: str) -> str:
    """
    Adiciona numeração de linhas ao código-fonte ('1: def foo():'),
    para que o modelo cite linhas específicas.
    """
    lines = content.split('\n')
    return '\n'.join(f"{i + 1}: {line}" for i, line in enumerate(lines))


def display_path(path: Path, workspace_dir: Optional[Path] = None) -> str:
    """Caminho relativo ao projeto (posix) quando o arquivo está dentro dele; senão, o absoluto."""
    base = (workspace_dir or Path.cwd()).absolute()
    try:
        return path.absolute().relative_to(base).as_posix()
    except ValueError:
        return str(path)


@dataclass
class ExpandedTargets:
    files: List[str] = field(default_factory=list)  # caminhos para exibir/abrir, sem repetição
    missing: List[str] = field(default_factory=list)  # alvos que não viraram nenhum arquivo


def expand_targets(targets: Sequence[str], workspace_dir: Optional[Path] = None) -> ExpandedTargets:
    """
    Converte alvos em arquivos, na ordem dada:
    - arquivo existente: entra como está (mesmo se o .gitignore o ignorar: foi pedido pelo nome);
    - pasta: os arquivos indexáveis dentro dela (respeita .gitignore e as pastas ignoradas);
    - glob ("src/**/*.py", "*.ts"): com a semântica do .gitignore, sobre os arquivos indexáveis.
    """
    base = (workspace_dir or Path.cwd()).absolute()
    result = ExpandedTargets()
    workspace_files: Optional[List[Path]] = None

    def indexable() -> List[Path]:
        nonlocal workspace_files
        if workspace_files is None:
            workspace_files = scan_workspace(base)
        return workspace_files

    def add(name: str) -> None:
        if name not in result.files:
            result.files.append(name)

    for target in targets:
        path = Path(target).expanduser()
        full = path if path.is_absolute() else base / path
        if full.is_file():
            add(target if not path.is_absolute() else display_path(full, base))
        elif full.is_dir():
            inside = [p for p in indexable() if p == full or full in p.parents]
            if not inside:
                result.missing.append(target)
            for p in sorted(inside):
                add(display_path(p, base))
        elif _GLOB_CHARS.search(target):
            spec = GitIgnoreSpec.from_lines([target])
            matched = sorted(p for p in indexable() if spec.match_file(display_path(p, base)))
            if not matched:
                result.missing.append(target)
            for p in matched:
                add(display_path(p, base))
        else:
            result.missing.append(target)
    return result


def extract_mentions(text: str, workspace_dir: Optional[Path] = None) -> Tuple[List[str], List[str]]:
    """
    Menções @arquivo, @pasta/ ou @glob numa mensagem do chat.
    Retorna (arquivos encontrados, menções que parecem caminho mas não existem).
    Menções que não parecem caminho (ex: @property num trecho colado) são ignoradas.
    """
    base = (workspace_dir or Path.cwd()).absolute()
    targets: List[str] = []
    for raw in _MENTION.findall(text):
        candidate = raw
        # "@app.py?" e "(@app.py)": tira a pontuação do fim enquanto o caminho não existir
        while candidate and not (base / candidate).exists() and candidate[-1] in _TRAILING_PUNCTUATION:
            candidate = candidate[:-1]
        if candidate:
            targets.append(candidate)

    expanded = expand_targets(targets, base)
    missing = [m for m in expanded.missing if "/" in m or "." in m or _GLOB_CHARS.search(m)]
    return expanded.files, missing


def build_files_context(
    files: Sequence[str],
    max_chars: int,
    workspace_dir: Optional[Path] = None,
) -> Tuple[str, List[str], List[str]]:
    """
    Conteúdo numerado dos arquivos, até `max_chars` no total.
    Retorna (contexto, arquivos incluídos, arquivos que ficaram de fora por tamanho ou erro de leitura).
    """
    base = (workspace_dir or Path.cwd()).absolute()
    parts: List[str] = []
    included: List[str] = []
    omitted: List[str] = []
    used = 0
    for name in files:
        path = Path(name)
        full = path if path.is_absolute() else base / path
        try:
            content = full.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            omitted.append(name)
            continue
        block = f'<arquivo caminho="{name}">\n{add_line_numbers(content)}\n</arquivo>'
        if used + len(block) > max_chars:
            omitted.append(name)
            continue
        parts.append(block)
        included.append(name)
        used += len(block)
    return "\n\n".join(parts), included, omitted
