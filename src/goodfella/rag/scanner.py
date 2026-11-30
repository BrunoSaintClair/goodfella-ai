"""
Scanner Inteligente de arquivos para indexação (RAG).
"""

import os
from pathlib import Path
from typing import List, Union

from pathspec import GitIgnoreSpec

from goodfella.core.constants import IGNORED_DIRS, IGNORED_DIR_SUFFIXES, SUPPORTED_EXTENSIONS

def load_gitignore_spec(workspace_dir: Path) -> GitIgnoreSpec:
    """
    Lê o .gitignore do repositório ativo e o compila com a semântica oficial do git
    (âncoras, `**`, negação com `!`, diretórios com `/` final).
    """
    gitignore_path = workspace_dir / ".gitignore"
    lines: List[str] = []

    if gitignore_path.exists():
        with open(gitignore_path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()

    return GitIgnoreSpec.from_lines(lines)

def is_ignored(path: Path, workspace_dir: Path, gitignore_spec: GitIgnoreSpec) -> bool:
    """
    Decide se o caminho (arquivo ou pasta) deve ser ignorado pela indexação.
    Verifica a lista de constantes globais (IGNORED_DIRS) e o .gitignore ativo.
    """
    rel_path = path.relative_to(workspace_dir)

    # 1. Bloqueia imediatamente diretórios críticos da constante (ex: .git, node_modules)
    #    Pastas *.egg-info têm o nome do pacote como prefixo (ex: goodfella.egg-info), então são checadas pelo sufixo.
    for part in rel_path.parts:
        if part in IGNORED_DIRS or part.endswith(IGNORED_DIR_SUFFIXES):
            return True

    # 2. Se for arquivo, checar se a extensão é suportada (sem diferenciar maiúsculas: Foo.PY é Python).
    is_file = path.is_file()
    if is_file and path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        return True

    # 3. Match contra o .gitignore (diretórios recebem "/" final, como no git)
    rel_posix = rel_path.as_posix()
    if not is_file:
        rel_posix += "/"
    return gitignore_spec.match_file(rel_posix)

def scan_workspace(workspace_dir: Union[Path, str] = None) -> List[Path]:
    """
    Percorre a árvore de diretórios e retorna uma lista de arquivos 
    válidos para a ingestão.
    """
    if workspace_dir is None:
        workspace_dir = Path.cwd()
    elif isinstance(workspace_dir, str):
        workspace_dir = Path(workspace_dir)
        
    gitignore_spec = load_gitignore_spec(workspace_dir)
    valid_files = []
    
    for root, dirs, files in os.walk(workspace_dir):
        root_path = Path(root)
        
        # Filtra a lista de pastas. Se ela for ignorada, o os.walk não vai entrar nela.
        dirs[:] = [
            d for d in dirs 
            if not is_ignored(root_path / d, workspace_dir, gitignore_spec)
        ]
        
        # Verifica e adiciona os arquivos válidos
        for file in files:
            file_path = root_path / file
            if not is_ignored(file_path, workspace_dir, gitignore_spec):
                valid_files.append(file_path)
                
    return valid_files
