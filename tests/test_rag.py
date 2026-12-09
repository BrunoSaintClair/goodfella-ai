"""Testes do motor RAG, scanner e sincronização."""

import os
import time
from pathlib import Path

import pytest

from goodfella.rag.scanner import scan_workspace
from goodfella.rag.chunker import (
    get_splitter_for_file,
    run_indexing_pipeline,
    EXTENSION_TO_LANGUAGE,
)
from goodfella.rag.db import get_client, get_collection
from goodfella.core.env import init_environment


class TestScanner:
    """Validação de escaneamento de arquivos e respeito a ignore rules (Teste 3.1)."""

    def test_gitignore_and_ignored_dirs(self, tmp_path: Path):
        (tmp_path / "src").mkdir()
        (tmp_path / "node_modules").mkdir()
        (tmp_path / ".venv").mkdir()
        (tmp_path / "ignore_me").mkdir()

        (tmp_path / "src" / "app.py").write_text("def hello(): return 'world'")
        (tmp_path / "node_modules" / "lib.js").write_text("console.log('node');")
        (tmp_path / ".venv" / "bin.py").write_text("print('venv')")
        (tmp_path / "ignore_me" / "secret.py").write_text("SECRET = '123'")

        (tmp_path / ".gitignore").write_text("ignore_me/\n")

        scanned = scan_workspace(tmp_path)
        scanned_rel = [str(p.relative_to(tmp_path)) for p in scanned]

        assert "src/app.py" in scanned_rel
        assert not any("node_modules" in s for s in scanned_rel)
        assert not any(".venv" in s for s in scanned_rel)
        assert not any("ignore_me" in s for s in scanned_rel)
        assert len(scanned_rel) == 1

    def test_gitignore_does_not_match_substrings(self, tmp_path: Path):
        """Regressão: 'build' no .gitignore não pode ignorar src/rebuild.py."""
        (tmp_path / "src").mkdir()
        (tmp_path / "build").mkdir()
        (tmp_path / "src" / "rebuild.py").write_text("x = 1")
        (tmp_path / "src" / "config.environment.ts").write_text("export const a = 1;")
        (tmp_path / "other").mkdir()
        (tmp_path / "other" / "build.py").write_text("x = 2")
        (tmp_path / ".gitignore").write_text(".env\n/secrets\nbuild/\n")

        scanned = {str(p.relative_to(tmp_path)) for p in scan_workspace(tmp_path)}

        assert "src/rebuild.py" in scanned
        assert "src/config.environment.ts" in scanned
        assert "other/build.py" in scanned

    def test_gitignore_negation_and_anchors(self, tmp_path: Path):
        (tmp_path / "logs").mkdir()
        (tmp_path / "sub" / "logs").mkdir(parents=True)
        (tmp_path / "gen.py").write_text("a = 1")
        (tmp_path / "keep.py").write_text("a = 1")
        (tmp_path / "sub" / "gen.py").write_text("a = 1")
        (tmp_path / ".gitignore").write_text("/gen*.py\n*.py\n!keep.py\n")

        scanned = {str(p.relative_to(tmp_path)) for p in scan_workspace(tmp_path)}

        assert scanned == {"keep.py"}

    def test_unsupported_extensions_ignored(self, tmp_path: Path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (tmp_path / "src" / "data.csv").write_text("a,b,c\n1,2,3\n")
        (tmp_path / "src" / "app.py").write_text("print('ok')")

        scanned = scan_workspace(tmp_path)
        scanned_rel = [str(p.relative_to(tmp_path)) for p in scanned]

        assert "src/app.py" in scanned_rel
        assert "src/image.png" not in scanned_rel
        assert "src/data.csv" not in scanned_rel


class TestChunkerAndSplitters:
    """Validação de splitters e chunking inteligente para múltiplas linguagens (Teste 3.2)."""

    def test_splitters_for_supported_languages(self):
        languages = [
            ("main.py", ".py"),
            ("service.ts", ".ts"),
            ("handler.go", ".go"),
            ("lib.rs", ".rs"),
            ("doc.md", ".md"),
            ("script.js", ".js"),
        ]
        for filename, ext in languages:
            splitter = get_splitter_for_file(Path(filename))
            assert splitter is not None
            assert ext in EXTENSION_TO_LANGUAGE

    def test_multi_language_indexing_and_retrieval(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        init_environment()

        (tmp_path / "calc.py").write_text(
            "def calculate_total(price, tax):\n    return price * (1 + tax)\n"
        )
        (tmp_path / "auth.ts").write_text(
            "export function authenticate(token: string): boolean {\n  return token === 'secret';\n}\n"
        )

        indexed_count = run_indexing_pipeline(tmp_path)
        assert indexed_count == 2

        client = get_client()
        col = get_collection(client)
        assert col.count() >= 2

        res_py = col.query(query_texts=["calculate price tax"], n_results=1)
        assert "calculate_total" in res_py["documents"][0][0]

        res_ts = col.query(query_texts=["authenticate token"], n_results=1)
        assert "authenticate" in res_ts["documents"][0][0]


class TestSyncAndJIT:
    """Validação de sincronização incremental JIT (Testes 3.3, 3.4, 3.5, 3.6)."""

    def test_jit_new_file(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        init_environment()

        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "app.py").write_text("def main(): pass")

        run_indexing_pipeline(tmp_path)
        client = get_client()
        col = get_collection(client)
        count_init = col.count()

        time.sleep(0.1)
        (tmp_path / "src" / "tax.py").write_text("def calculate_taxes(amount): return amount * 0.15")

        indexed = run_indexing_pipeline(tmp_path)
        assert indexed == 1
        assert col.count() > count_init

    def test_jit_modified_file(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        init_environment()

        (tmp_path / "src").mkdir()
        tax_file = tmp_path / "src" / "tax.py"
        tax_file.write_text("def calculate_taxes(amount): return amount * 0.15")

        run_indexing_pipeline(tmp_path)
        client = get_client()
        col = get_collection(client)
        count_before = col.count()

        time.sleep(0.1)
        tax_file.write_text("def calculate_taxes(amount): return amount * 0.25 # UPDATED")

        indexed = run_indexing_pipeline(tmp_path)
        assert indexed == 1
        assert col.count() == count_before

        res = col.query(query_texts=["calculate taxes"], n_results=1)
        assert "0.25 # UPDATED" in res["documents"][0][0]

    def test_jit_deleted_file_cleanup(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        init_environment()

        (tmp_path / "src").mkdir()
        tax_file = tmp_path / "src" / "tax.py"
        app_file = tmp_path / "src" / "app.py"
        tax_file.write_text("def calculate_taxes(amount): return amount * 0.15")
        app_file.write_text("def run_app(): pass")

        run_indexing_pipeline(tmp_path)
        client = get_client()
        col = get_collection(client)
        count_before = col.count()

        tax_file.unlink()
        run_indexing_pipeline(tmp_path)

        assert col.count() < count_before
        res = col.query(query_texts=["calculate taxes"], n_results=2)
        if res["documents"] and res["documents"][0]:
            for doc in res["documents"][0]:
                assert "calculate_taxes" not in doc


class TestWorkspaceSafety:
    """Proteção contra indexar a máquina inteira."""

    def test_home_and_root_are_unsafe(self, tmp_path, monkeypatch):
        from goodfella.core.env import unsafe_workspace_reason
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        assert unsafe_workspace_reason(tmp_path) is not None
        assert unsafe_workspace_reason(Path("/")) is not None
        project = tmp_path / "proj"
        project.mkdir()
        assert unsafe_workspace_reason(project) is None

    def test_sync_aborts_when_too_many_files(self, tmp_path, monkeypatch):
        import pytest
        from goodfella.core.config import save_config, DEFAULT_CONFIG
        from goodfella.rag.sync import sync_workspace, WorkspaceTooLargeError
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")
        (tmp_path / "home").mkdir()
        save_config({**DEFAULT_CONFIG, "max_index_files": 3})
        proj = tmp_path / "proj"
        proj.mkdir()
        for i in range(4):
            (proj / f"f{i}.py").write_text("x = 1")
        monkeypatch.chdir(proj)
        with pytest.raises(WorkspaceTooLargeError):
            sync_workspace(proj)


class TestEmbeddingConfig:
    def _cfg(self, tmp_path, monkeypatch, embedding):
        from goodfella.core.config import save_config, DEFAULT_CONFIG
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        save_config({**DEFAULT_CONFIG, "embedding": embedding})

    @pytest.mark.real_embeddings  # verifica o padrão de produção (None = ONNX embutido)
    def test_default_uses_its_own_collection(self, tmp_path, monkeypatch):
        from goodfella.rag.db import get_collection_name, get_embedding_function
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        assert get_collection_name() == "goodfella_codebase__multilingual-e5-small"
        assert get_embedding_function() is None

    def test_ollama_embedding_uses_separate_collection(self, tmp_path, monkeypatch):
        from goodfella.rag.db import get_collection_name, get_embedding_function
        self._cfg(tmp_path, monkeypatch, {"provider": "ollama", "model": "nomic-embed-text:latest"})
        name = get_collection_name()
        assert name != "goodfella_codebase"
        assert ":" not in name and 3 <= len(name) <= 63
        ef = get_embedding_function()
        assert ef is not None
        assert ef.name() == "ollama"

    def test_partial_embedding_config_is_merged_with_defaults(self, tmp_path, monkeypatch):
        from goodfella.rag.db import get_embedding_settings
        self._cfg(tmp_path, monkeypatch, {"provider": "ollama"})
        s = get_embedding_settings()
        assert s["model"] == "nomic-embed-text" and s["url"].startswith("http")


class TestChunkSize:
    """
    Trechos maiores do que o modelo de embeddings lê perdem o final. O formato dos trechos
    (tamanho e metadados) fica gravado em cada um, e mudá-lo reindexa o projeto sem /rebuild.
    """

    def test_chunks_fit_the_default_embedding_model(self):
        from goodfella.rag.db import get_chunk_settings
        size, overlap = get_chunk_settings()
        assert size <= 1000 and 0 < overlap < size  # 1000 caracteres de código: até ~510 tokens (o e5 lê 512)

    def test_indexed_chunks_respect_size_and_record_it(self, tmp_path: Path, monkeypatch):
        from goodfella.rag.db import get_chunk_settings, get_index_format
        monkeypatch.chdir(tmp_path)
        init_environment()
        body = "\n\n".join(f"def func_{i}(value):\n    return value * {i} + {i}" for i in range(80))
        (tmp_path / "big.py").write_text(body)

        run_indexing_pipeline(tmp_path)

        size, _ = get_chunk_settings()
        data = get_collection(get_client()).get(where={"relative_path": "big.py"})
        assert len(data["ids"]) > 1
        assert all(len(doc) <= size for doc in data["documents"])
        assert all(meta["index_format"] == get_index_format() for meta in data["metadatas"])

    def test_changing_chunk_size_reindexes_unchanged_files_once(self, tmp_path: Path, monkeypatch):
        """Bases criadas com o tamanho antigo (ou sem o campo) são refeitas sem precisar de /rebuild."""
        import goodfella.rag.db as rag_db
        monkeypatch.chdir(tmp_path)
        init_environment()
        body = "\n\n".join(f"def func_{i}(value):\n    return value * {i} + {i}" for i in range(80))
        (tmp_path / "big.py").write_text(body)
        (tmp_path / "small.py").write_text("x = 1\n")

        monkeypatch.setattr(rag_db, "DEFAULT_CHUNK_SIZE", 1000)
        assert run_indexing_pipeline(tmp_path) == 2
        col = get_collection(get_client())
        old_ids = set(col.get(where={"relative_path": "big.py"})["ids"])

        monkeypatch.setattr(rag_db, "DEFAULT_CHUNK_SIZE", 400)
        monkeypatch.setattr(rag_db, "DEFAULT_CHUNK_OVERLAP", 60)
        assert run_indexing_pipeline(tmp_path) == 2  # mesmo mtime, tamanho diferente
        data = col.get(where={"relative_path": "big.py"})
        assert len(data["ids"]) > len(old_ids)
        assert all(len(doc) <= 400 for doc in data["documents"])
        assert all(meta["index_format"].endswith(":400:60") for meta in data["metadatas"])

        assert run_indexing_pipeline(tmp_path) == 0  # e só uma vez

    def test_chunks_without_recorded_format_are_reindexed(self, tmp_path: Path, monkeypatch):
        """Índices de versões anteriores não têm o formato (nem as linhas) nos metadados."""
        monkeypatch.chdir(tmp_path)
        init_environment()
        (tmp_path / "app.py").write_text("def main():\n    return 1\n")
        run_indexing_pipeline(tmp_path)

        col = get_collection(get_client())
        data = col.get()
        legacy = [{k: v for k, v in m.items() if k not in ("index_format", "start_line", "end_line")}
                  for m in data["metadatas"]]
        col.upsert(ids=data["ids"], documents=data["documents"], metadatas=legacy)

        assert run_indexing_pipeline(tmp_path) == 1
        assert run_indexing_pipeline(tmp_path) == 0

    def test_rule_chunks_respect_size(self, tmp_path: Path, monkeypatch):
        from goodfella.knowledge.rules import sync_rules
        from goodfella.rag.db import get_chunk_settings
        monkeypatch.chdir(tmp_path)
        init_environment()

        sync_rules(tmp_path)

        size, _ = get_chunk_settings()
        rules = get_collection(get_client()).get(where={"is_rule": True})
        assert rules["documents"]
        assert all(len(doc) <= size for doc in rules["documents"])
