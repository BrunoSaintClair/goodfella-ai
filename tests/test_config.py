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
        assert __version__ == "0.1.0"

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
