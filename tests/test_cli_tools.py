"""Alvos do /review e menções @ (3.4, 3.5), scanner (1.4), Tab (3.6) e janela de contexto (1.7)."""

from pathlib import Path
from unittest.mock import patch

import pytest

from goodfella.cli import commands
from goodfella.cli.completion import Completer, complete_path
from goodfella.cli.files import build_files_context, expand_targets, extract_mentions
from goodfella.core.constants import MAX_INDEXED_FILE_BYTES
from goodfella.core.env import init_environment
from goodfella.llm.context import get_context_window
from goodfella.rag.scanner import scan_workspace


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.chdir(tmp_path)
    init_environment()
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "src" / "a.py").write_text("def a():\n    return 1\n", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "b.py").write_text("def b():\n    return 2\n", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "c.ts").write_text("export const c = 1;\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# readme\n", encoding="utf-8")
    return tmp_path


class TestScannerIgnoresGeneratedFiles:
    def test_lockfiles_minified_and_large_files(self, project):
        (project / "package-lock.json").write_text("{}", encoding="utf-8")
        (project / "pnpm-lock.yaml").write_text("x: 1", encoding="utf-8")
        (project / "app.min.js").write_text("var a=1;", encoding="utf-8")
        (project / "dump.json").write_text("x" * (MAX_INDEXED_FILE_BYTES + 1), encoding="utf-8")
        (project / "ok.json").write_text("{}", encoding="utf-8")
        names = {p.name for p in scan_workspace(project)}
        assert "ok.json" in names
        assert not names & {"package-lock.json", "pnpm-lock.yaml", "app.min.js", "dump.json"}


class TestExpandTargets:
    def test_file_dir_and_glob(self, project):
        result = expand_targets(["README.md", "src/pkg", "src/**/*.py"])
        assert result.files == ["README.md", "src/pkg/b.py", "src/pkg/c.ts", "src/a.py"]
        assert result.missing == []

    def test_missing_targets(self, project):
        result = expand_targets(["nada.py", "vazia/", "*.go"])
        assert result.files == []
        assert result.missing == ["nada.py", "vazia/", "*.go"]

    def test_directory_respects_gitignore(self, project):
        (project / ".gitignore").write_text("src/pkg/c.ts\n", encoding="utf-8")
        assert expand_targets(["src/"]).files == ["src/a.py", "src/pkg/b.py"]

    def test_review_accepts_directories_and_globs(self, project):
        with patch("goodfella.cli.commands.get_client", side_effect=RuntimeError("sem RAG")):
            user_msg, prompt = commands.handle_review('/review src/pkg "*.md"')
        assert user_msg == "/review src/pkg/b.py, src/pkg/c.ts, README.md"
        assert "--- Arquivo: src/pkg/b.py ---" in prompt
        assert "--- Arquivo: README.md ---" in prompt

    @patch("goodfella.cli.commands.Confirm.ask", return_value=False)
    def test_review_confirms_many_files(self, mock_confirm, project):
        for i in range(commands.REVIEW_CONFIRM_FILES + 1):
            (project / "src" / f"m{i}.py").write_text("x = 1\n", encoding="utf-8")
        assert commands.handle_review("/review src") == (None, None)
        assert mock_confirm.called


class TestMentions:
    def test_extracts_existing_paths_and_reports_missing(self, project):
        files, missing = extract_mentions("compare @src/a.py com @src/pkg/, e @nada.py? @property e a@b.com")
        assert files == ["src/a.py", "src/pkg/b.py", "src/pkg/c.ts"]
        assert missing == ["nada.py"]  # @property não parece caminho; e-mail não é menção

    def test_trailing_punctuation(self, project):
        assert extract_mentions("o que faz (@src/a.py)?")[0] == ["src/a.py"]

    def test_files_context_numbers_lines_and_respects_budget(self, project):
        text, included, omitted = build_files_context(["src/a.py", "src/pkg/b.py"], max_chars=90)
        assert included == ["src/a.py"] and omitted == ["src/pkg/b.py"]
        assert '<arquivo caminho="src/a.py">\n1: def a():\n2:     return 1' in text


class TestCompletion:
    def test_commands(self):
        c = Completer(commands.command_names(), lambda: [])
        assert c.candidates("/re", "/re") == ["/rebuild", "/refresh", "/reset", "/review"]
        assert "/deep-review" in c.candidates("/d", "/d")

    def test_paths_after_review_and_mentions(self, project):
        c = Completer(commands.command_names(), lambda: [])
        assert c.candidates("/review src/", "src/") == ["src/a.py", "src/pkg/"]
        assert c.candidates("explique @src/p", "@src/p") == ["@src/pkg/"]
        assert c.candidates("@RE", "@RE") == ["@README.md"]

    def test_rule_subcommands_and_names(self):
        c = Completer(commands.command_names(), lambda: ["solid", "SOLID-SRP", "ddd"])
        assert c.candidates("/rule d", "d") == ["disable"]
        assert c.candidates("/rule disable so", "so") == ["SOLID-SRP", "solid"]
        assert c.candidates("/rule add x", "x") == []

    def test_hidden_and_ignored_entries(self, project):
        (project / ".env").write_text("x", encoding="utf-8")
        (project / "node_modules").mkdir()
        names = complete_path("")
        assert ".env" not in names and "node_modules/" not in names
        assert ".env" in complete_path(".e")

    def test_rule_completion_names(self, project):
        names = commands.rule_completion_names()
        assert "god_class" in names and "SOLID-DIP" in names


class TestContextWindow:
    @pytest.mark.parametrize("provider, model, expected", [
        ("openai", "gpt-4o-mini", 128_000),
        ("openai", "gpt-4.1-nano", 1_000_000),
        ("anthropic", "claude-sonnet-5-5", 200_000),
        ("gemini", "gemini-2.5-pro", 1_000_000),
        ("deepseek", "deepseek-chat", 128_000),
        ("openai", "modelo-desconhecido", None),
    ])
    def test_known_families(self, provider, model, expected):
        assert get_context_window({"provider": provider, "models": {provider: model}}) == expected

    def test_ollama_uses_num_ctx_and_override_wins(self):
        assert get_context_window({"provider": "ollama", "models": {"ollama": "x"}, "ollama_num_ctx": 4096}) == 4096
        config = {"provider": "openai", "models": {"openai": "custom"}, "context_windows": {"custom": 32000}}
        assert get_context_window(config) == 32000

    def test_cloud_warning(self, tmp_path, monkeypatch):
        from unittest.mock import MagicMock
        from goodfella.cli.app import warn_if_context_exceeded
        from goodfella.cli.ui import console
        from goodfella.core.config import DEFAULT_CONFIG, save_config
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        save_config({**DEFAULT_CONFIG, "provider": "anthropic"})
        with patch.object(console, "print") as mock_print:
            warn_if_context_exceeded([MagicMock(content="x" * 900_000)])
        assert "provedor deve recusar" in str(mock_print.call_args)
        with patch.object(console, "print") as mock_print:
            warn_if_context_exceeded([MagicMock(content="x" * 1000)])
        assert not mock_print.called

    @patch("goodfella.cli.commands.Confirm.ask", return_value=False)
    def test_deep_review_warns_when_project_exceeds_window(self, _confirm, project):
        from goodfella.cli.ui import console
        (project / "big.py").write_text("x = 1\n" * 30_000, encoding="utf-8")  # ~45k tokens > 8192
        with patch.object(console, "print") as mock_print:
            commands.handle_deep_review("/deep-review")
        assert "passa da janela de contexto" in " ".join(str(c.args[0]) for c in mock_print.call_args_list if c.args)
