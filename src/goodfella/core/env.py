"""
Gerenciamento de diretório e ambiente do projeto Goodfella.
"""

from pathlib import Path
from typing import List, Optional

GOODFELLA_DIR = ".goodfella"

def unsafe_workspace_reason(path: Optional[Path] = None) -> Optional[str]:
    """
    Retorna o motivo pelo qual `path` não deve ser indexado (raiz do sistema ou
    home do usuário), ou None se o diretório for seguro.
    """
    path = (path or Path.cwd()).resolve()
    if path == Path(path.anchor):
        return "o diretório raiz do sistema"
    if path == Path.home().resolve():
        return "o seu diretório home"
    return None

def _gitignore_covers_goodfella(lines: List[str]) -> bool:
    """
    Verifica com a semântica do git se o .gitignore já ignora .goodfella/ ou o seu conteúdo
    (cobre `.goodfella`, `/.goodfella/`, `.goodfella/*`, `.goodfella/**` etc.).
    """
    from pathspec import GitIgnoreSpec

    spec = GitIgnoreSpec.from_lines(lines)
    return spec.match_file(f"{GOODFELLA_DIR}/") or spec.match_file(f"{GOODFELLA_DIR}/vector_db/vectors.sqlite3")

def init_environment() -> None:
    """
    Inicializa o ambiente do Goodfella gerando a pasta oculta .goodfella/
    no diretório de execução atual e injetando a regra .goodfella/ no .gitignore
    do projeto para evitar commits acidentais do banco.
    """
    cwd = Path.cwd()
    goodfella_path = cwd / GOODFELLA_DIR
    
    goodfella_path.mkdir(parents=True, exist_ok=True)
    
    gitignore_path = cwd / ".gitignore"
    
    if gitignore_path.exists():
        with open(gitignore_path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
        
        if not _gitignore_covers_goodfella(content.splitlines()):
            with open(gitignore_path, "a", encoding="utf-8") as f:
                if content and not content.endswith("\n"):
                    f.write("\n")
                f.write(f"\n# Goodfella\n{GOODFELLA_DIR}/\n")
    else:
        with open(gitignore_path, "w", encoding="utf-8") as f:
            f.write(f"# Goodfella\n{GOODFELLA_DIR}/\n")