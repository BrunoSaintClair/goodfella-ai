"""
Sinais de código para a busca de regras no RAG.

O /review não manda o arquivo inteiro para a busca: manda um resumo (nomes de classes e
funções, quantidade de imports e de métodos públicos), que aproxima a consulta do vocabulário
das regras. A análise é por regex, por família de linguagem: não é um parser, só precisa
acertar o suficiente para orientar a busca.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from goodfella.core.constants import (
    GOD_CLASS_MIN_CONSTRUCTOR_PARAMS,
    GOD_CLASS_MIN_LINES,
    GOD_CLASS_MIN_PUBLIC_METHODS,
    HIGH_COUPLING_MIN_IMPORTS,
)

MAX_LISTED_NAMES = 10

_M = re.MULTILINE

# Palavras que regex de "nome(...) {" capturariam em linguagens com chaves
_CONTROL_KEYWORDS = frozenset({
    "if", "for", "while", "switch", "catch", "return", "function", "else", "do",
    "try", "using", "lock", "foreach", "synchronized", "new", "sizeof", "with",
})

# Construtores: não são API de negócio nem dizem nada sobre o domínio do arquivo
_CONSTRUCTOR_NAMES = frozenset({"constructor", "__construct", "initialize", "init"})

# Modificadores que tornam um membro não público nas linguagens que os usam
_NON_PUBLIC_MODIFIER = re.compile(r"\b(?:private|protected|fileprivate|internal)\b")


@dataclass(frozen=True)
class LanguageSpec:
    # Grupo 1: nome do tipo (classe, struct, interface...)
    types: re.Pattern
    # Grupo 1: o que vem antes do nome (modificadores, receptor); grupo 2: nome da função/método
    functions: re.Pattern
    count_imports: Callable[[str], int]
    is_public: Callable[[str, str], bool]
    # Python: métodos são as definições indentadas; nas demais, toda função de um arquivo
    # com uma só classe é tratada como método dela (aproximação suficiente para o sinal)
    is_method: Optional[Callable[[str], bool]] = None
    # Onde termina o corpo de um tipo: "indent" (Python), "braces" ({...}) ou "rest" (até o fim
    # do arquivo; Go/Rust/Ruby/Elixir, cujos métodos ficam fora do bloco do tipo ou fecham com `end`)
    body: str = "braces"
    # Recebe o nome do tipo e devolve padrões que terminam no "(" da lista de parâmetros do construtor
    constructors: Callable[[str], List[str]] = lambda name: []


def _line_counter(pattern: str) -> Callable[[str], int]:
    compiled = re.compile(pattern, _M)
    return lambda code: len(compiled.findall(code))


def _count_go_imports(code: str) -> int:
    single = len(re.findall(r'^import\s+(?:[\w.]+\s+)?"', code, _M))
    blocks = re.findall(r"^import\s*\((.*?)^\)", code, _M | re.DOTALL)
    return single + sum(len(re.findall(r'"[^"\n]+"', block)) for block in blocks)


def _public_unless_modifier(prefix: str, name: str) -> bool:
    return not _NON_PUBLIC_MODIFIER.search(prefix)


def _public_if_declared(prefix: str, name: str) -> bool:
    # Java/C#: sem "public" o membro é package-private/private
    return re.search(r"\bpublic\b", prefix) is not None


_PYTHON = LanguageSpec(
    types=re.compile(r"^class\s+(\w+)", _M),
    functions=re.compile(r"^([ \t]*(?:async[ \t]+)?)def\s+(\w+)", _M),
    count_imports=_line_counter(r"^[ \t]*(?:from\s+\S+\s+)?import\s+"),
    is_public=lambda prefix, name: not name.startswith("_"),
    is_method=lambda prefix: prefix[:1] in (" ", "\t"),
    body="indent",
    constructors=lambda name: [r"^[ \t]+def[ \t]+__init__[ \t]*\("],
)

_JS = LanguageSpec(
    types=re.compile(r"^[ \t]*(?:export[ \t]+)?(?:default[ \t]+)?(?:abstract[ \t]+)?class[ \t]+(\w+)", _M),
    functions=re.compile(
        r"^([ \t]*(?:export[ \t]+)?(?:default[ \t]+)?(?:async[ \t]+)?function[ \t]*\*?[ \t]*)(\w+)"
        r"|^([ \t]*(?:export[ \t]+)?(?:const|let)[ \t]+)(\w+)[ \t]*(?::[^=\n]+)?=[ \t]*(?:async[ \t]+)?(?:\([^)\n]*\)|\w+)[ \t]*(?::[^=\n]+)?=>"
        r"|^([ \t]+(?:(?:public|private|protected|static|async|readonly|override|abstract|get|set)[ \t]+)*)(#?\w+)[ \t]*(?:<[^>\n]*>)?\([^)\n]*\)[ \t]*(?::[^{\n]+)?\{",
        _M,
    ),
    count_imports=_line_counter(r"^[ \t]*import[ \t]|\brequire\(\s*['\"]"),
    is_public=lambda prefix, name: not name.startswith("#") and _public_unless_modifier(prefix, name),
    constructors=lambda name: [r"^[ \t]*constructor[ \t]*\("],
)

# Java, C#: métodos são reconhecidos por terem ao menos um modificador (evita casar chamadas)
_JAVA_LIKE = LanguageSpec(
    types=re.compile(r"^[ \t]*(?:[\w@]+[ \t]+)*(?:class|interface|record|enum|struct)[ \t]+(\w+)", _M),
    functions=re.compile(
        r"^([ \t]*(?:(?:public|private|protected|internal|static|final|abstract|synchronized|override|"
        r"virtual|async|sealed|partial|default|native)[ \t]+)+)[\w<>\[\],.?]+(?:[ \t]*<[^>\n]*>)?[ \t]+(\w+)[ \t]*\(",
        _M,
    ),
    count_imports=_line_counter(r"^[ \t]*(?:import|using)[ \t]+(?!\()[\w.]"),
    is_public=_public_if_declared,
    constructors=lambda name: [rf"^[ \t]*(?:(?:public|protected|private|internal)[ \t]+)*{re.escape(name)}[ \t]*\("],
)

_KOTLIN_SCALA_SWIFT = LanguageSpec(
    types=re.compile(
        r"^[ \t]*(?:[\w@]+[ \t]+)*(?:class|interface|object|trait|struct|protocol|enum)[ \t]+(\w+)", _M
    ),
    functions=re.compile(r"^([ \t]*(?:[\w@]+[ \t]+)*)(?:fun|def|func)[ \t]+(?:<[^>\n]*>[ \t]*)?(?:[\w.]+\.)?(\w+)", _M),
    count_imports=_line_counter(r"^[ \t]*import[ \t]"),
    is_public=_public_unless_modifier,
    # Kotlin/Scala: construtor primário na declaração; Kotlin secundário e Swift: constructor/init
    constructors=lambda name: [
        rf"^[ \t]*(?:[\w@]+[ \t]+)*class[ \t]+{re.escape(name)}[ \t]*(?:<[^>\n]*>)?[ \t]*(?:\w+[ \t]+)*(?:constructor[ \t]*)?\(",
        r"^[ \t]+(?:[\w@]+[ \t]+)*(?:constructor|init)[ \t]*\(",
    ],
)

_GO = LanguageSpec(
    types=re.compile(r"^type[ \t]+(\w+)[ \t]+(?:struct|interface)\b", _M),
    functions=re.compile(r"^(func[ \t]+(?:\([^)\n]*\)[ \t]*)?)(\w+)", _M),
    count_imports=_count_go_imports,
    is_public=lambda prefix, name: name[:1].isupper(),  # exportado = inicial maiúscula
    body="rest",
    constructors=lambda name: [rf"^func[ \t]+New{re.escape(name)}[ \t]*\("],
)

_RUST = LanguageSpec(
    types=re.compile(r"^[ \t]*(?:pub(?:\([^)\n]*\))?[ \t]+)?(?:struct|enum|trait)[ \t]+(\w+)", _M),
    functions=re.compile(
        r"^([ \t]*(?:pub(?:\([^)\n]*\))?[ \t]+)?(?:(?:async|const|unsafe|extern(?:[ \t]+\"\w+\")?)[ \t]+)*)fn[ \t]+(\w+)", _M
    ),
    count_imports=_line_counter(r"^[ \t]*(?:pub[ \t]+)?use[ \t]"),
    is_public=lambda prefix, name: re.search(r"\bpub\b", prefix) is not None,
    body="rest",
    constructors=lambda name: [r"^[ \t]*(?:pub(?:\([^)\n]*\))?[ \t]+)?fn[ \t]+new[ \t]*\("],
)

_RUBY = LanguageSpec(
    types=re.compile(r"^[ \t]*(?:class|module)[ \t]+([\w:]+)", _M),
    functions=re.compile(r"^([ \t]*)def[ \t]+(?:self\.)?(\w+[?!=]?)", _M),
    count_imports=_line_counter(r"^[ \t]*require(?:_relative)?[ \t(]"),
    is_public=lambda prefix, name: True,  # a visibilidade vem de blocos `private`; não vale o custo
    body="rest",
    constructors=lambda name: [r"^[ \t]*def[ \t]+initialize[ \t]*\("],
)

_PHP = LanguageSpec(
    types=re.compile(r"^[ \t]*(?:(?:abstract|final|readonly)[ \t]+)*(?:class|interface|trait|enum)[ \t]+(\w+)", _M),
    functions=re.compile(r"^([ \t]*(?:(?:public|private|protected|static|abstract|final)[ \t]+)*)function[ \t]+&?(\w+)", _M),
    count_imports=_line_counter(r"^[ \t]*(?:use[ \t]+[\w\\]|(?:require|include)(?:_once)?[ \t(])"),
    is_public=_public_unless_modifier,
    constructors=lambda name: [r"^[ \t]*(?:(?:public|private|protected)[ \t]+)*function[ \t]+__construct[ \t]*\("],
)

_ELIXIR = LanguageSpec(
    types=re.compile(r"^[ \t]*defmodule[ \t]+([\w.]+)", _M),
    functions=re.compile(r"^([ \t]*def(?:p|macrop?)?)[ \t]+(\w+[?!]?)", _M),
    count_imports=_line_counter(r"^[ \t]*(?:alias|import|use|require)[ \t]+[A-Z]"),
    is_public=lambda prefix, name: not prefix.rstrip().endswith(("defp", "defmacrop")),
    body="rest",
)

_C_LIKE = LanguageSpec(
    types=re.compile(r"^[ \t]*(?:template[ \t]*<[^>\n]*>[ \t]*)?(?:class|struct)[ \t]+(\w+)[^;\n]*$", _M),
    # Definições: "tipo nome(args) {" ou "Classe::nome(args) {", com a chave na mesma linha ou na seguinte
    functions=re.compile(
        r"^([ \t]*(?:[\w:<>,*&~]+[ \t*&]+)+)(?:\w+::)?(~?\w+)[ \t]*\([^;{}]*\)[ \t]*(?:const[ \t]*)?(?:override[ \t]*)?\n?[ \t]*\{",
        _M,
    ),
    count_imports=_line_counter(r"^[ \t]*#[ \t]*include\b"),
    is_public=lambda prefix, name: not re.search(r"\bstatic\b", prefix),
    constructors=lambda name: [rf"^[ \t]*(?:explicit[ \t]+)?(?:{re.escape(name)}::)?{re.escape(name)}[ \t]*\("],
)

LANGUAGE_BY_EXTENSION: Dict[str, LanguageSpec] = {
    ".py": _PYTHON,
    ".js": _JS, ".jsx": _JS, ".ts": _JS, ".tsx": _JS,
    ".java": _JAVA_LIKE, ".cs": _JAVA_LIKE,
    ".kt": _KOTLIN_SCALA_SWIFT, ".scala": _KOTLIN_SCALA_SWIFT, ".swift": _KOTLIN_SCALA_SWIFT,
    ".go": _GO,
    ".rs": _RUST,
    ".rb": _RUBY,
    ".php": _PHP,
    ".ex": _ELIXIR, ".exs": _ELIXIR,
    ".c": _C_LIKE, ".h": _C_LIKE, ".cpp": _C_LIKE, ".hpp": _C_LIKE,
}


def _find_functions(spec: LanguageSpec, code: str) -> List[Tuple[str, str]]:
    """(prefixo, nome) de cada definição, na ordem do arquivo."""
    found: List[Tuple[str, str]] = []
    for match in spec.functions.finditer(code):
        groups = match.groups()
        # Padrões com alternativas têm vários pares (prefixo, nome); vale o primeiro preenchido
        for i in range(0, len(groups), 2):
            if groups[i + 1]:
                name = groups[i + 1]
                is_dunder = name.startswith("__") and name.endswith("__")  # __init__, __str__...
                if name not in _CONTROL_KEYWORDS and name not in _CONSTRUCTOR_NAMES and not is_dunder:
                    found.append((groups[i] or "", name))
                break
    return found


_OPENERS = {"(": ")", "[": "]", "{": "}", "<": ">"}
_CLOSERS = {v: k for k, v in _OPENERS.items()}
# Entradas da lista de parâmetros que não são parâmetros de verdade
_NOT_PARAMS = frozenset({"self", "this", "&self", "&mut self", "mut self", "*", "/"})


def _count_params(code: str, open_paren: int) -> int:
    """Parâmetros da lista que abre em `open_paren`: vírgulas de nível 0 até o ")" correspondente."""
    depth = 0
    current: List[str] = []
    params: List[str] = []
    for ch in code[open_paren + 1:]:
        if ch in _OPENERS:
            depth += 1
        elif ch in _CLOSERS:
            if depth == 0:
                break
            if not (ch == ">" and current and current[-1] in "-="):  # "->" e "=>" não fecham genéricos
                depth -= 1
        if ch == "," and depth == 0:
            params.append("".join(current))
            current = []
        else:
            current.append(ch)
    params.append("".join(current))
    return sum(1 for p in params if p.strip() and p.strip() not in _NOT_PARAMS)


def _body_lines(spec: LanguageSpec, code: str, start: int, only_type: bool) -> Optional[int]:
    """Linhas do corpo do tipo declarado em `start` (None quando não dá para delimitar)."""
    lines = code[start:].split("\n")
    if spec.body == "indent":
        end = len(lines)
        for i, line in enumerate(lines[1:], start=1):
            if line.strip() and not line[:1].isspace() and not line.lstrip().startswith("#"):
                end = i
                break
        body = lines[:end]
    elif spec.body == "braces":
        brace = code.find("{", start)
        if brace == -1:
            return None
        depth = 0
        end_index = len(code)
        for i in range(brace, len(code)):
            if code[i] == "{":
                depth += 1
            elif code[i] == "}":
                depth -= 1
                if depth == 0:
                    end_index = i
                    break
        body = code[start:end_index + 1].split("\n")
    else:
        if not only_type:
            return None  # sem delimitador do bloco: só dá para medir quando o tipo é o único do arquivo
        body = lines
    while body and not body[-1].strip():
        body.pop()
    return len(body)


def _constructor_params(spec: LanguageSpec, code: str, name: str) -> int:
    best = 0
    for pattern in spec.constructors(name):
        for match in re.finditer(pattern, code, _M):
            best = max(best, _count_params(code, match.end() - 1))
    return best


def _unique(names: List[str]) -> List[str]:
    return list(dict.fromkeys(names))


def _fallback(code: str) -> str:
    lines = [l.strip() for l in code.split("\n") if l.strip() and not l.strip().startswith(("#", "//"))]
    return " ".join(lines[:5])


def extract_code_signals(code: str, filename: Optional[str] = None) -> str:
    """
    Resume o código numa consulta para a busca de regras: nomes de tipos e funções,
    e os sinais de god class e de alto acoplamento, com os mesmos limites das regras.
    Sem `filename`, assume Python. Extensões sem análise usam as primeiras linhas do arquivo.
    """
    suffix = Path(filename).suffix.lower() if filename else ".py"
    spec = LANGUAGE_BY_EXTENSION.get(suffix)
    if spec is None:
        return _fallback(code)

    signals: List[str] = []

    type_matches = list(spec.types.finditer(code))
    types = _unique([m.group(1) for m in type_matches])
    functions = _find_functions(spec, code)

    if types:
        signals.append(f"classes: {', '.join(types)}")

    if len(types) == 1:
        # Um só tipo no arquivo: as funções são (quase sempre) métodos dele
        methods = [(p, n) for p, n in functions if spec.is_method is None or spec.is_method(p)]
        public_methods = [n for p, n in methods if spec.is_public(p, n)]
        if len(public_methods) >= GOD_CLASS_MIN_PUBLIC_METHODS:
            signals.append(f"classe com {len(public_methods)} métodos públicos (possível god class)")

    # Tamanho de cada tipo e parâmetros do construtor: os outros dois sinais do god_class.md
    longest = 0
    for match in type_matches:
        size = _body_lines(spec, code, match.start(), only_type=len(types) == 1)
        longest = max(longest, size or 0)
    if longest >= GOD_CLASS_MIN_LINES:
        signals.append(f"classe com {longest} linhas (possível god class)")

    params = max((_constructor_params(spec, code, name.split(".")[-1].split("::")[-1]) for name in types), default=0)
    if params >= GOD_CLASS_MIN_CONSTRUCTOR_PARAMS:
        signals.append(f"construtor com {params} parâmetros (possível god class)")

    names = _unique([n for _, n in functions])
    if names:
        signals.append(f"funções: {', '.join(names[:MAX_LISTED_NAMES])}")

    imports = spec.count_imports(code)
    if imports >= HIGH_COUPLING_MIN_IMPORTS:
        signals.append(f"{imports} imports (alto acoplamento)")

    return " | ".join(signals) if signals else _fallback(code)
