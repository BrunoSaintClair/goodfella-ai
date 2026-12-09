"""Fluxo do REPL: review sem histórico (1.5), Markdown (1.6), --version (1.3), indexação em 2º plano (3.7),
menções @ (3.4), idioma (3.8), /setup com lista de modelos (1.2) e progresso do download do modelo."""

import io
import json
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from goodfella.cli import app, commands
from goodfella.cli.indexing import IndexingJob
from goodfella.cli.ui import console
from goodfella.core.config import DEFAULT_CONFIG, load_config, save_config
from goodfella.core.env import GOODFELLA_DIR, init_environment
from goodfella.core.project_config import save_project_config
from goodfella.llm import models
from goodfella.llm.memory import load_history, save_message
from goodfella.rag.sync import WorkspaceTooLargeError

REVIEW = (
    "## Veredito\nO serviço mistura persistência com regra de negócio.\n\n"
    "## Problemas\n\n"
    "### ALTA Conexão criada no construtor\n"
    "- **Arquivo:** src/svc.py:L3-L5\n"
    "- **Regra Violada:** COUPLING-CONCRETE\n"
    "- **Problema:** texto longo\n"
    "- **Correção:** injetar\n\n"
    "### BAIXA Nome genérico\n"
    "- **Arquivo:** src/svc.py:L1\n"
    "- **Regra Violada:** DDD-LANG\n"
    "- **Problema:** x\n"
    "- **Correção:** y\n"
)


def _chunk(text: str) -> MagicMock:
    chunk = MagicMock()
    chunk.content = text
    chunk.usage_metadata = None
    return chunk


@pytest.fixture
def repl(tmp_path: Path, monkeypatch):
    """REPL com sincronização e RAG desligados; devolve uma função que roda as entradas."""
    monkeypatch.chdir(tmp_path)
    init_environment()
    llm = MagicMock()
    patches = [
        patch("goodfella.cli.app.sync_rules"),
        patch("goodfella.cli.app.run_indexing_pipeline", return_value=0),
        patch("goodfella.cli.app.get_llm", return_value=llm),
        patch("goodfella.cli.app.retrieve_chat_context", return_value=""),
    ]
    for p in patches:
        p.start()

    def run(*inputs: str, responses=None):
        responses = list(responses or [])
        llm.stream.side_effect = lambda messages: iter([_chunk(responses.pop(0) if responses else "ok")])
        with patch.object(console, "input", side_effect=[*inputs, "/exit"]):
            app.main()
        return llm

    yield run
    for p in patches:
        p.stop()


class TestReviewHistory:
    def test_summary_parses_verdict_and_problems(self):
        summary = app.summarize_review("/review src/svc.py", REVIEW)
        assert summary.splitlines() == [
            "[Review de src/svc.py]",
            "Veredito: O serviço mistura persistência com regra de negócio.",
            "Problemas apontados:",
            "1. [ALTA] Conexão criada no construtor (src/svc.py:L3-L5, COUPLING-CONCRETE)",
            "2. [BAIXA] Nome genérico (src/svc.py:L1, DDD-LANG)",
        ]
        assert "texto longo" not in summary

    def test_summary_without_problems_and_fallback(self):
        ok = app.summarize_review("/deep-review", "## Veredito\nTudo certo.\n\n## Problemas\nNenhum problema estrutural encontrado")
        assert ok.splitlines() == ["[Review de todo o projeto]", "Veredito: Tudo certo.", "Nenhum problema apontado."]
        free = app.summarize_review("/review a.py", "resposta fora do formato " * 200)
        assert free.startswith("[Review de a.py]\nresposta fora") and free.endswith("…")
        assert len(free) < 1600

    def test_review_ignores_history_and_saves_summary(self, repl, tmp_path):
        save_message("user", "pergunta antiga")
        save_message("ai", "resposta antiga")
        with patch("goodfella.cli.app.handle_review", return_value=("/review src/svc.py", "PROMPT DE REVIEW")):
            llm = repl("/review src/svc.py", responses=[REVIEW])

        messages = llm.stream.call_args[0][0]
        assert [type(m) for m in messages] == [SystemMessage, HumanMessage]  # sem o histórico
        data = json.loads((tmp_path / GOODFELLA_DIR / "chat_history.json").read_text(encoding="utf-8"))
        assert data[-2] == {"role": "user", "content": "/review src/svc.py"}
        assert data[-1]["content"].startswith("[Review de src/svc.py]")
        assert "texto longo" not in data[-1]["content"]

    def test_chat_after_review_sees_reviewed_code(self, repl, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "svc.py").write_text("class Svc:\n    pass\n", encoding="utf-8")
        with patch("goodfella.cli.app.handle_review", return_value=("/review src/svc.py", "PROMPT")):
            llm = repl("/review src/svc.py", "como ficaria a correção?", responses=[REVIEW, "assim"])
        chat_messages = llm.stream.call_args_list[1][0][0]
        system = chat_messages[0].content
        assert '<arquivo caminho="src/svc.py">\n1: class Svc:' in system
        assert isinstance(chat_messages[1], HumanMessage) and chat_messages[1].content == "/review src/svc.py"
        assert isinstance(chat_messages[2], AIMessage) and chat_messages[2].content.startswith("[Review de")

    def test_reset_forgets_reviewed_files(self, repl, tmp_path):
        (tmp_path / "svc.py").write_text("class Svc: pass\n", encoding="utf-8")
        with patch("goodfella.cli.app.handle_review", return_value=("/review svc.py", "PROMPT")):
            llm = repl("/review svc.py", "/reset", "oi", responses=[REVIEW, "ok"])
        assert "ARQUIVOS EM FOCO" not in llm.stream.call_args_list[1][0][0][0].content


