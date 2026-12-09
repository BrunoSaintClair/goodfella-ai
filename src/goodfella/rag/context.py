"""
Contexto do projeto para o chat livre: os trechos mais próximos da pergunta, cada um marcado com
a origem (arquivo e linhas, ou nome da regra) para que o modelo saiba de onde vem e possa citar.
"""

from pathlib import Path
from typing import Any, Dict, List, Tuple

CODE_RESULTS = 3
RULE_RESULTS = 1
# Uma só busca, mais larga, separada depois em código e regras: a regra só entra se estiver
# entre os trechos mais próximos da pergunta (senão seria ruído em toda resposta)
SEARCH_WIDTH = 12


def _rule_label(file_path: str) -> str:
    return Path(file_path).stem.replace("_", " ").upper()  # solid.md -> SOLID, god_class.md -> GOD CLASS


def _escape_attr(value: str) -> str:
    return value.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")


def format_fragment(document: str, metadata: Dict[str, Any]) -> str:
    if metadata.get("is_rule"):
        name = _rule_label(str(metadata.get("file_path", "")))
        return f'<regra nome="{_escape_attr(name)}">\n{document}\n</regra>'
    attrs = ""
    path = metadata.get("relative_path") or metadata.get("file_path")
    if path:
        attrs += f' arquivo="{_escape_attr(str(path))}"'
    if metadata.get("start_line") and metadata.get("end_line"):
        attrs += f' linhas="{metadata["start_line"]}-{metadata["end_line"]}"'
    return f"<trecho{attrs}>\n{document}\n</trecho>"


def select_fragments(results: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
    """Dos resultados de uma busca, os CODE_RESULTS melhores trechos de código e as RULE_RESULTS melhores regras."""
    documents = (results.get("documents") or [[]])[0] or []
    metadatas = (results.get("metadatas") or [[]])[0] or []
    code: List[Tuple[str, Dict[str, Any]]] = []
    rules: List[Tuple[str, Dict[str, Any]]] = []
    for i, document in enumerate(documents):
        metadata = metadatas[i] if i < len(metadatas) and isinstance(metadatas[i], dict) else {}
        target, limit = (rules, RULE_RESULTS) if metadata.get("is_rule") else (code, CODE_RESULTS)
        if document and len(target) < limit:
            target.append((document, metadata))
    return code + rules


def retrieve_chat_context(collection, question: str) -> str:
    """Busca os trechos relevantes para a pergunta e os formata com a origem de cada um."""
    results = collection.query(query_texts=[question], n_results=SEARCH_WIDTH)
    return "\n\n".join(format_fragment(doc, meta) for doc, meta in select_fragments(results))
