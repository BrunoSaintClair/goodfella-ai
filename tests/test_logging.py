"""Falhas recuperáveis precisam deixar rastro (P0.4)."""

import json
from pathlib import Path
from unittest.mock import patch, MagicMock

from goodfella.cli.ui import console
from goodfella.core.env import init_environment, GOODFELLA_DIR
from goodfella.core.logs import get_logger, get_log_path
from goodfella.llm.memory import load_history, save_message, get_history_path


def _flush():
    for h in get_logger().handlers:
        h.flush()


class TestLogger:
    def test_no_dir_means_no_side_effects(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        get_logger().warning("sem pasta")
        assert not (tmp_path / GOODFELLA_DIR).exists()

    def test_writes_to_project_log(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        init_environment()
        get_logger().warning("mensagem de teste")
        _flush()
        assert "mensagem de teste" in get_log_path().read_text(encoding="utf-8")

    def test_follows_cwd_changes(self, tmp_path, monkeypatch):
        a, b = tmp_path / "a", tmp_path / "b"
        a.mkdir(); b.mkdir()
        for d, msg in ((a, "msg-a"), (b, "msg-b")):
            monkeypatch.chdir(d)
            init_environment()
            get_logger().warning(msg)
            _flush()
        assert "msg-a" in (a / GOODFELLA_DIR / "goodfella.log").read_text()
        assert "msg-b" not in (a / GOODFELLA_DIR / "goodfella.log").read_text()


class TestNoSilentFailures:
    def test_corrupt_history_is_logged_and_backed_up(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        init_environment()
        path = get_history_path()
        path.write_text("{ nao e json", encoding="utf-8")

        save_message("user", "oi")

        assert json.loads(path.read_text(encoding="utf-8"))[0]["content"] == "oi"
        assert path.with_suffix(".json.corrupt").read_text(encoding="utf-8") == "{ nao e json"
        _flush()
        assert "corrompido" in get_log_path().read_text(encoding="utf-8")

    def test_unreadable_history_on_load_is_logged(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        init_environment()
        get_history_path().write_text("???", encoding="utf-8")
        assert load_history() == []
        _flush()
        assert "ilegível" in get_log_path().read_text(encoding="utf-8")

    @patch("goodfella.cli.app.get_llm")
    @patch("goodfella.cli.app.get_collection", side_effect=RuntimeError("chroma off"))
    @patch("goodfella.cli.app.sync_rules")
    @patch("goodfella.cli.app.run_indexing_pipeline")
    def test_rag_failure_in_chat_warns_user_and_logs(self, _p, _s, _c, mock_llm, tmp_path, monkeypatch):
        from goodfella.cli.app import main
        monkeypatch.chdir(tmp_path)
        chunk = MagicMock(); chunk.content = "ok"
        llm = MagicMock(); llm.stream.return_value = iter([chunk])
        mock_llm.return_value = llm

        with patch.object(console, "input", side_effect=["pergunta", "/exit"]), \
             patch.object(console, "print") as mock_print:
            main()

        printed = " ".join(str(c.args[0]) for c in mock_print.call_args_list if c.args)
        assert "RAG" in printed and "indisponível" in printed
        _flush()
        assert "chroma off" in get_log_path().read_text(encoding="utf-8")

    @patch("goodfella.cli.app.get_llm")
    @patch("goodfella.cli.app.sync_rules", side_effect=RuntimeError("ollama embedding off"))
    @patch("goodfella.cli.app.run_indexing_pipeline")
    def test_sync_failure_does_not_kill_the_app(self, _p, _s, mock_llm, tmp_path, monkeypatch):
        from goodfella.cli.app import main
        monkeypatch.chdir(tmp_path)
        mock_llm.return_value = MagicMock()
        with patch.object(console, "input", side_effect=["/exit"]):
            main()  # não deve levantar SystemExit
        _flush()
        assert "ollama embedding off" in get_log_path().read_text(encoding="utf-8")
