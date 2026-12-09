"""Contexto do chat (origem dos trechos, código x regras) e métricas de tokens da resposta."""

from pathlib import Path

import pytest

from goodfella.cli.app import format_completion_stats
from goodfella.core.config import DEFAULT_CONFIG, save_config
from goodfella.core.env import init_environment
from goodfella.knowledge.rules import sync_rules
from goodfella.rag.chunker import chunk_line_ranges, get_splitter_for_file, run_indexing_pipeline
from goodfella.rag.context import (
    CODE_RESULTS,
    SEARCH_WIDTH,
    format_fragment,
    retrieve_chat_context,
    select_fragments,
)
from goodfella.rag.db import get_client, get_collection


def _results(*items):
    """Resultado de busca no formato do banco: [(documento, metadados), ...] de uma consulta."""
    return {"documents": [[d for d, _ in items]], "metadatas": [[m for _, m in items]]}


CODE = lambda n: (f"código {n}", {"relative_path": f"f{n}.py", "start_line": n, "end_line": n + 9})  # noqa: E731
RULE = lambda name: (f"regra {name}", {"is_rule": True, "file_path": f"/x/{name}.md"})  # noqa: E731


class TestFragmentOrigin:
    """1.8: antes o modelo recebia código solto, sem saber de que arquivo vinha."""

    def test_code_fragment_has_file_and_lines(self):
        text = format_fragment("def f(): pass", {"relative_path": "src/a.py", "start_line": 10, "end_line": 24})
        assert text == '<trecho arquivo="src/a.py" linhas="10-24">\ndef f(): pass\n</trecho>'

    def test_rule_fragment_has_rule_name(self):
        text = format_fragment("SRP...", {"is_rule": True, "file_path": "/pkg/knowledge/anti_patterns/god_class.md"})
        assert text == '<regra nome="GOD CLASS">\nSRP...\n</regra>'

    def test_index_without_lines_still_shows_file(self):
        """Índices antigos (antes da reindexação) não têm as linhas."""
        assert format_fragment("x", {"relative_path": "a.py"}) == '<trecho arquivo="a.py">\nx\n</trecho>'
        assert format_fragment("x", {}) == "<trecho>\nx\n</trecho>"

    def test_attribute_values_are_escaped(self):
        assert 'arquivo="a&quot;b.py"' in format_fragment("x", {"relative_path": 'a"b.py'})

    def test_line_ranges_point_to_the_chunk(self):
        content = "\n".join(f"def func_{i}(value):\n    return value * {i}\n" for i in range(120))
        chunks = get_splitter_for_file(Path("a.py")).split_text(content)
        assert len(chunks) > 3  # com sobreposição entre trechos vizinhos
        lines = content.split("\n")
        previous_start = 0
        for chunk, (start, end) in zip(chunks, chunk_line_ranges(content, chunks)):
            assert chunk in "\n".join(lines[start - 1:end])
            assert start >= previous_start
            previous_start = start


class TestCodeAndRulesSeparated:
    """1.9: com n_results=3 sem filtro, regras podiam ocupar o lugar do código."""

    def test_keeps_code_slots_even_when_rules_rank_first(self):
        selected = select_fragments(_results(RULE("solid"), RULE("ddd"), CODE(1), CODE(2), CODE(3), CODE(4)))
        assert [m.get("relative_path") or m["file_path"] for _, m in selected] == [
            "f1.py", "f2.py", "f3.py", "/x/solid.md",
        ]

    def test_rule_only_when_among_closest_results(self):
        selected = select_fragments(_results(CODE(1), CODE(2)))
        assert all(not m.get("is_rule") for _, m in selected)

    def test_handles_missing_metadata(self):
        assert select_fragments({"documents": [["a", "b"]]}) == [("a", {}), ("b", {})]
        assert select_fragments({"documents": [[]]}) == []

    def test_real_search_returns_code_with_origin_and_a_relevant_rule(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        init_environment()
        sync_rules(tmp_path)
        (tmp_path / "billing.py").write_text(
            "\n" * 30 + "def calculate_invoice_total(items, tax):\n    return sum(items) * (1 + tax)\n",
            encoding="utf-8",
        )
        run_indexing_pipeline(tmp_path)

        context = retrieve_chat_context(get_collection(get_client()), "calculate invoice total tax")

        assert '<trecho arquivo="billing.py" linhas="31-32">' in context
        assert context.count("<trecho") <= CODE_RESULTS
        assert context.count("<regra") <= 1

    def test_search_width_leaves_room_to_separate(self):
        assert SEARCH_WIDTH > CODE_RESULTS + 1


class TestCompletionStats:
    """1.7: antes "~N tokens" contava pedaços do stream, que cada provedor agrupa de um jeito."""

    def test_uses_provider_usage(self):
        line = format_completion_stats(5.0, 1.0, {"input_tokens": 1200, "output_tokens": 400, "total_tokens": 1600})
        assert line == "✓ Concluído em 5.0s (Preparo: 1.0s) | 1200 tokens de entrada · 400 de saída | Vel: 100.0 t/s"

    def test_without_usage_shows_only_times(self):
        """Sem o uso informado, nenhum número inventado."""
        assert format_completion_stats(2.0, 0.5, None) == "✓ Concluído em 2.0s (Preparo: 0.5s)"
        assert format_completion_stats(2.0, 0.5, {"input_tokens": 10, "output_tokens": 0}) == "✓ Concluído em 2.0s (Preparo: 0.5s)"

    @pytest.mark.parametrize("provider", ["openai", "deepseek"])
    def test_openai_compatible_providers_request_usage_in_stream(self, provider):
        """Sem stream_usage, a OpenAI não manda o uso em respostas por stream."""
        pytest.importorskip("langchain_openai")
        from goodfella.llm.factory import get_llm

        save_config({**DEFAULT_CONFIG, "provider": provider, "api_keys": {provider: "sk-test"}})
        assert get_llm().stream_usage is True
