"""Testes de regressão dos bugs corrigidos na v0.2.1."""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from goodfella.cli.app import is_connection_error, main, warn_if_context_exceeded
from goodfella.cli.commands import get_editor_commands, handle_refresh, handle_review
from goodfella.cli.ui import console
from goodfella.core.config import DEFAULT_CONFIG, get_ollama_num_ctx, load_config, save_config
from goodfella.core.constants import DEFAULT_OLLAMA_NUM_CTX
from goodfella.core.env import GOODFELLA_DIR, init_environment
from goodfella.llm.memory import load_history, save_message
from goodfella.rag.scanner import scan_workspace


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch) -> Path:
    """Isola o ~/.goodfella_config e roda a partir de um projeto temporário."""
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    monkeypatch.chdir(project)
    return project


def _printed(mock_print) -> str:
    return " ".join(str(call.args[0]) for call in mock_print.call_args_list if call.args)


def _chunk(text: str) -> MagicMock:
    chunk = MagicMock()
    chunk.content = text
    return chunk


class TestKeyboardInterrupt:
    """B1: Ctrl+C não pode derrubar a CLI com traceback."""

    @patch("goodfella.cli.app.get_client", side_effect=RuntimeError("sem RAG"))
    @patch("goodfella.cli.app.get_llm")
    @patch("goodfella.cli.app.run_indexing_pipeline")
    @patch("goodfella.cli.app.sync_rules")
    def test_ctrl_c_during_stream_cancels_only_the_answer(
        self, mock_sync, mock_pipe, mock_get_llm, mock_client, isolated_home
    ):
        init_environment()

        def interrupted_stream(_messages):
            yield _chunk("Resposta parc")
            raise KeyboardInterrupt

        mock_llm = MagicMock()
        mock_llm.stream.side_effect = interrupted_stream
        mock_get_llm.return_value = mock_llm

        inputs = ["Pergunta longa", "/exit"]
        with patch.object(console, "input", side_effect=inputs), patch.object(console, "print") as mock_print:
            main()  # não pode propagar KeyboardInterrupt

        assert "Operação interrompida" in _printed(mock_print)
        # Resposta incompleta não vai para o histórico
        assert not (isolated_home / GOODFELLA_DIR / "chat_history.json").exists()

    @patch("goodfella.cli.app.handle_setup", side_effect=KeyboardInterrupt)
    @patch("goodfella.cli.app.get_llm")
    @patch("goodfella.cli.app.run_indexing_pipeline")
    @patch("goodfella.cli.app.sync_rules")
    @patch("goodfella.cli.app.init_environment")
    def test_ctrl_c_inside_command_returns_to_prompt(
        self, mock_init, mock_sync, mock_pipe, mock_get_llm, mock_setup, isolated_home
    ):
        inputs = ["/setup", "/exit"]
        with patch.object(console, "input", side_effect=inputs) as mock_input:
            main()
        # Depois do Ctrl+C o REPL voltou a pedir entrada (e recebeu o /exit)
        assert mock_input.call_count == 2

    @patch("goodfella.cli.app.get_llm")
    @patch("goodfella.cli.app.run_indexing_pipeline")
    @patch("goodfella.cli.app.sync_rules", side_effect=KeyboardInterrupt)
    @patch("goodfella.cli.app.init_environment")
    def test_ctrl_c_during_startup_sync_skips_sync(
        self, mock_init, mock_sync, mock_pipe, mock_get_llm, isolated_home
    ):
        with patch.object(console, "input", side_effect=["/exit"]) as mock_input, \
                patch.object(console, "print") as mock_print:
            main()
        assert "Sincronização interrompida" in _printed(mock_print)
        mock_input.assert_called_once()

    @patch("goodfella.cli.app.Confirm.ask", side_effect=KeyboardInterrupt)
    @patch("goodfella.cli.app.unsafe_workspace_reason", return_value="o seu diretório home")
    def test_ctrl_c_on_unsafe_workspace_prompt_exits_cleanly(self, mock_reason, mock_confirm, isolated_home):
        main()  # sem traceback e sem SystemExit


