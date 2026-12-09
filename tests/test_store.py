"""
Banco vetorial embutido (rag/store.py), embeddings (rag/embeddings.py) e provedores opcionais.

O banco substitui o ChromaDB: estes testes travam o comportamento do subconjunto da API
do Chroma de que o projeto depende, a migração do índice antigo e a equivalência dos embeddings.
"""


import numpy as np
import pytest

from goodfella.core.config import DEFAULT_CONFIG, save_config
from goodfella.core.env import GOODFELLA_DIR
from goodfella.rag.db import get_client, get_collection, get_db_path
from goodfella.rag.embeddings import get_default_embedding_function
from goodfella.rag.store import VectorStore


def _fixed_embeddings(texts):
    """Vetores previsíveis: cada texto 'vN' aponta para o eixo N."""
    vectors = np.zeros((len(texts), 4), dtype=np.float32)
    for row, text in enumerate(texts):
        vectors[row, int(text.split()[0][1:])] = 1.0
    return vectors


@pytest.fixture
def collection(tmp_path):
    store = VectorStore(tmp_path / "db")
    col = store.get_or_create_collection("c", embedding_function=_fixed_embeddings)
    col.upsert(
        ids=["a", "b", "c"],
        documents=["v0 alfa", "v1 beta", "v2 gama"],
        metadatas=[
            {"file_path": "/x/a.py", "chunk_index": 0},
            {"file_path": "/x/b.md", "is_rule": True, "chunk_index": 1},
            {"file_path": "/x/c.py", "chunk_index": 2},
        ],
    )
    return col


class TestCollectionApi:
    def test_query_returns_nearest_first_with_cosine_distance(self, collection):
        res = collection.query(query_texts=["v1 consulta"], n_results=2)
        assert res["ids"][0][0] == "b"
        assert res["documents"][0][0] == "v1 beta"
        assert res["metadatas"][0][0]["is_rule"] is True
        assert res["distances"][0][0] == pytest.approx(0.0, abs=1e-6)
        assert len(res["ids"][0]) == 2

    def test_query_with_where_filters_candidates(self, collection):
        res = collection.query(query_texts=["v0 consulta"], n_results=5, where={"is_rule": True})
        assert res["ids"] == [["b"]]

    def test_query_with_several_texts_returns_one_list_per_query(self, collection):
        res = collection.query(query_texts=["v0 q", "v2 q"], n_results=1)
        assert res["ids"] == [["a"], ["c"]]

    def test_query_without_matches_returns_empty_lists(self, collection):
        res = collection.query(query_texts=["v0 q"], n_results=3, where={"file_path": "/nada"})
        assert res["ids"] == [[]] and res["documents"] == [[]]

    @pytest.mark.parametrize("where, expected", [
        ({"file_path": "/x/a.py"}, ["a"]),
        ({"file_path": {"$in": ["/x/a.py", "/x/c.py"]}}, ["a", "c"]),
        ({"file_path": {"$nin": ["/x/a.py"]}}, ["b", "c"]),
        ({"is_rule": {"$ne": True}}, ["a", "c"]),  # chave ausente conta como diferente
        ({"chunk_index": {"$gte": 1}}, ["b", "c"]),
        ({"chunk_index": {"$lt": 1}}, ["a"]),
        ({"$and": [{"file_path": "/x/b.md"}, {"is_rule": True}]}, ["b"]),
        ({"$or": [{"file_path": "/x/a.py"}, {"is_rule": True}]}, ["a", "b"]),
        ({"chunk_index": True}, []),  # True não pode casar com 1
    ])
    def test_get_where_operators(self, collection, where, expected):
        assert collection.get(where=where)["ids"] == expected

    def test_unknown_operator_is_rejected(self, collection):
        with pytest.raises(ValueError):
            collection.get(where={"chunk_index": {"$regex": "x"}})

    def test_upsert_replaces_existing_ids(self, collection):
        collection.upsert(ids=["a"], documents=["v3 novo"], metadatas=[{"file_path": "/x/a.py"}])
        assert collection.count() == 3
        assert collection.get(ids=["a"])["documents"] == ["v3 novo"]
        assert collection.query(query_texts=["v3 q"], n_results=1)["ids"] == [["a"]]

    def test_delete_by_ids_and_where(self, collection):
        collection.delete(ids=["a"])
        collection.delete(where={"is_rule": True})
        assert collection.get()["ids"] == ["c"]
        assert collection.query(query_texts=["v0 q"], n_results=5)["ids"] == [["c"]]

    def test_dimension_mismatch_is_reported(self, collection):
        with pytest.raises(ValueError, match="Dimensão"):
            collection.upsert(ids=["z"], documents=["x"], embeddings=[[1.0, 0.0]])

    def test_data_persists_across_connections(self, collection, tmp_path):
        reopened = VectorStore(tmp_path / "db").get_or_create_collection("c", embedding_function=_fixed_embeddings)
        assert reopened.count() == 3
        assert reopened.query(query_texts=["v2 q"], n_results=1)["ids"] == [["c"]]

    def test_writes_from_another_connection_invalidate_query_cache(self, collection, tmp_path):
        collection.query(query_texts=["v0 q"], n_results=1)  # popula o cache
        other = VectorStore(tmp_path / "db").get_or_create_collection("c", embedding_function=_fixed_embeddings)
        other.upsert(ids=["d"], documents=["v3 delta"], metadatas=[{}])
        assert collection.query(query_texts=["v3 q"], n_results=1)["ids"] == [["d"]]

    def test_delete_collection(self, tmp_path, collection):
        store = VectorStore(tmp_path / "db")
        store.delete_collection("c")
        assert store.list_collections() == []
        with pytest.raises(ValueError):
            store.delete_collection("c")
        recreated = store.get_or_create_collection("c", embedding_function=_fixed_embeddings)
        assert recreated.count() == 0
        assert recreated.query(query_texts=["v0 q"], n_results=1)["ids"] == [[]]


