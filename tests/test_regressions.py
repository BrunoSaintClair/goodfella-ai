"""
Testes de regressão da análise completa de bugs (v0.2.2) e do escape de markup (v0.2.3).

Complementa o test_bugfixes.py: cobre as correções de RAG, scanner, config, histórico,
comandos e saída do terminal que não tinham teste.
"""

import json
import os
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from rich.console import Console

from goodfella.cli import app, commands
from goodfella.core.config import DEFAULT_CONFIG, load_config, save_config
from goodfella.core.env import GOODFELLA_DIR, init_environment
from goodfella.knowledge import rules as rules_module
from goodfella.knowledge.rules import sync_rules
from goodfella.llm.memory import MAX_STORED_HISTORY_MESSAGES, get_history_path, load_history, save_message
from goodfella.rag.chunker import run_indexing_pipeline
from goodfella.rag.db import get_client, get_collection, get_collection_name
from goodfella.rag.scanner import scan_workspace
from goodfella.rag.sync import get_skipped_files_path, load_skipped_files


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch) -> Path:
    """Projeto temporário inicializado, rodando a partir dele."""
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    init_environment()
    return project


@pytest.fixture
def recorded_console(monkeypatch) -> Console:
    """Console que grava a saída já renderizada (como o usuário veria no terminal)."""
    console = Console(record=True, width=300, color_system=None)
    monkeypatch.setattr(commands, "console", console)
    monkeypatch.setattr(app, "console", console)
    return console


def _code_collection(workspace: Path):
    return get_collection(get_client(workspace))


# ---------------------------------------------------------------- RAG: sincronização

class TestMtimeSync:
    def test_unchanged_files_are_not_reindexed_despite_float_rounding(self, workspace):
        """O Chroma arredonda o mtime (~1e-7 s): sem tolerância, ~16% dos arquivos voltavam à fila a cada sync."""
        for i in range(200):
            (workspace / f"m{i}.py").write_text(f"value_{i} = {i}\n", encoding="utf-8")
        assert run_indexing_pipeline(workspace) == 200
        assert run_indexing_pipeline(workspace) == 0

    def test_content_change_with_older_mtime_is_reindexed(self, workspace):
        """Restaurar backup / `cp -p` muda o conteúdo com mtime mais antigo."""
        source = workspace / "a.py"
        source.write_text("antigo = 1\n", encoding="utf-8")
        run_indexing_pipeline(workspace)

        source.write_text("restaurado_do_backup = 2\n", encoding="utf-8")
        os.utime(source, (1_000_000_000, 1_000_000_000))

        assert run_indexing_pipeline(workspace) == 1
        documents = _code_collection(workspace).get(where={"file_path": str(source)})["documents"]
        assert [doc.strip() for doc in documents] == ["restaurado_do_backup = 2"]

    def test_deleted_file_vectors_are_removed(self, workspace):
        doomed = workspace / "doomed.py"
        doomed.write_text("x = 1\n", encoding="utf-8")
        run_indexing_pipeline(workspace)
        doomed.unlink()
        run_indexing_pipeline(workspace)
        assert _code_collection(workspace).get(where={"file_path": str(doomed)})["ids"] == []


class TestRuleFileInsideWorkspace:
    def test_editing_rule_md_inside_workspace_keeps_rule_chunks(self, workspace, monkeypatch):
        """O sync de código apagava por file_path também os chunks RULE:: do mesmo .md."""
        rules_dir = workspace / "my_rules"
        rules_dir.mkdir()
        rule = rules_dir / "no_eval.md"
        rule.write_text("# Sem eval\nNunca use eval.\n", encoding="utf-8")
        monkeypatch.setattr(rules_module, "get_rules_directories", lambda workspace_dir=None: [rules_dir])

        sync_rules(workspace)
        run_indexing_pipeline(workspace)
        time.sleep(0.01)
        rule.write_text("# Sem eval\nNunca use eval nem exec.\n", encoding="utf-8")
        sync_rules(workspace)
        run_indexing_pipeline(workspace)

        collection = _code_collection(workspace)
        rule_chunks = collection.get(where={"$and": [{"file_path": str(rule)}, {"is_rule": True}]})
        code_chunks = collection.get(where={"$and": [{"file_path": str(rule)}, {"is_rule": {"$ne": True}}]})
        assert rule_chunks["ids"], "os chunks da regra foram apagados pelo sync de código"
        assert all("exec" in doc for doc in code_chunks["documents"])


