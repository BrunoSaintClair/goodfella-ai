"""
Banco vetorial embutido: SQLite (biblioteca padrão do Python) + similaridade de cosseno com numpy.

Substitui o ChromaDB, que trazia ~380 MB de dependências de servidor (kubernetes, gRPC,
OpenTelemetry, uvicorn...) para um uso que se resume a guardar alguns milhares de trechos
e buscar os mais parecidos. A busca é exata (força bruta): ~7 ms para 50 mil trechos.

A interface imita o subconjunto do Chroma usado pelo projeto:
    store.get_or_create_collection / delete_collection
    collection.upsert / get / query / delete / count
incluindo os filtros `where` ($eq, $ne, $in, $nin, $gt, $gte, $lt, $lte, $and, $or).
"""

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np

from goodfella.rag.embeddings import get_default_embedding_function

DB_FILE_NAME = "vectors.sqlite3"

EmbeddingFunction = Callable[[Sequence[str]], Any]
Metadata = Dict[str, Union[str, int, float, bool]]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS collections (
    name TEXT PRIMARY KEY,
    dimension INTEGER,
    -- Token aleatório renovado a cada escrita: invalida o cache de vetores em memória,
    -- inclusive quando outro processo apaga e recria a coleção
    generation INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS items (
    collection TEXT NOT NULL,
    id TEXT NOT NULL,
    document TEXT NOT NULL,
    metadata TEXT NOT NULL,
    embedding BLOB NOT NULL,
    PRIMARY KEY (collection, id)
);
"""

# SQLite limita a quantidade de parâmetros por comando (999 em versões antigas)
_SQL_BATCH = 500

_MISSING = object()

# Cache dos vetores por (banco, coleção): evita reler todos os embeddings do disco a cada consulta.
# Chave -> (token de geração, ids, metadatas, matriz normalizada)
_index_cache: Dict[Tuple[str, str], Tuple[int, List[str], List[Metadata], np.ndarray]] = {}
_index_cache_lock = threading.Lock()


# ---------------------------------------------------------------- filtros where

def _equal(a: Any, b: Any) -> bool:
    # bool é subclasse de int em Python: True não pode casar com 1
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return a == b


def _compare(op: str, value: Any, expected: Any) -> bool:
    if op == "$eq":
        return value is not _MISSING and _equal(value, expected)
    if op == "$ne":
        return value is _MISSING or not _equal(value, expected)
    if op == "$in":
        return value is not _MISSING and any(_equal(value, e) for e in expected)
    if op == "$nin":
        return value is _MISSING or not any(_equal(value, e) for e in expected)
    if op in ("$gt", "$gte", "$lt", "$lte"):
        if value is _MISSING or isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        if op == "$gt":
            return value > expected
        if op == "$gte":
            return value >= expected
        if op == "$lt":
            return value < expected
        return value <= expected
    raise ValueError(f"Operador de filtro não suportado: {op}")


def _matches(metadata: Metadata, where: Optional[Dict[str, Any]]) -> bool:
    if not where:
        return True
    for key, condition in where.items():
        if key == "$and":
            if not all(_matches(metadata, c) for c in condition):
                return False
        elif key == "$or":
            if not any(_matches(metadata, c) for c in condition):
                return False
        elif isinstance(condition, dict):
            value = metadata.get(key, _MISSING)
            if not all(_compare(op, value, expected) for op, expected in condition.items()):
                return False
        elif not _compare("$eq", metadata.get(key, _MISSING), condition):
            return False
    return True


def _chunks(items: Sequence[Any], size: int = _SQL_BATCH):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def _as_matrix(vectors: Any) -> np.ndarray:
    matrix = np.asarray(vectors, dtype=np.float32)
    if matrix.ndim != 2:
        raise ValueError("A função de embedding deve retornar uma lista de vetores")
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1e-12
    return matrix / norms  # normalizado: produto escalar = similaridade de cosseno


# ---------------------------------------------------------------- coleção

class Collection:
    """Coleção de trechos (documento + metadados + vetor) dentro do banco."""

    def __init__(self, store: "VectorStore", name: str, embedding_function: Optional[EmbeddingFunction]):
        self._store = store
        self.name = name
        self._embedding_function = embedding_function

    # -- utilitários internos

    @property
    def _conn(self) -> sqlite3.Connection:
        return self._store._conn

    def _embed(self, texts: Sequence[str], is_query: bool = False) -> np.ndarray:
        """
        Modelos treinados com prefixos (ex: e5, "query: "/"passage: ") expõem embed_query e
        embed_documents; funções simples (um callable) servem para os dois usos.
        """
        function = self._embedding_function or get_default_embedding_function()
        method = getattr(function, "embed_query" if is_query else "embed_documents", None) or function
        return _as_matrix(method(list(texts)))

    def _generation(self) -> int:
        row = self._conn.execute("SELECT generation FROM collections WHERE name = ?", (self.name,)).fetchone()
        if row is None:
            raise ValueError(f"A coleção {self.name} não existe (foi apagada?)")
        return row[0]

    def _bump_generation(self) -> None:
        self._conn.execute("UPDATE collections SET generation = random() WHERE name = ?", (self.name,))

    def _load_index(self) -> Tuple[List[str], List[Metadata], np.ndarray]:
        key = (self._store.db_file, self.name)
        generation = self._generation()
        with _index_cache_lock:
            cached = _index_cache.get(key)
            if cached is not None and cached[0] == generation:
                return cached[1], cached[2], cached[3]

        ids: List[str] = []
        metadatas: List[Metadata] = []
        vectors: List[np.ndarray] = []
        for item_id, metadata, embedding in self._conn.execute(
            "SELECT id, metadata, embedding FROM items WHERE collection = ? ORDER BY rowid", (self.name,)
        ):
            ids.append(item_id)
            metadatas.append(json.loads(metadata))
            vectors.append(np.frombuffer(embedding, dtype=np.float32))
        matrix = np.vstack(vectors) if vectors else np.zeros((0, 0), dtype=np.float32)

        with _index_cache_lock:
            _index_cache[key] = (generation, ids, metadatas, matrix)
        return ids, metadatas, matrix

    # -- API pública (subconjunto compatível com o Chroma)

    def count(self) -> int:
        return self._conn.execute("SELECT COUNT(*) FROM items WHERE collection = ?", (self.name,)).fetchone()[0]

    def upsert(
        self,
        ids: Sequence[str],
        documents: Sequence[str],
        metadatas: Optional[Sequence[Optional[Metadata]]] = None,
        embeddings: Optional[Any] = None,
    ) -> None:
        ids = list(ids)
        documents = list(documents)
        metadatas = list(metadatas) if metadatas is not None else [None] * len(ids)
        if not (len(ids) == len(documents) == len(metadatas)):
            raise ValueError("ids, documents e metadatas devem ter o mesmo tamanho")
        if not ids:
            return

        vectors = _as_matrix(embeddings) if embeddings is not None else self._embed(documents)
        if vectors.shape[0] != len(ids):
            raise ValueError("A função de embedding retornou uma quantidade de vetores diferente da de documentos")
        dimension = int(vectors.shape[1])

        with self._conn:
            stored = self._conn.execute(
                "SELECT dimension FROM collections WHERE name = ?", (self.name,)
            ).fetchone()
            if stored is None:
                raise ValueError(f"A coleção {self.name} não existe (foi apagada?)")
            if stored[0] is None:
                self._conn.execute("UPDATE collections SET dimension = ? WHERE name = ?", (dimension, self.name))
            elif stored[0] != dimension:
                raise ValueError(
                    f"Dimensão do embedding ({dimension}) diferente da coleção ({stored[0]}). "
                    "Trocou o modelo de embeddings? Use /rebuild."
                )
            self._conn.executemany(
                "INSERT OR REPLACE INTO items (collection, id, document, metadata, embedding) VALUES (?, ?, ?, ?, ?)",
                [
                    (self.name, item_id, document, json.dumps(metadata or {}, ensure_ascii=False), vector.tobytes())
                    for item_id, document, metadata, vector in zip(ids, documents, metadatas, vectors)
                ],
            )
            self._bump_generation()

    def get(
        self,
        ids: Optional[Sequence[str]] = None,
        where: Optional[Dict[str, Any]] = None,
        include: Optional[Sequence[str]] = None,
        limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        rows: List[Tuple[str, str, str]] = []
        if ids is not None:
            for batch in _chunks(list(ids)):
                placeholders = ",".join("?" * len(batch))
                rows.extend(self._conn.execute(
                    f"SELECT id, document, metadata FROM items WHERE collection = ? AND id IN ({placeholders}) ORDER BY rowid",
                    (self.name, *batch),
                ))
        else:
            rows = self._conn.execute(
                "SELECT id, document, metadata FROM items WHERE collection = ? ORDER BY rowid", (self.name,)
            ).fetchall()

        result_ids: List[str] = []
        result_docs: List[str] = []
        result_metas: List[Metadata] = []
        for item_id, document, metadata_json in rows:
            metadata = json.loads(metadata_json)
            if not _matches(metadata, where):
                continue
            result_ids.append(item_id)
            result_docs.append(document)
            result_metas.append(metadata)
            if limit is not None and len(result_ids) >= limit:
                break
        return {"ids": result_ids, "documents": result_docs, "metadatas": result_metas}

    def delete(self, ids: Optional[Sequence[str]] = None, where: Optional[Dict[str, Any]] = None) -> None:
        if ids is None and where is None:
            raise ValueError("Informe ids ou where para apagar")
        if where is not None:
            ids = self.get(ids=ids, where=where)["ids"]
        ids = list(ids or [])
        if not ids:
            return
        with self._conn:
            for batch in _chunks(ids):
                placeholders = ",".join("?" * len(batch))
                self._conn.execute(
                    f"DELETE FROM items WHERE collection = ? AND id IN ({placeholders})", (self.name, *batch)
                )
            self._bump_generation()

    def query(
        self,
        query_texts: Optional[Sequence[str]] = None,
        n_results: int = 10,
        where: Optional[Dict[str, Any]] = None,
        include: Optional[Sequence[str]] = None,
        query_embeddings: Optional[Any] = None,
    ) -> Dict[str, List[List[Any]]]:
        """Retorna os n_results trechos mais próximos de cada consulta (distância = 1 - cosseno)."""
        if query_embeddings is None:
            if not query_texts:
                raise ValueError("Informe query_texts ou query_embeddings")
        ids, metadatas, matrix = self._load_index()

        candidates = [i for i, metadata in enumerate(metadatas) if _matches(metadata, where)]
        n_queries = len(query_texts) if query_embeddings is None else len(query_embeddings)
        if not candidates or n_results <= 0:
            empty: List[List[Any]] = [[] for _ in range(n_queries)]
            return {"ids": empty, "documents": [[] for _ in range(n_queries)],
                    "metadatas": [[] for _ in range(n_queries)], "distances": [[] for _ in range(n_queries)]}

        queries = _as_matrix(query_embeddings) if query_embeddings is not None else self._embed(query_texts, is_query=True)
        if queries.shape[1] != matrix.shape[1]:
            raise ValueError(
                f"Dimensão da consulta ({queries.shape[1]}) diferente da coleção ({matrix.shape[1]}). "
                "Trocou o modelo de embeddings? Use /rebuild."
            )

        candidate_index = np.asarray(candidates)
        similarities = matrix[candidate_index] @ queries.T  # (candidatos, consultas)
        k = min(n_results, len(candidates))

        result_positions: List[List[int]] = []
        result_distances: List[List[float]] = []
        for q in range(queries.shape[0]):
            scores = similarities[:, q]
            top = np.argpartition(-scores, k - 1)[:k] if k < len(scores) else np.arange(len(scores))
            top = top[np.argsort(-scores[top], kind="stable")]
            result_positions.append([int(candidate_index[t]) for t in top])
            result_distances.append([float(1.0 - scores[t]) for t in top])

        wanted_ids = sorted({ids[p] for positions in result_positions for p in positions})
        documents: Dict[str, str] = {}
        for batch in _chunks(wanted_ids):
            placeholders = ",".join("?" * len(batch))
            documents.update(self._conn.execute(
                f"SELECT id, document FROM items WHERE collection = ? AND id IN ({placeholders})",
                (self.name, *batch),
            ))

        return {
            "ids": [[ids[p] for p in positions] for positions in result_positions],
            "documents": [[documents.get(ids[p], "") for p in positions] for positions in result_positions],
            "metadatas": [[metadatas[p] for p in positions] for positions in result_positions],
            "distances": result_distances,
        }


# ---------------------------------------------------------------- banco

class VectorStore:
    """Banco vetorial persistente em um diretório (um arquivo SQLite)."""

    def __init__(self, path: Union[Path, str]):
        directory = Path(path)
        directory.mkdir(parents=True, exist_ok=True)
        self.db_file = str((directory / DB_FILE_NAME).absolute())
        # timeout: espera em vez de falhar se outro processo do Goodfella estiver escrevendo
        self._conn = sqlite3.connect(self.db_file, timeout=30, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def get_or_create_collection(
        self,
        name: str,
        metadata: Optional[Dict[str, Any]] = None,  # aceito por compatibilidade; a distância é sempre cosseno
        embedding_function: Optional[EmbeddingFunction] = None,
    ) -> Collection:
        if not name:
            raise ValueError("O nome da coleção não pode ser vazio")
        with self._conn:
            self._conn.execute("INSERT OR IGNORE INTO collections (name, generation) VALUES (?, random())", (name,))
        return Collection(self, name, embedding_function)

    def list_collections(self) -> List[str]:
        return [row[0] for row in self._conn.execute("SELECT name FROM collections ORDER BY name")]

    def delete_collection(self, name: str) -> None:
        with self._conn:
            deleted = self._conn.execute("DELETE FROM collections WHERE name = ?", (name,)).rowcount
            self._conn.execute("DELETE FROM items WHERE collection = ?", (name,))
        with _index_cache_lock:
            _index_cache.pop((self.db_file, name), None)
        if not deleted:
            raise ValueError(f"A coleção {name} não existe")

    def vacuum(self) -> None:
        """Devolve ao disco o espaço de coleções apagadas (o SQLite só o reaproveita, sem encolher)."""
        self._conn.execute("VACUUM")

    def close(self) -> None:
        self._conn.close()