class TestChatPrompt:
    def test_mentions_are_included_and_missing_reported(self, repl, tmp_path):
        (tmp_path / "app.py").write_text("print('oi')\n", encoding="utf-8")
        with patch.object(console, "print") as mock_print:
            llm = repl("explique @app.py e @sumiu.py")
        system = llm.stream.call_args[0][0][0].content
        assert '<arquivo caminho="app.py">\n1: print(\'oi\')' in system
        printed = " ".join(str(c.args[0]) for c in mock_print.call_args_list if c.args)
        assert "@sumiu.py não encontrado" in printed
        assert load_history()[0].content == "explique @app.py e @sumiu.py"  # o histórico guarda só a pergunta

    def test_language_comes_from_config(self, repl):
        save_project_config({"language": "English"})
        llm = repl("oi")
        assert "Responda em English, de forma direta." in llm.stream.call_args[0][0][0].content

    def test_default_prompt_unchanged(self):
        assert app.build_chat_system_prompt("português") == (
            "Você é o Goodfella, um AI Pair Programmer local-first.\nResponda em português, de forma direta."
        )


class TestMarkdownRendering:
    def test_terminal_prints_rendered_markdown(self):
        rec = console.__class__(record=True, force_terminal=True, width=80, file=io.StringIO())
        with patch.object(app, "console", rec):
            with app._StreamRenderer() as renderer:
                renderer.feed("## Veredito\n")
                renderer.feed("Tudo **ok**.")
        out = rec.export_text()
        assert "Veredito" in out and "## Veredito" not in out  # título renderizado, não o Markdown cru
        assert "Tudo ok." in out

    def test_non_terminal_prints_raw(self, capsys):
        with app._StreamRenderer() as renderer:
            renderer.feed("## cru")
        assert capsys.readouterr().out == "## cru"


class TestCommandLine:
    def test_version(self, capsys):
        with pytest.raises(SystemExit) as exc:
            app.cli(["--version"])
        assert exc.value.code == 0
        assert capsys.readouterr().out.startswith("goodfella ")

    def test_help_does_not_open_repl(self, capsys):
        with patch("goodfella.cli.app.main") as mock_main, pytest.raises(SystemExit):
            app.cli(["--help"])
        mock_main.assert_not_called()
        assert "/help" in capsys.readouterr().out

    def test_no_args_opens_repl(self):
        with patch("goodfella.cli.app.main") as mock_main:
            app.cli([])
        mock_main.assert_called_once()

    def test_entry_point(self):
        import tomllib
        pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
        scripts = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["scripts"]
        assert scripts["goodfella"] == "goodfella.cli.app:cli"