class TestSkippedFiles:
    def test_empty_and_binary_files_are_not_reread(self, workspace):
        (workspace / "ok.py").write_text("x = 1\n", encoding="utf-8")
        (workspace / "vazio.py").write_text("", encoding="utf-8")
        (workspace / "binario.txt").write_bytes(b"\xff\xfe\x00\x01")

        assert run_indexing_pipeline(workspace) == 3
        assert set(load_skipped_files(workspace)) == {
            str(workspace / "vazio.py"),
            str(workspace / "binario.txt"),
        }
        assert run_indexing_pipeline(workspace) == 0

    def test_skipped_file_is_indexed_once_it_gets_content(self, workspace):
        empty = workspace / "vazio.py"
        empty.write_text("", encoding="utf-8")
        run_indexing_pipeline(workspace)

        empty.write_text("agora_tem_conteudo = True\n", encoding="utf-8")
        assert run_indexing_pipeline(workspace) == 1
        assert str(empty) not in load_skipped_files(workspace)
        assert _code_collection(workspace).get(where={"file_path": str(empty)})["ids"]

    def test_deleted_skipped_file_is_pruned_from_registry(self, workspace):
        empty = workspace / "vazio.py"
        empty.write_text("", encoding="utf-8")
        run_indexing_pipeline(workspace)
        empty.unlink()
        run_indexing_pipeline(workspace)
        assert load_skipped_files(workspace) == {}

    def test_corrupted_registry_is_ignored(self, workspace):
        get_skipped_files_path(workspace).write_text("{ inválido", encoding="utf-8")
        (workspace / "a.py").write_text("x = 1\n", encoding="utf-8")
        assert run_indexing_pipeline(workspace) == 1


class TestWorkspaceLocation:
    def test_relative_workspace_indexes_into_its_own_goodfella_dir(self, tmp_path, monkeypatch):
        """Workspace relativo quebrava no relative_to; e o banco ia para o cwd, não para o workspace."""
        project = tmp_path / "proj"
        project.mkdir()
        (project / "a.py").write_text("x = 1\n", encoding="utf-8")
        (project / "vazio.py").write_text("", encoding="utf-8")
        monkeypatch.chdir(tmp_path)

        assert run_indexing_pipeline("proj") == 2
        assert run_indexing_pipeline("proj") == 0
        assert not (tmp_path / GOODFELLA_DIR).exists()
        assert (project / GOODFELLA_DIR / "vector_db").is_dir()
        assert get_skipped_files_path(project).is_file()

        relative_path = _code_collection(project).get(include=["metadatas"])["metadatas"][0]["relative_path"]
        assert relative_path == "a.py"


# ---------------------------------------------------------------- RAG: coleção de embeddings

class TestCollectionNames:
    def _set_model(self, model: str) -> str:
        save_config({**DEFAULT_CONFIG, "embedding": {"provider": "ollama", "model": model}})
        return get_collection_name()

    def test_short_model_names_keep_previous_collection_name(self):
        """Compatibilidade: coleções criadas antes da correção continuam sendo encontradas."""
        assert self._set_model("nomic-embed-text") == "goodfella_codebase__ollama_nomic-embed-text"

    def test_models_sharing_a_long_prefix_get_distinct_collections(self):
        assert self._set_model("x" * 30 + "-v1") != self._set_model("x" * 30 + "-v2")

    @pytest.mark.parametrize("model", ["mymodel:", "modelo/", "x" * 80, "nomic-embed-text:latest"])
    def test_generated_names_are_accepted_by_the_store(self, workspace, model):
        name = self._set_model(model)
        assert name[-1].isalnum() and 3 <= len(name) <= 63
        get_client(workspace).get_or_create_collection(name)  # não pode lançar