class TestLegacyChromaMigration:
    def test_old_chroma_index_is_removed_and_project_reindexed(self, tmp_path, monkeypatch):
        from goodfella.rag.chunker import run_indexing_pipeline

        monkeypatch.chdir(tmp_path)
        legacy = tmp_path / GOODFELLA_DIR / "chroma_db"
        legacy.mkdir(parents=True)
        (legacy / "chroma.sqlite3").write_bytes(b"formato antigo")
        (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")

        assert run_indexing_pipeline(tmp_path) == 1
        assert not legacy.exists()
        assert get_db_path(tmp_path).is_dir()
        assert get_collection(get_client(tmp_path)).count() == 1


class TestDefaultEmbeddings:
    @pytest.mark.real_embeddings
    def test_vectors_match_the_previous_chromadb_model(self):
        """Valores gerados pelo ONNXMiniLM_L6_V2 do ChromaDB 1.5: a troca não pode mudar a busca."""
        vectors = get_default_embedding_function()([
            "def calculate_total(price, tax): return price * (1 + tax)",
            "God Class concentra responsabilidades demais",
        ])
        assert vectors.shape == (2, 384)
        np.testing.assert_allclose(
            vectors[0][:6], [0.005772, 0.044512, -0.017624, -0.006403, -0.054201, -0.078509], atol=1e-5
        )
        np.testing.assert_allclose(
            vectors[1][:6], [0.018511, 0.108952, -0.038797, -0.041834, -0.011178, 0.076279], atol=1e-5
        )
        assert float(vectors[0] @ vectors[1]) == pytest.approx(0.08068, abs=1e-5)
        np.testing.assert_allclose(np.linalg.norm(vectors, axis=1), 1.0, atol=1e-5)


class TestOptionalProviders:
    @pytest.mark.parametrize("provider", ["openai", "deepseek", "gemini", "anthropic"])
    def test_missing_provider_package_gives_install_instructions(self, provider, monkeypatch):
        import importlib

        from goodfella.llm import factory

        module_name = factory.OPTIONAL_PROVIDERS[provider][0]
        real_import = importlib.import_module

        def fake_import(name, *args, **kwargs):
            if name == module_name:
                raise ModuleNotFoundError(f"No module named '{name}'", name=name)
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(factory.importlib, "import_module", fake_import)
        config = {**DEFAULT_CONFIG, "provider": provider, "api_keys": {provider: "sk-test"}}
        save_config(config)

        with pytest.raises(factory.ProviderNotInstalledError) as exc:
            factory.get_llm()
        assert isinstance(exc.value, ValueError)  # o REPL já trata ValueError sem cair
        assert f"goodfella[{provider}]" in str(exc.value)

    def test_ollama_needs_no_extra(self):
        from goodfella.llm.factory import is_provider_installed, provider_install_hint

        assert is_provider_installed("ollama")
        assert provider_install_hint("ollama") is None

    def test_installed_extras_are_detected(self):
        from goodfella.llm.factory import is_provider_installed

        # O ambiente de desenvolvimento instala todos os extras (uv sync --all-extras)
        assert all(is_provider_installed(p) for p in ["openai", "deepseek", "gemini", "anthropic"])
