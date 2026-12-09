"""
Scanner Inteligente de arquivos para indexação (RAG).
"""

import os
from pathlib import Path
from typing import List, Optional, Sequence, Tuple, Union

from pathspec import GitIgnoreSpec

from goodfella.core.constants import (
    IGNORED_DIR_SUFFIXES,
    IGNORED_DIRS,
    IGNORED_FILE_SUFFIXES,
    IGNORED_FILENAMES,
    MAX_INDEXED_FILE_BYTES,
    SUPPORTED_EXTENSIONS,
)

# Arquivos sem extensão reconhecida, identificados pelo nome (comparação sem maiúsculas)
SUPPORTED_FILENAMES: frozenset[str] = frozenset({"dockerfile", "containerfile"})

# Um .gitignore e o diretório a que ele se refere (padrões são relativos a esse diretório)
ScopedSpec = Tuple[Path, GitIgnoreSpec]

def load_gitignore_spec(workspace_dir: Path) -> GitIgnoreSpec:
    """
    Lê o .gitignore do diretório informado e o compila com a semântica oficial do git
    (âncoras, `**`, negação com `!`, diretórios com `/` final).
    """
    gitignore_path = workspace_dir / ".gitignore"
    lines: List[str] = []

    if gitignore_path.is_file():
        try:
            # errors="replace": um byte inválido não pode impedir a leitura das demais regras
            with open(gitignore_path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
        except OSError:
            lines = []

    return GitIgnoreSpec.from_lines(lines)

def _is_ignored_dir_name(name: str) -> bool:
    return name in IGNORED_DIRS or name.endswith(IGNORED_DIR_SUFFIXES)

def _is_supported_file(path: Path) -> bool:
    name = path.name.lower()
    # Lockfiles e código minificado têm extensão suportada, mas são gerados por ferramentas
    if name in IGNORED_FILENAMES or name.endswith(IGNORED_FILE_SUFFIXES):
        return False
    if path.suffix.lower() in SUPPORTED_EXTENSIONS:
        supported = True
    else:
        # "Dockerfile", "Dockerfile.dev", "Containerfile" ...
        supported = name in SUPPORTED_FILENAMES or name.split(".", 1)[0] in SUPPORTED_FILENAMES
    if not supported:
        return False
    try:
        return path.stat().st_size <= MAX_INDEXED_FILE_BYTES
    except OSError:
        return True  # sumiu ou ficou ilegível: quem for ler trata o erro

def is_ignored(
    path: Path,
    workspace_dir: Path,
    gitignore_spec: GitIgnoreSpec,
    nested_specs: Optional[Sequence[ScopedSpec]] = None,
) -> bool:
    """
    Decide se o caminho (arquivo ou pasta) deve ser ignorado pela indexação.
    Verifica a lista de constantes globais (IGNORED_DIRS), as extensões suportadas
    e os .gitignore ativos: o da raiz e os de subpastas (`nested_specs`), do mais
    raso ao mais profundo, de modo que um `!padrão` mais profundo reverta o pai (como no git).
    """
    rel_path = path.relative_to(workspace_dir)

    # 1. Bloqueia imediatamente diretórios críticos da constante (ex: .git, node_modules, *.egg-info)
    for part in rel_path.parts:
        if _is_ignored_dir_name(part):
            return True

    # 2. Se for arquivo, checar se o tipo é suportado.
    is_file = path.is_file()
    if is_file and not _is_supported_file(path):
        return True

    # 3. Match contra os .gitignore (diretórios recebem "/" final, como no git).
    #    O último resultado conclusivo (ignorar/negar) prevalece.
    scoped: List[ScopedSpec] = [(workspace_dir, gitignore_spec), *(nested_specs or ())]
    ignored = False
    for base_dir, spec in scoped:
        try:
            rel_to_base = path.relative_to(base_dir)
        except ValueError:
            continue  # .gitignore de outra subárvore
        rel_posix = rel_to_base.as_posix()
        if not is_file:
            rel_posix += "/"
        result = spec.check_file(rel_posix).include
        if result is not None:
            ignored = result
    return ignored

def scan_workspace(workspace_dir: Union[Path, str] = None) -> List[Path]:
    """
    Percorre a árvore de diretórios e retorna uma lista de arquivos
    válidos para a ingestão.
    """
    # Absoluto: os chamadores comparam/derivam caminhos absolutos a partir do resultado
    workspace_dir = Path.cwd() if workspace_dir is None else Path(workspace_dir).absolute()

    gitignore_spec = load_gitignore_spec(workspace_dir)
    # .gitignore de subpastas, indexados pelo diretório onde estão
    nested_by_dir: dict[Path, List[ScopedSpec]] = {workspace_dir: []}
    valid_files = []

    for root, dirs, files in os.walk(workspace_dir):
        root_path = Path(root)
        nested = nested_by_dir.pop(root_path, [])

        if root_path != workspace_dir and ".gitignore" in files:
            nested = [*nested, (root_path, load_gitignore_spec(root_path))]

        # Filtra a lista de pastas. Se ela for ignorada, o os.walk não vai entrar nela.
        dirs[:] = [
            d for d in dirs
            if not is_ignored(root_path / d, workspace_dir, gitignore_spec, nested)
        ]
        for d in dirs:
            nested_by_dir[root_path / d] = nested

        # Verifica e adiciona os arquivos válidos
        for file in files:
            file_path = root_path / file
            if not is_ignored(file_path, workspace_dir, gitignore_spec, nested):
                valid_files.append(file_path)

    return valid_files