# ---------------------------------------------------------------- Scanner

class TestScanner:
    def _scan(self, root: Path) -> list:
        return sorted(p.relative_to(root).as_posix() for p in scan_workspace(root))

    def test_nested_gitignore_with_negation_overrides_parent(self, tmp_path):
        (tmp_path / ".gitignore").write_text("*_gen.py\n", encoding="utf-8")
        (tmp_path / "app").mkdir()
        (tmp_path / "app" / ".gitignore").write_text("!keep_gen.py\nlocal.py\n", encoding="utf-8")
        for name in ["app/keep_gen.py", "app/drop_gen.py", "app/local.py", "root_gen.py", "local.py"]:
            (tmp_path / name).write_text("x = 1", encoding="utf-8")

        assert self._scan(tmp_path) == ["app/keep_gen.py", "local.py"]

    def test_nested_gitignore_patterns_are_relative_to_their_directory(self, tmp_path):
        (tmp_path / "lib" / "sub").mkdir(parents=True)
        (tmp_path / "lib" / ".gitignore").write_text("/b.py\n", encoding="utf-8")  # ancorado em lib/
        for name in ["b.py", "lib/b.py", "lib/sub/b.py"]:
            (tmp_path / name).write_text("x = 1", encoding="utf-8")

        assert self._scan(tmp_path) == ["b.py", "lib/sub/b.py"]

    def test_nested_gitignore_does_not_leak_into_sibling_directories(self, tmp_path):
        (tmp_path / "a").mkdir()
        (tmp_path / "b").mkdir()
        (tmp_path / "a" / ".gitignore").write_text("*.py\n", encoding="utf-8")
        (tmp_path / "a" / "x.py").write_text("x = 1", encoding="utf-8")
        (tmp_path / "b" / "y.py").write_text("y = 1", encoding="utf-8")

        assert self._scan(tmp_path) == ["b/y.py"]

    def test_dockerfiles_are_indexed(self, tmp_path):
        for name in ["Dockerfile", "Dockerfile.dev", "Containerfile", "Makefile"]:
            (tmp_path / name).write_text("FROM python", encoding="utf-8")
        assert self._scan(tmp_path) == ["Containerfile", "Dockerfile", "Dockerfile.dev"]

    def test_gitignore_with_invalid_bytes_does_not_break_scan(self, tmp_path):
        (tmp_path / ".gitignore").write_bytes(b"\xff\xfe\nignored.py\n")
        (tmp_path / "ignored.py").write_text("x = 1", encoding="utf-8")
        (tmp_path / "kept.py").write_text("x = 1", encoding="utf-8")
        assert self._scan(tmp_path) == ["kept.py"]


# ---------------------------------------------------------------- Configuração

class TestConfigShapes:
    @pytest.mark.parametrize("raw", ['{"provider": null}', '{"provider": 42}', '{"provider": "  "}'])
    def test_invalid_provider_falls_back_to_default(self, raw):
        (Path.home() / ".goodfella_config").write_text(raw, encoding="utf-8")
        assert load_config()["provider"] == DEFAULT_CONFIG["provider"]

    @pytest.mark.parametrize("key", ["models", "api_keys", "embedding"])
    def test_non_dict_sub_keys_fall_back_to_default(self, key):
        (Path.home() / ".goodfella_config").write_text(json.dumps({key: [1, 2]}), encoding="utf-8")
        assert load_config()[key] == DEFAULT_CONFIG[key]

    @pytest.mark.parametrize("payload", [b"[1, 2]", b'"texto"', b"\xff\xfe{}"])
    def test_non_object_or_undecodable_file_returns_defaults(self, payload):
        (Path.home() / ".goodfella_config").write_bytes(payload)
        assert load_config() == DEFAULT_CONFIG

    def test_status_and_welcome_survive_broken_config(self, recorded_console):
        (Path.home() / ".goodfella_config").write_text('{"provider": null, "models": "x"}', encoding="utf-8")
        app.print_welcome()
        commands.handle_status()
        assert "Provedor Ativo:" in recorded_console.export_text()