class TestCommandFailuresAreNotFatal:
    """B2: falhas em comandos não podem virar 'Erro Fatal' + sys.exit(1)."""

    @patch("goodfella.cli.commands.run_indexing_pipeline", side_effect=RuntimeError("Ollama embeddings offline"))
    @patch("goodfella.cli.commands.sync_rules")
    def test_refresh_handles_generic_errors(self, mock_sync, mock_pipe, isolated_home):
        with patch.object(console, "print") as mock_print:
            handle_refresh()
        assert "Não foi possível sincronizar" in _printed(mock_print)

    @patch("goodfella.cli.app.handle_status", side_effect=RuntimeError("disco cheio"))
    @patch("goodfella.cli.app.get_llm")
    @patch("goodfella.cli.app.run_indexing_pipeline")
    @patch("goodfella.cli.app.sync_rules")
    @patch("goodfella.cli.app.init_environment")
    def test_unexpected_command_error_keeps_repl_alive(
        self, mock_init, mock_sync, mock_pipe, mock_get_llm, mock_status, isolated_home
    ):
        inputs = ["/status", "/exit"]
        with patch.object(console, "input", side_effect=inputs) as mock_input, \
                patch.object(console, "print") as mock_print:
            main()  # não pode chamar sys.exit
        assert mock_input.call_count == 2
        output = _printed(mock_print)
        assert "disco cheio" in output
        assert "Erro Fatal" not in output

    @patch("goodfella.cli.commands.get_client", side_effect=RuntimeError("banco travado"))
    def test_review_survives_vector_db_failure(self, mock_client, isolated_home):
        (isolated_home / "service.py").write_text("class Service:\n    pass\n", encoding="utf-8")
        user_msg, system_prompt = handle_review("/review service.py")
        assert user_msg == "/review service.py"
        assert "Nenhuma regra disponível." in system_prompt
        assert "class Service" in system_prompt


class TestDefaultConfigIsolation:
    """B3: load_config() não pode devolver referências aos dicts do DEFAULT_CONFIG."""

    def test_mutating_loaded_config_without_file_keeps_defaults(self, isolated_home):
        config = load_config()
        config["api_keys"]["openai"] = "sk-vazou"
        config["models"]["openai"] = "modelo-alterado"
        config["embedding"]["provider"] = "ollama"

        assert DEFAULT_CONFIG["api_keys"]["openai"] == ""
        assert DEFAULT_CONFIG["models"]["openai"] == "gpt-4o"
        assert DEFAULT_CONFIG["embedding"]["provider"] == "default"

    def test_mutating_partial_config_keeps_defaults(self, isolated_home):
        save_config({"provider": "openai"})  # sem models/api_keys: herdam os padrões
        config = load_config()
        config["api_keys"]["openai"] = "sk-vazou"
        assert DEFAULT_CONFIG["api_keys"]["openai"] == ""

    def test_corrupted_config_returns_independent_copy(self, isolated_home):
        (Path.home() / ".goodfella_config").write_text("{ inválido", encoding="utf-8")
        config = load_config()
        config["models"]["ollama"] = "outro"
        assert DEFAULT_CONFIG["models"]["ollama"] == "qwen2.5-coder:1.5b"


class FakeConnectError(Exception):
    """Simula httpx.ConnectError sem depender da biblioteca."""


FakeConnectError.__name__ = "ConnectError"


