"""
Fixtures globais da suíte.

1. Isolamento do ambiente: nenhum teste lê ou grava o ~/.goodfella_config, o
   ~/.goodfella_history ou as regras globais reais da máquina, nem herda API keys
   das variáveis de ambiente. Sem isso, o resultado dependia de quem rodava a suíte
   (ex: um config apontando para Gemini mudava as mensagens de erro do REPL).

2. Embeddings leves: o modelo ONNX padrão do Chroma domina o tempo da suíte. Por
   padrão os testes usam uma embedding lexical determinística (bag-of-words com
   hashing), suficiente para recuperar documentos que compartilham termos com a
   consulta. Testes que dependem de semântica real usam @pytest.mark.real_embeddings.
"""

import hashlib
import math
import re
from pathlib import Path
from typing import Any, Dict, List

import pytest
from chromadb.api.types import Documents, EmbeddingFunction, Embeddings

# Importa o módulo do ONNX antes de qualquer patch de Path.home(): o cache do modelo
# (~/.cache/chroma) é resolvido na importação e deve continuar apontando para o HOME real,
# senão cada teste com embeddings reais baixaria o modelo (~80 MB) de novo.
import chromadb.utils.embedding_functions.onnx_mini_lm_l6_v2  # noqa: F401

from goodfella.core.config import API_KEY_ENV_VARS
import goodfella.rag.db as rag_db

_DIMENSIONS = 512
_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _tokens(text: str) -> List[str]:
    """Quebra em palavras, separando snake_case e camelCase (calculate_total -> calculate, total)."""
    return [t.lower() for word in _TOKEN_RE.findall(text) for t in _CAMEL_RE.split(word) if t]


class LexicalTestEmbeddingFunction(EmbeddingFunction[Documents]):
    """Embedding determinística por hashing de termos, só para testes."""

    def __init__(self) -> None:
        pass

    def __call__(self, input: Documents) -> Embeddings:
        vectors = []
        for text in input:
            vector = [0.0] * _DIMENSIONS
            for token in _tokens(text):
                bucket = int(hashlib.md5(token.encode("utf-8")).hexdigest(), 16) % _DIMENSIONS
                vector[bucket] += 1.0
            norm = math.sqrt(sum(v * v for v in vector))
            if norm == 0.0:
                # Texto sem termos: vetor constante evita norma zero na similaridade de cosseno
                vector = [1.0] * _DIMENSIONS
                norm = math.sqrt(_DIMENSIONS)
            vectors.append([v / norm for v in vector])
        return vectors

    @staticmethod
    def name() -> str:
        return "goodfella-lexical-test"

    def get_config(self) -> Dict[str, Any]:
        return {}

    @staticmethod
    def build_from_config(config: Dict[str, Any]) -> "LexicalTestEmbeddingFunction":
        return LexicalTestEmbeddingFunction()


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "real_embeddings: usa o modelo de embeddings real do Chroma (ONNX) em vez do lexical de teste"
    )


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """HOME temporário e sem API keys herdadas. Testes podem sobrescrever Path.home() depois."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    for env_vars in API_KEY_ENV_VARS.values():
        for var in env_vars:
            monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.delenv("EDITOR", raising=False)
    return home


@pytest.fixture(autouse=True)
def lexical_embeddings(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Troca o embedding padrão (ONNX) pelo lexical, exceto em testes marcados com real_embeddings."""
    if request.node.get_closest_marker("real_embeddings"):
        return
    original = rag_db.get_embedding_function

    def get_embedding_function():
        embedding_function = original()
        # Só substitui o padrão do Chroma (None); a configuração "ollama" continua testável
        return LexicalTestEmbeddingFunction() if embedding_function is None else embedding_function

    monkeypatch.setattr(rag_db, "get_embedding_function", get_embedding_function)