# ---------------------------------------------------------------- Histórico

class TestHistoryStorage:
    def test_non_string_content_is_coerced(self, tmp_path):
        path = get_history_path(tmp_path)
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps([{"role": "user", "content": 5}, {"role": "ai", "content": None}]), encoding="utf-8")
        assert [m.content for m in load_history(workspace_dir=tmp_path)] == ["5", ""]

    def test_stored_history_is_capped(self, tmp_path):
        for i in range(MAX_STORED_HISTORY_MESSAGES + 30):
            save_message("user", f"m{i}", workspace_dir=tmp_path)
        data = json.loads(get_history_path(tmp_path).read_text(encoding="utf-8"))
        assert len(data) == MAX_STORED_HISTORY_MESSAGES
        assert data[-1]["content"] == f"m{MAX_STORED_HISTORY_MESSAGES + 29}"

    def test_save_leaves_no_temporary_file(self, tmp_path):
        save_message("user", "oi", workspace_dir=tmp_path)
        assert sorted(p.name for p in get_history_path(tmp_path).parent.iterdir()) == ["chat_history.json"]


# ---------------------------------------------------------------- Comandos

class TestReviewArguments:
    @pytest.mark.parametrize("raw, expected", [
        ("a.py b.py", ["a.py", "b.py"]),
        ("a.py,b.py, c.py", ["a.py", "b.py", "c.py"]),
        ('"minha pasta/a.py" b.py', ["minha pasta/a.py", "b.py"]),
        ("a.py a.py,a.py", ["a.py"]),
        ('"aspas abertas.py', ['"aspas', "abertas.py"]),
        ("  ,  ", []),
    ])
    def test_parse_review_args(self, raw, expected):
        assert commands.parse_review_args(raw) == expected

    @patch("goodfella.cli.commands.get_client", side_effect=RuntimeError("sem RAG"))
    def test_review_reads_file_with_spaces_once(self, mock_client, workspace):
        (workspace / "minha pasta").mkdir()
        (workspace / "minha pasta" / "a.py").write_text("def ok():\n    return 1\n", encoding="utf-8")

        user_msg, system_prompt = commands.handle_review('/review "minha pasta/a.py" "minha pasta/a.py"')

        assert user_msg == "/review minha pasta/a.py"
        assert system_prompt.count("--- Arquivo: minha pasta/a.py ---") == 1


class TestDeepReviewLimit:
    def test_aborts_above_max_index_files_without_asking(self, workspace, recorded_console):
        save_config({**DEFAULT_CONFIG, "max_index_files": 2})
        for i in range(3):
            (workspace / f"f{i}.py").write_text("x = 1\n", encoding="utf-8")

        with patch("goodfella.cli.commands.Confirm.ask") as mock_confirm, \
                patch("pathlib.Path.read_text", side_effect=AssertionError("não deveria ler arquivos")):
            assert commands.handle_deep_review("/deep-review") == (None, None)
        mock_confirm.assert_not_called()
        assert "Deep Review abortado" in recorded_console.export_text()

    def test_reported_file_count_excludes_unreadable_files(self, workspace, recorded_console):
        (workspace / "ok.py").write_text("x = 1\n", encoding="utf-8")
        (workspace / "binario.txt").write_bytes(b"\xff\xfe\x00")

        with patch("goodfella.cli.commands.Confirm.ask", return_value=False):
            commands.handle_deep_review("/deep-review")
        assert "O projeto contém 1 arquivos" in recorded_console.export_text()


