"""Testes de configuração do ambiente Goodfella."""

from goodfella import __version__
from goodfella.core.constants import (
    APP_NAME,
    DEFAULT_CHUNK_SIZE,
    DEFAULT_OLLAMA_MODEL,
    GOODFELLA_DIR,
    IGNORED_DIRS,
    SUPPORTED_EXTENSIONS,
)
from unittest.mock import patch


class TestPackageSetup:
    """Verifica que o pacote foi instalado corretamente."""

    def test_version_is_set(self):
        import tomllib
        from pathlib import Path
        pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
        expected = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
        assert __version__ == expected

    def test_version_is_semver(self):
        parts = __version__.split(".")
        assert len(parts) == 3
        assert all(part.isdigit() for part in parts)


class TestConstants:
    """Verifica que as constantes core estão definidas."""

    def test_app_name(self):
        assert APP_NAME == "Goodfella"

    def test_goodfella_dir(self):
        assert GOODFELLA_DIR == ".goodfella"

    def test_ignored_dirs_contains_essentials(self):
        essentials = {"node_modules", ".venv", "__pycache__", ".git", ".goodfella"}
        assert essentials.issubset(IGNORED_DIRS)

    def test_supported_extensions_contains_python(self):
        assert ".py" in SUPPORTED_EXTENSIONS

    def test_supported_extensions_contains_js(self):
        assert ".js" in SUPPORTED_EXTENSIONS

    def test_chunk_size_is_reasonable(self):
        assert 500 <= DEFAULT_CHUNK_SIZE <= 5000

    def test_default_model_is_set(self):
        assert DEFAULT_OLLAMA_MODEL is not None
        assert len(DEFAULT_OLLAMA_MODEL) > 0


class TestEntryPoint:
    """Verifica que o entry point existe e é chamável."""

    def test_main_is_callable(self):
        from goodfella.cli.app import main
        assert callable(main)

    @patch('goodfella.cli.app.console.input', return_value='/exit')
    @patch('goodfella.cli.app.init_environment')
    @patch('goodfella.cli.app.sync_rules')
    @patch('goodfella.cli.app.run_indexing_pipeline')
    @patch('goodfella.cli.app.get_llm')
    def test_main_returns_none(self, mock_llm, mock_index, mock_sync, mock_init, mock_input):
        from goodfella.cli.app import main
        result = main()
        assert result is None


class TestGlobalRulesDir:
    """Regressão: regras globais não podem colidir com o arquivo ~/.goodfella_config."""

    def test_global_rules_dir_is_not_inside_config_file(self, tmp_path, monkeypatch):
        from goodfella.core.config import get_config_path, get_global_rules_dir, save_config, DEFAULT_CONFIG

        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        save_config(DEFAULT_CONFIG)

        rules_dir = get_global_rules_dir()
        assert get_config_path() not in rules_dir.parents
        rules_dir.mkdir(parents=True, exist_ok=True)
        assert rules_dir.is_dir()


class TestOllamaContextWindow:
    """Regressão: o Ollama deve receber num_ctx explícito."""

    def test_ollama_receives_default_num_ctx(self, tmp_path, monkeypatch):
        from goodfella.llm.factory import get_llm
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        llm = get_llm()
        assert llm.num_ctx == 8192

    def test_ollama_uses_configured_num_ctx(self, tmp_path, monkeypatch):
        from goodfella.llm.factory import get_llm
        from goodfella.core.config import save_config, DEFAULT_CONFIG
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        save_config({**DEFAULT_CONFIG, "ollama_num_ctx": 16384})
        assert get_llm().num_ctx == 16384

    def test_warns_when_prompt_exceeds_context(self, tmp_path, monkeypatch):
        from unittest.mock import MagicMock
        from goodfella.cli.app import warn_if_context_exceeded
        from goodfella.cli.ui import console
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        msg = MagicMock(content="x" * 100_000)
        with patch.object(console, "print") as mock_print:
            warn_if_context_exceeded([msg])
        assert mock_print.called
        with patch.object(console, "print") as mock_print:
            warn_if_context_exceeded([MagicMock(content="curto")])
        assert not mock_print.called


class TestDefaultModels:
    def test_no_discontinued_default_models(self):
        from goodfella.core.config import DEFAULT_CONFIG
        models = DEFAULT_CONFIG["models"]
        assert models["gemini"] == "gemini-2.5-pro"
        assert models["anthropic"] == "claude-sonnet-5-5"
        assert models["deepseek"] == "deepseek-chat"


class TestApiKeySecurity:
    def test_config_file_is_owner_only(self, tmp_path, monkeypatch):
        import os, stat
        from goodfella.core.config import save_config, get_config_path, DEFAULT_CONFIG
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        get_config_path().write_text("{}")
        os.chmod(get_config_path(), 0o644)
        save_config({**DEFAULT_CONFIG, "api_keys": {"openai": "sk-secret"}})
        assert stat.S_IMODE(get_config_path().stat().st_mode) == 0o600

    def test_env_var_overrides_file(self, monkeypatch):
        from goodfella.core.config import get_api_key
        cfg = {"api_keys": {"openai": "from-file"}}
        assert get_api_key(cfg, "openai") == "from-file"
        monkeypatch.setenv("OPENAI_API_KEY", "from-env")
        assert get_api_key(cfg, "openai") == "from-env"

    def test_factory_uses_env_key(self, tmp_path, monkeypatch):
        from goodfella.core.config import save_config, DEFAULT_CONFIG
        from goodfella.llm.factory import get_llm
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        save_config({**DEFAULT_CONFIG, "provider": "openai"})
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        import pytest
        with pytest.raises(ValueError):
            get_llm()
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        assert get_llm() is not None