class TestConnectionErrorDetection:
    """B4: a falha de conexão é detectada pelo tipo, não só por trechos de mensagem."""

    @pytest.mark.parametrize("error", [
        ConnectionError("Failed to connect to Ollama. Please check that Ollama is downloaded, running and accessible."),
        ConnectionRefusedError("[Errno 111] Connection refused"),
        FakeConnectError("[WinError 10061] No connection could be made because the target machine actively refused it"),
        RuntimeError("[WinError 10061] Nenhuma conexão pôde ser feita"),
    ])
    def test_detects_connection_errors(self, error):
        assert is_connection_error(error)

    def test_detects_chained_connection_error(self):
        try:
            try:
                raise FakeConnectError("boom")
            except FakeConnectError as inner:
                raise RuntimeError("falha genérica do provedor") from inner
        except RuntimeError as outer:
            assert is_connection_error(outer)

    @pytest.mark.parametrize("error", [
        ValueError("modelo inválido"),
        Exception("AuthenticationError: 401 Unauthorized"),
        Exception("NotFoundError: 404 model not found"),
    ])
    def test_ignores_other_errors(self, error):
        assert not is_connection_error(error)

    @patch("goodfella.cli.app.get_client", side_effect=RuntimeError("sem RAG"))
    @patch("goodfella.cli.app.get_llm")
    @patch("goodfella.cli.app.run_indexing_pipeline")
    @patch("goodfella.cli.app.sync_rules")
    @patch("goodfella.cli.app.init_environment")
    def test_repl_shows_ollama_hint_for_real_ollama_error(
        self, mock_init, mock_sync, mock_pipe, mock_get_llm, mock_client, isolated_home
    ):
        mock_llm = MagicMock()
        mock_llm.stream.side_effect = ConnectionError("Failed to connect to Ollama. Please check that Ollama is running.")
        mock_get_llm.return_value = mock_llm

        with patch.object(console, "input", side_effect=["oi", "/exit"]), patch.object(console, "print") as mock_print:
            main()

        output = _printed(mock_print)
        assert "Não foi possível alcançar o provedor local (Ollama)" in output
        assert "Erro inesperado do LLM" not in output

    @patch("goodfella.cli.app.get_client", side_effect=RuntimeError("sem RAG"))
    @patch("goodfella.cli.app.get_llm")
    @patch("goodfella.cli.app.run_indexing_pipeline")
    @patch("goodfella.cli.app.sync_rules")
    @patch("goodfella.cli.app.init_environment")
    def test_repl_does_not_blame_ollama_for_cloud_provider(
        self, mock_init, mock_sync, mock_pipe, mock_get_llm, mock_client, isolated_home
    ):
        save_config({**DEFAULT_CONFIG, "provider": "openai"})
        mock_llm = MagicMock()
        mock_llm.stream.side_effect = FakeConnectError("Connection error.")
        mock_get_llm.return_value = mock_llm

        with patch.object(console, "input", side_effect=["oi", "/exit"]), patch.object(console, "print") as mock_print:
            main()

        output = _printed(mock_print)
        assert "provedor de nuvem" in output
        assert "Ollama" not in output.split("Erro de Conexão")[1]


class TestEditorResolution:
    """B5: $EDITOR com argumentos e wrappers .cmd do Windows."""

    def test_editor_with_arguments_is_split(self, monkeypatch):
        monkeypatch.delenv("VISUAL", raising=False)
        monkeypatch.setenv("EDITOR", "code --wait")
        with patch("goodfella.cli.commands.shutil.which", side_effect=lambda name: f"/resolved/{name}"):
            commands = get_editor_commands()
        assert commands[0] == ["/resolved/code", "--wait"]

    def test_missing_editors_are_skipped(self, monkeypatch):
        monkeypatch.delenv("VISUAL", raising=False)
        monkeypatch.setenv("EDITOR", "editor-que-nao-existe")
        with patch("goodfella.cli.commands.shutil.which", return_value=None):
            assert get_editor_commands() == []

    def test_visual_takes_precedence_over_editor(self, monkeypatch):
        monkeypatch.setenv("VISUAL", "subl -w")
        monkeypatch.setenv("EDITOR", "vim")
        with patch("goodfella.cli.commands.shutil.which", side_effect=lambda name: f"/resolved/{name}"):
            commands = get_editor_commands()
        assert commands[0] == ["/resolved/subl", "-w"]
        assert ["/resolved/vim"] in commands

    def test_windows_falls_back_to_notepad(self, monkeypatch):
        monkeypatch.delenv("VISUAL", raising=False)
        monkeypatch.delenv("EDITOR", raising=False)
        monkeypatch.setattr("goodfella.cli.commands.os.name", "nt")
        with patch("goodfella.cli.commands.shutil.which", side_effect=lambda name: f"C:\\Windows\\{name}.exe"):
            assert get_editor_commands() == [["C:\\Windows\\notepad.exe"]]


