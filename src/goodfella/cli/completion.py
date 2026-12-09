"""
Autocompletar com Tab no REPL (GNU readline ou libedit, no macOS).

- "/re<Tab>"            -> comandos
- "/review src/<Tab>"   -> caminhos
- "explique @src/<Tab>" -> caminhos mencionados com @
- "/rule <Tab>"         -> subcomandos; "/rule disable <Tab>" -> nomes de regras e IDs de seções
"""

import os
from pathlib import Path
from typing import Callable, Iterable, List, Optional

from goodfella.core.constants import IGNORED_DIRS

PATH_COMMANDS = ("/review",)
RULE_SUBCOMMANDS = ("add", "list", "enable", "disable", "remove")
RULE_NAME_SUBCOMMANDS = ("enable", "disable", "remove")


def complete_path(prefix: str, base: Optional[Path] = None) -> List[str]:
    """Arquivos e pastas que começam com `prefix` (pastas terminam em "/"). Ocultos só se pedidos."""
    base = base or Path.cwd()
    directory, _, partial = prefix.rpartition("/")
    search_dir = base / directory if directory else base
    if prefix.startswith("/"):
        search_dir = Path(directory or "/")
    try:
        entries = sorted(os.scandir(search_dir), key=lambda e: e.name)
    except OSError:
        return []
    results = []
    for entry in entries:
        if not entry.name.startswith(partial):
            continue
        if entry.name.startswith(".") and not partial.startswith("."):
            continue
        is_dir = entry.is_dir()
        if is_dir and entry.name in IGNORED_DIRS and not partial:
            continue
        candidate = f"{directory}/{entry.name}" if directory or prefix.startswith("/") else entry.name
        results.append(candidate + "/" if is_dir else candidate)
    return results


class Completer:
    def __init__(self, commands: Iterable[str], rule_names: Callable[[], Iterable[str]]):
        self._commands = sorted(set(commands))
        self._rule_names = rule_names
        self._matches: List[str] = []

    def candidates(self, line: str, text: str) -> List[str]:
        """Sugestões para a palavra `text`, que termina no cursor da linha `line`."""
        before = line[: len(line) - len(text)] if line.endswith(text) else line
        words = before.split()

        if not words:
            if text.startswith("/"):
                return [c for c in self._commands if c.startswith(text)]
            if text.startswith("@"):
                return ["@" + p for p in complete_path(text[1:])]
            return []

        if text.startswith("@"):
            return ["@" + p for p in complete_path(text[1:])]

        command = words[0].lower()
        if command in PATH_COMMANDS:
            return complete_path(text)
        if command == "/rule":
            if len(words) == 1:
                return [s for s in RULE_SUBCOMMANDS if s.startswith(text)]
            if len(words) == 2 and words[1].lower() in RULE_NAME_SUBCOMMANDS:
                lowered = text.lower()
                return sorted({n for n in self._rule_names() if n.lower().startswith(lowered)})
        return []

    def complete(self, text: str, state: int) -> Optional[str]:
        """Interface do readline: chamado com state 0, 1, 2... até devolver None."""
        if state == 0:
            import readline

            try:
                self._matches = self.candidates(readline.get_line_buffer()[: readline.get_endidx()], text)
            except Exception:
                self._matches = []
        if state < len(self._matches):
            match = self._matches[state]
            # Sem espaço depois de pasta: o usuário continua digitando o caminho
            return match if match.endswith("/") else match + " "
        return None


def install_completer(readline_module, completer: Completer) -> None:
    """Liga o Tab ao completer. Só espaços separam palavras: "/", "@" e "." fazem parte do caminho."""
    readline_module.set_completer(completer.complete)
    readline_module.set_completer_delims(" \t\n")
    if "libedit" in (getattr(readline_module, "__doc__", "") or ""):
        readline_module.parse_and_bind("bind ^I rl_complete")
    else:
        readline_module.parse_and_bind("tab: complete")