class TestIndexingJob:
    def test_rules_ready_before_code_indexing_finishes(self, tmp_path):
        release = threading.Event()
        job = IndexingJob(tmp_path, lambda ws: None, lambda ws: release.wait(5) and 3).start()
        assert job.rules_ready.wait(2)
        assert job.running and "código" in job.status_text()
        release.set()
        assert job.wait(2)
        assert job.files_indexed == 3
        assert job.take_report() == ("info", "✓ Índice atualizado: 3 arquivo(s) (re)indexado(s).")
        assert job.take_report() is None  # uma vez só

    @pytest.mark.parametrize("error, level, text", [
        (WorkspaceTooLargeError(10, 5), "warning", "Indexação ignorada"),
        (KeyboardInterrupt(), "warning", "Sincronização interrompida"),
        (RuntimeError("embeddings [off]"), "warning", "embeddings \\[off]"),
    ])
    def test_failures_become_reports(self, tmp_path, error, level, text):
        def boom(ws):
            raise error
        job = IndexingJob(tmp_path, boom, lambda ws: 0).start()
        job.wait(2)
        assert job.rules_ready.is_set()  # quem espera as regras não fica preso
        report = job.take_report()
        assert report[0] == level and text in report[1]

    def test_nothing_to_report_when_index_is_current(self, tmp_path):
        job = IndexingJob(tmp_path, lambda ws: None, lambda ws: 0).start()
        job.wait(2)
        assert job.take_report() is None

    def test_repl_receives_workspace_and_refresh_waits(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        started = threading.Event()
        release = threading.Event()

        def slow_index(ws):
            started.set()
            release.wait(5)
            return 0

        order = []
        inputs = iter(["/refresh", "/exit"])

        def fake_input(*_):
            value = next(inputs)
            if value == "/refresh":
                started.wait(2)  # a indexação está em andamento
                threading.Timer(0.2, release.set).start()  # e termina logo depois do comando
            return value

        with patch("goodfella.cli.app.sync_rules") as mock_sync, \
                patch("goodfella.cli.app.run_indexing_pipeline", side_effect=slow_index), \
                patch("goodfella.cli.app.get_llm"), \
                patch("goodfella.cli.app.handle_refresh", side_effect=lambda: order.append("refresh")), \
                patch.object(console, "input", side_effect=fake_input):
            app.main()
        mock_sync.assert_called_once_with(tmp_path.absolute())
        assert release.is_set() and order == ["refresh"]  # o /refresh esperou a indexação

    def test_ensure_embedding_model_downloads_once_with_progress(self, tmp_path):
        fake = MagicMock()
        fake.is_downloaded.return_value = False
        fake.download.side_effect = lambda cb: (cb("model.onnx", 50, 100), cb("model.onnx", 100, 100))
        with patch("goodfella.rag.db.get_embedding_function", return_value=None), \
                patch("goodfella.rag.embeddings.get_default_embedding_function", return_value=fake):
            app.ensure_embedding_model()
            fake.download.assert_called_once()
            fake.is_downloaded.return_value = True
            app.ensure_embedding_model()
            fake.download.assert_called_once()


class TestEmbeddingDownloadProgress:
    def test_progress_callback_receives_bytes(self, tmp_path):
        import hashlib
        from goodfella.rag import embeddings

        payload = b"x" * (3 << 20)
        response = MagicMock()
        response.__enter__.return_value = response
        response.headers = {"Content-Length": str(len(payload))}
        stream = io.BytesIO(payload)
        response.read.side_effect = stream.read
        files = {"model.onnx": ("onnx/model.onnx", hashlib.sha256(payload).hexdigest())}
        calls = []
        with patch.object(embeddings, "MODEL_FILES", files), \
                patch("urllib.request.urlopen", return_value=response):
            fn = embeddings.DefaultEmbeddingFunction(cache_dir=tmp_path)
            assert not fn.is_downloaded()
            fn.download(lambda name, done, total: calls.append((name, done, total)))
            assert fn.is_downloaded()
        assert calls[-1] == ("model.onnx", len(payload), len(payload))
        assert len(calls) == 3


class TestModelListing:
    def test_ollama_lists_installed(self):
        response = MagicMock()
        response.models = [MagicMock(model="qwen2.5-coder:7b"), MagicMock(model="llama3:latest")]
        with patch("ollama.Client") as client:
            client.return_value.list.return_value = response
            assert models.list_provider_models("ollama") == ["llama3:latest", "qwen2.5-coder:7b"]

    def test_failures_return_none(self):
        with patch("ollama.Client", side_effect=ConnectionError("off")):
            assert models.list_provider_models("ollama") is None
        assert models.list_provider_models("openai", "") is None
        with patch.dict(models._LISTERS, {"openai": MagicMock(side_effect=RuntimeError("401"))}):
            assert models.list_provider_models("openai", "sk-x") is None

    def test_openai_keeps_only_chat_models(self):
        with patch("openai.OpenAI") as client:
            client.return_value.models.list.return_value = [
                MagicMock(id=i) for i in ("gpt-4o", "gpt-4o-audio-preview", "text-embedding-3-small", "o3-mini", "dall-e-3", "tts-1")
            ]
            assert models.list_provider_models("openai", "sk-x") == ["o3-mini", "gpt-4o"]

    def test_ollama_name_matching(self):
        assert models.is_ollama_model_installed("llama3", ["llama3:latest"])
        assert not models.is_ollama_model_installed("llama3:8b", ["llama3:latest"])


class TestSetupFlow:
    def _select(self, *answers):
        answers = list(answers)

        def factory(*args, **kwargs):
            asker = MagicMock()
            asker.ask.return_value = answers.pop(0)
            factory.calls.append(kwargs.get("choices"))
            return asker
        factory.calls = []
        return factory

    def test_ollama_model_picked_from_list(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        select = self._select("ollama", "llama3:latest")
        with patch("goodfella.cli.commands.questionary.select", side_effect=select), \
                patch("goodfella.cli.commands.list_provider_models", return_value=["llama3:latest"]), \
                patch("goodfella.cli.commands.Prompt.ask", return_value="English"):
            commands.handle_setup()
        config = load_config()
        assert config["models"]["ollama"] == "llama3:latest"
        assert config["language"] == "English"
        assert "Baixar um modelo novo (ollama pull)" in select.calls[1]

    def test_cloud_asks_key_before_listing(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        seen = {}

        def listing(provider, key):
            seen["key"] = key
            return ["claude-opus-5-5", "claude-sonnet-5-5"]

        with patch("goodfella.cli.commands.questionary.select", side_effect=self._select("anthropic", "claude-opus-5-5")), \
                patch("goodfella.cli.commands.is_provider_installed", return_value=True), \
                patch("goodfella.cli.commands.list_provider_models", side_effect=listing), \
                patch("goodfella.cli.commands.Prompt.ask", side_effect=["sk-ant-123", "português"]):
            commands.handle_setup()
        assert seen["key"] == "sk-ant-123"
        assert load_config()["models"]["anthropic"] == "claude-opus-5-5"

    def test_unlisted_ollama_model_offers_pull(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        with patch("goodfella.cli.commands.questionary.select", side_effect=self._select("ollama", "Outro (digitar o nome)")), \
                patch("goodfella.cli.commands.list_provider_models", return_value=["llama3:latest"]), \
                patch("goodfella.cli.commands.Prompt.ask", side_effect=["qwen2.5-coder:7b", "português"]), \
                patch("goodfella.cli.commands.Confirm.ask", return_value=True), \
                patch("goodfella.cli.commands.pull_ollama_model") as mock_pull:
            commands.handle_setup()
        assert mock_pull.call_args[0][0] == "qwen2.5-coder:7b"
        assert load_config()["models"]["ollama"] == "qwen2.5-coder:7b"

    def test_list_unavailable_falls_back_to_typing(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        with patch("goodfella.cli.commands.questionary.select", side_effect=self._select("ollama")), \
                patch("goodfella.cli.commands.list_provider_models", return_value=None), \
                patch("goodfella.cli.commands.Prompt.ask", side_effect=["meu-modelo", "português"]), \
                patch("goodfella.cli.commands.pull_ollama_model") as mock_pull:
            commands.handle_setup()
        mock_pull.assert_not_called()  # sem a lista, não dá para saber se falta instalar
        assert load_config()["models"]["ollama"] == "meu-modelo"