class TestScannerFilters:
    """B6 e B10: pastas *.egg-info ignoradas e extensões sem diferenciar maiúsculas."""

    def test_egg_info_directories_are_ignored(self, tmp_path: Path):
        egg = tmp_path / "src" / "goodfella.egg-info"
        egg.mkdir(parents=True)
        (egg / "SOURCES.txt").write_text("src/goodfella/__init__.py", encoding="utf-8")
        (tmp_path / "src" / "main.py").write_text("print('ok')", encoding="utf-8")

        names = {p.name for p in scan_workspace(tmp_path)}
        assert names == {"main.py"}

    def test_uppercase_extensions_are_indexed(self, tmp_path: Path):
        (tmp_path / "Legacy.PY").write_text("x = 1", encoding="utf-8")
        (tmp_path / "README.MD").write_text("# Doc", encoding="utf-8")
        (tmp_path / "image.PNG").write_bytes(b"\x89PNG")

        names = {p.name for p in scan_workspace(tmp_path)}
        assert names == {"Legacy.PY", "README.MD"}


class TestOllamaNumCtxValidation:
    """B7: um ollama_num_ctx inválido não pode quebrar o aviso de contexto."""

    @pytest.mark.parametrize("value", ["8192", None, 0, -1, True, 3.5])
    def test_invalid_values_fall_back_to_default(self, value):
        assert get_ollama_num_ctx({"ollama_num_ctx": value}) == DEFAULT_OLLAMA_NUM_CTX

    def test_valid_value_is_kept(self):
        assert get_ollama_num_ctx({"ollama_num_ctx": 32768}) == 32768

    def test_warning_does_not_crash_with_string_num_ctx(self, isolated_home):
        save_config({**DEFAULT_CONFIG, "ollama_num_ctx": "8192"})
        with patch.object(console, "print") as mock_print:
            warn_if_context_exceeded([MagicMock(content="x" * 100_000)])
        assert str(DEFAULT_OLLAMA_NUM_CTX) in _printed(mock_print)


class TestReviewScope:
    """B8: o /review só pode citar arquivos que foram realmente lidos."""

    @patch("goodfella.cli.commands.get_client", side_effect=RuntimeError("sem RAG"))
    def test_missing_files_are_left_out_of_prompt(self, mock_client, isolated_home):
        (isolated_home / "existe.py").write_text("def ok():\n    return 1\n", encoding="utf-8")

        user_msg, system_prompt = handle_review("/review existe.py fantasma.py")

        assert user_msg == "/review existe.py"
        assert "fantasma.py" not in system_prompt
        assert "`existe.py`" in system_prompt


class TestHistoryWithWrongShape:
    """B9: um chat_history.json com JSON válido mas que não é lista não pode derrubar o chat."""

    def _write(self, tmp_path: Path, payload) -> Path:
        path = tmp_path / GOODFELLA_DIR / "chat_history.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_load_history_ignores_non_list_json(self, tmp_path: Path):
        self._write(tmp_path, {"role": "user", "content": "oi"})
        assert load_history(workspace_dir=tmp_path) == []

    def test_load_history_skips_non_dict_entries(self, tmp_path: Path):
        self._write(tmp_path, ["lixo", 42, {"role": "user", "content": "válida"}])
        messages = load_history(workspace_dir=tmp_path)
        assert [m.content for m in messages] == ["válida"]

    def test_save_message_recovers_from_non_list_json(self, tmp_path: Path):
        path = self._write(tmp_path, {"inesperado": True})

        save_message("user", "nova", workspace_dir=tmp_path)

        assert json.loads(path.read_text(encoding="utf-8")) == [{"role": "user", "content": "nova"}]
        backup = path.with_suffix(".json.corrupt")
        assert json.loads(backup.read_text(encoding="utf-8")) == {"inesperado": True}