class TestLlmErrorClassification:
    class _StatusError(Exception):
        def __init__(self, message, status_code):
            super().__init__(message)
            self.status_code = status_code

    class _Response:
        def __init__(self, status_code):
            self.status_code = status_code

    @pytest.mark.parametrize("error, expected", [
        (Exception("O prompt tem 4013 tokens"), "unknown"),
        (Exception("arquivo de cache not found"), "unknown"),
        (Exception("erro 4290 interno"), "unknown"),
        (_StatusError("chave ruim", 401), "auth"),
        (_StatusError("sem permissão", 403), "auth"),
        (_StatusError("devagar", 429), "rate_limit"),
        (_StatusError("sumiu", 404), "not_found"),
        (Exception("AuthenticationError: 401 Unauthorized"), "auth"),
        (Exception("RateLimitError: 429 Too Many Requests"), "rate_limit"),
        (Exception("You exceeded your current quota"), "rate_limit"),
        (Exception('model "qwen" not found, try pulling it first'), "not_found"),
        (ConnectionRefusedError("[Errno 111] Connection refused"), "connection"),
    ])
    def test_classification(self, error, expected):
        assert app.classify_llm_error(error) == expected

    def test_status_from_http_response(self):
        error = Exception("falhou")
        error.response = self._Response(429)
        assert app.classify_llm_error(error) == "rate_limit"


class TestGitignoreEntry:
    @pytest.mark.parametrize("existing", [
        ".goodfella", ".goodfella/", "/.goodfella", "/.goodfella/", ".goodfella/*", ".goodfella/**", "**/.goodfella/",
    ])
    def test_existing_variants_are_not_duplicated(self, tmp_path, monkeypatch, existing):
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".gitignore").write_text(f"{existing}\n", encoding="utf-8")
        init_environment()
        assert (tmp_path / ".gitignore").read_text(encoding="utf-8") == f"{existing}\n"

    @pytest.mark.parametrize("existing", [".goodfellas/", "goodfella/", "!.goodfella/", "# .goodfella/"])
    def test_lookalikes_still_get_the_entry(self, tmp_path, monkeypatch, existing):
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".gitignore").write_text(f"{existing}\n", encoding="utf-8")
        init_environment()
        assert (tmp_path / ".gitignore").read_text(encoding="utf-8").endswith("# Goodfella\n.goodfella/\n")


# ---------------------------------------------------------------- Saída no terminal (markup do Rich)

class TestMarkupEscaping:
    """Texto dinâmico com colchetes sumia (lido como tag) ou derrubava o print com MarkupError."""

    BRACKETED = "nome inválido: use [a-zA-Z0-9._-] e feche com [/x]"

    def test_refresh_error_with_brackets_is_shown_verbatim(self, workspace, recorded_console):
        with patch("goodfella.cli.commands.sync_rules", side_effect=RuntimeError(self.BRACKETED)):
            commands.handle_refresh()
        assert self.BRACKETED in recorded_console.export_text()

    def test_startup_sync_error_with_brackets_does_not_crash(self, workspace, recorded_console):
        with patch("goodfella.cli.app.sync_rules", side_effect=RuntimeError(self.BRACKETED)), \
                patch("goodfella.cli.app.get_llm"), \
                patch.object(recorded_console, "input", side_effect=["/exit"]):
            app.main()  # antes: MarkupError dentro do except -> Erro Fatal / traceback
        assert self.BRACKETED in recorded_console.export_text()

    def test_llm_error_with_brackets_is_shown_verbatim(self, workspace, recorded_console):
        with patch("goodfella.cli.app.get_llm") as mock_get_llm, \
                patch("goodfella.cli.app.sync_rules"), patch("goodfella.cli.app.run_indexing_pipeline"), \
                patch.object(recorded_console, "input", side_effect=["oi", "/exit"]):
            mock_get_llm.return_value.stream.side_effect = RuntimeError(self.BRACKETED)
            app.main()
        assert self.BRACKETED in recorded_console.export_text()

    @patch("goodfella.cli.commands.get_client", side_effect=RuntimeError("sem RAG"))
    def test_missing_file_name_with_brackets_is_shown(self, mock_client, workspace, recorded_console):
        commands.handle_review("/review app/[id]/page.tsx")
        assert "Arquivo app/[id]/page.tsx não encontrado" in recorded_console.export_text()

    def test_help_shows_review_arguments(self, recorded_console):
        commands.handle_help()
        assert "/review [arquivos]" in recorded_console.export_text()
