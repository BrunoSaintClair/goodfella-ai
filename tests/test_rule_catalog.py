"""Regras com seções e IDs (2.1–2.3), busca por seção no /review (1.1) e regras por projeto (3.3)."""

import re
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from goodfella.cli import commands
from goodfella.cli.ui import console
from goodfella.core.env import GOODFELLA_DIR, init_environment
from goodfella.core.project_config import (
    dump_toml,
    get_disabled_rules,
    get_project_config_path,
    get_response_language,
    load_project_config,
    save_project_config,
    set_rule_disabled,
)
from goodfella.core.config import DEFAULT_CONFIG, save_config
from goodfella.knowledge.rules import (
    find_rules,
    list_active_rules,
    list_rule_files,
    parse_rule_text,
    select_rule_sections,
    sync_rules,
)
from goodfella.rag.db import get_client, get_collection

KNOWLEDGE_DIR = Path(__file__).resolve().parents[1] / "src" / "goodfella" / "knowledge"
BUILTIN_FILES = sorted(KNOWLEDGE_DIR.glob("**/*.md"))


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.chdir(tmp_path)
    init_environment()
    return tmp_path


def _printed(mock_print) -> str:
    return " ".join(str(c.args[0]) for c in mock_print.call_args_list if c.args)


class TestBuiltinRuleFormat:
    """Toda regra embutida diz a que se aplica, e cada seção tem ID, gravidade e exceções."""

    @pytest.mark.parametrize("path", BUILTIN_FILES, ids=lambda p: p.stem)
    def test_preamble_states_scope(self, path: Path):
        preamble, sections = parse_rule_text(path.read_text(encoding="utf-8"))
        assert "**Aplica-se a:**" in preamble
        assert "**Não se aplica a:**" in preamble
        assert sections

    @pytest.mark.parametrize("path", BUILTIN_FILES, ids=lambda p: p.stem)
    def test_every_section_is_checkable(self, path: Path):
        _, sections = parse_rule_text(path.read_text(encoding="utf-8"))
        for section in sections:
            assert re.fullmatch(r"[A-Z]+(-[A-Z]+)+", section.id), section.heading
            assert re.search(r"\*\*Gravidade padrão:\*\* (ALTA|MÉDIA|BAIXA)", section.text), section.id
            assert "**Não é violação:**" in section.text, section.id
            assert "**Correção:**" in section.text, section.id

    def test_section_ids_are_unique(self):
        ids = [s.id for p in BUILTIN_FILES for s in parse_rule_text(p.read_text(encoding="utf-8"))[1]]
        assert len(ids) == len(set(ids))

    def test_god_class_does_not_condemn_adapter_names(self):
        """Antes: god_class.md chamava Controller/Handler de suspeitos; hexagonal.md os lista como adapters."""
        god = (KNOWLEDGE_DIR / "anti_patterns" / "god_class.md").read_text(encoding="utf-8")
        generic_names = re.search(r"Nome genérico[^\n]*", god).group(0)
        assert "Controller" not in generic_names and "Handler" not in generic_names
        assert "handler de CLI" in (KNOWLEDGE_DIR / "rules" / "hexagonal.md").read_text(encoding="utf-8")

    def test_coupling_no_longer_praises_primitives(self):
        """Antes: tight_coupling.md elogiava compartilhar 'dados primitivos', contra o DDD."""
        text = (KNOWLEDGE_DIR / "anti_patterns" / "tight_coupling.md").read_text(encoding="utf-8")
        assert "primitivos" not in text
        assert "Message Coupling" not in text

    def test_clean_architecture_allows_skipping_layers(self):
        text = (KNOWLEDGE_DIR / "rules" / "clean_architecture.md").read_text(encoding="utf-8")
        assert "imediatamente interna" not in text
        assert "**qualquer** camada mais interna" in text

    def test_lsp_does_not_flag_abstract_bases_or_input_validation(self):
        text = (KNOWLEDGE_DIR / "rules" / "solid.md").read_text(encoding="utf-8")
        lsp = text[text.index("## SOLID-LSP"):text.index("## SOLID-ISP")]
        exceptions = lsp[lsp.index("**Não é violação:**"):]
        assert "NotImplementedError" in exceptions
        assert "isinstance" in exceptions


class TestParseRuleText:
    def test_headings_inside_code_fences_are_not_sections(self):
        text = "# T\nintro\n\n## A-B · Um\n```md\n## não é seção\n```\n## C-D · Dois\nfim\n"
        preamble, sections = parse_rule_text(text)
        assert preamble == "# T\nintro"
        assert [s.id for s in sections] == ["A-B", "C-D"]
        assert "## não é seção" in sections[0].text

    def test_free_text_rule_without_sections(self):
        preamble, sections = parse_rule_text("# Minha regra\nUse tipagem.\n")
        assert preamble == "# Minha regra\nUse tipagem."
        assert sections == []

    def test_heading_without_id(self):
        _, sections = parse_rule_text("# T\n## Seção livre\ntexto\n")
        assert sections[0].id == ""
        assert sections[0].heading == "Seção livre"


class TestSyncRulesSections:
    def test_chunks_record_their_section(self, project):
        sync_rules(project)
        metas = get_collection(get_client()).get(where={"is_rule": True})["metadatas"]
        sections = {m["section"] for m in metas}
        assert any(s.startswith("SOLID-SRP ·") for s in sections)
        assert any(s.startswith("GOD-CLASS ·") for s in sections)

    def test_disabled_rule_and_section_leave_the_index(self, project):
        sync_rules(project)
        set_rule_disabled("ddd", True)
        set_rule_disabled("SOLID-OCP", True)
        sync_rules(project)
        metas = get_collection(get_client()).get(where={"is_rule": True})["metadatas"]
        assert not any(Path(m["file_path"]).stem == "ddd" for m in metas)
        assert not any(m["section"].startswith("SOLID-OCP") for m in metas)
        assert any(m["section"].startswith("SOLID-SRP") for m in metas)


class TestSelectRuleSections:
    def test_groups_by_file_in_relevance_order(self):
        metas = [
            {"file_path": "/r/solid.md", "section": "SOLID-SRP · x"},
            {"file_path": "/r/god.md", "section": "GOD-CLASS · y"},
            {"file_path": "/r/solid.md", "section": "SOLID-DIP · z"},
            {"file_path": "/r/solid.md", "section": ""},  # preâmbulo
        ]
        selected = select_rule_sections(metas)
        assert list(selected) == ["/r/solid.md", "/r/god.md"]
        assert selected["/r/solid.md"] == {"SOLID-SRP · x", "SOLID-DIP · z"}

    def test_old_index_without_section_means_whole_file(self):
        selected = select_rule_sections([{"file_path": "/r/a.md"}, {"file_path": "/r/a.md", "section": "X-Y · s"}])
        assert selected["/r/a.md"] is None


class TestReviewSendsOnlyRetrievedSections:
    def _review(self, project, sections):
        (project / "app.py").write_text("class App:\n    pass\n", encoding="utf-8")
        solid = str((KNOWLEDGE_DIR / "rules" / "solid.md").absolute())
        metas = [{"file_path": solid, "section": s, "is_rule": True} for s in sections]
        with patch("goodfella.cli.commands.get_collection") as get_col:
            get_col.return_value.query.return_value = {"metadatas": [metas]}
            return commands.handle_review("/review app.py")[1]

    def test_only_matched_sections_plus_preamble(self, project):
        heading = next(s.heading for s in parse_rule_text((KNOWLEDGE_DIR / "rules" / "solid.md").read_text("utf-8"))[1] if s.id == "SOLID-SRP")
        prompt = self._review(project, [heading])
        assert "=== REGRA: SOLID ===" in prompt
        assert "**Aplica-se a:**" in prompt  # o preâmbulo vai junto: diz quando a regra vale
        assert "## SOLID-SRP" in prompt
        assert "## SOLID-LSP" not in prompt and "## SOLID-DIP" not in prompt

    def test_preamble_only_match_is_dropped(self, project):
        prompt = self._review(project, [""])
        assert "=== REGRA: SOLID ===" not in prompt
        assert "Nenhuma regra disponível." in prompt

    def test_disabled_section_is_not_sent(self, project):
        set_rule_disabled("SOLID-SRP", True)
        heading = next(s.heading for s in parse_rule_text((KNOWLEDGE_DIR / "rules" / "solid.md").read_text("utf-8"))[1] if s.id == "SOLID-SRP")
        prompt = self._review(project, [heading])
        assert "## SOLID-SRP" not in prompt

    def test_real_index_end_to_end(self, project):
        sync_rules(project)
        (project / "repo.py").write_text(
            "class OrderService:\n    def __init__(self):\n        self.repo = PostgresOrderRepository()\n",
            encoding="utf-8",
        )
        prompt = commands.handle_review("/review repo.py")[1]
        rules_part = prompt[prompt.index("REGRAS DO PROJETO"):prompt.index("CÓDIGO PARA ANÁLISE")]
        whole_files = sum(len(p.read_text(encoding="utf-8")) for p in BUILTIN_FILES)
        assert "=== REGRA:" in rules_part
        assert len(rules_part) < whole_files  # seções, não todos os arquivos inteiros


class TestDeepReviewRespectsDisabledRules:
    @patch("goodfella.cli.commands.Confirm.ask", return_value=True)
    def test_disabled_rules_are_left_out(self, _confirm, project):
        (project / "main.py").write_text("x = 1\n", encoding="utf-8")
        set_rule_disabled("hexagonal", True)
        set_rule_disabled("SOLID-ISP", True)
        prompt = commands.handle_deep_review("/deep-review")[1]
        assert "=== REGRA: SOLID ===" in prompt
        assert "=== REGRA: HEXAGONAL ===" not in prompt
        assert "## SOLID-ISP" not in prompt


class TestProjectConfig:
    def test_missing_or_invalid_file_is_empty(self, project):
        assert load_project_config() == {}
        get_project_config_path().write_text("isto = = não é toml", encoding="utf-8")
        assert load_project_config() == {}

    def test_roundtrip_keeps_other_keys(self, project):
        save_project_config({"language": 'in "quotes"', "extra": 3, "rules": {"disabled": ["ddd"], "flag": True}})
        assert load_project_config() == {"language": 'in "quotes"', "extra": 3, "rules": {"disabled": ["ddd"], "flag": True}}
        set_rule_disabled("SOLID-OCP", True)
        data = load_project_config()
        assert data["extra"] == 3 and data["rules"]["flag"] is True
        assert get_disabled_rules() == {"ddd", "solid-ocp"}

    def test_toggle_is_case_insensitive_and_idempotent(self, project):
        assert set_rule_disabled("DDD", True) is True
        assert set_rule_disabled("ddd", True) is False
        assert set_rule_disabled("Ddd", False) is True
        assert get_disabled_rules() == set()

    def test_dump_toml_tables_come_last(self):
        text = dump_toml({"rules": {"disabled": []}, "language": "pt"})
        assert text.index("language") < text.index("[rules]")

    def test_language_precedence(self, project):
        assert get_response_language() == "português"
        save_config({**DEFAULT_CONFIG, "language": "English"})
        assert get_response_language() == "English"
        save_project_config({"language": "español"})
        assert get_response_language() == "español"
        save_project_config({"language": "  "})
        assert get_response_language() == "English"


class TestRuleCommands:
    def test_list_shows_status_and_ids(self, project):
        set_rule_disabled("ddd", True)
        set_rule_disabled("SOLID-OCP", True)
        rec = console.__class__(record=True, width=200, theme=None)
        with patch.object(commands, "console", rec):
            commands.handle_rule("/rule list")
        out = rec.export_text()
        assert "solid" in out and "SOLID-SRP" in out
        ddd_line = next(line for line in out.splitlines() if " ddd " in f" {line} ")
        assert "desativada" in ddd_line

    def test_disable_and_enable_by_name_and_id(self, project):
        with patch.object(console, "print") as mock_print:
            commands.handle_rule("/rule disable solid-ocp")
        assert get_disabled_rules() == {"solid-ocp"}
        assert "SOLID-OCP desativada" in _printed(mock_print)
        commands.handle_rule("/rule enable SOLID-OCP")
        assert get_disabled_rules() == set()

    def test_disable_unknown_rule(self, project):
        with patch.object(console, "print") as mock_print:
            commands.handle_rule("/rule disable nao-existe")
        assert "Nenhuma regra ou seção" in _printed(mock_print)
        assert not get_project_config_path().exists()

    def test_builtin_rule_cannot_be_removed(self, project):
        with patch.object(console, "print") as mock_print:
            commands.handle_rule("/rule remove solid")
        assert "embutida" in _printed(mock_print)
        assert (KNOWLEDGE_DIR / "rules" / "solid.md").exists()

    @patch("goodfella.cli.commands.Confirm.ask", return_value=True)
    def test_remove_local_rule(self, _confirm, project):
        rule = project / GOODFELLA_DIR / "rules" / "minha.md"
        rule.parent.mkdir(parents=True, exist_ok=True)
        rule.write_text("# Minha\nUse tipos.\n", encoding="utf-8")
        sync_rules(project)
        commands.handle_rule("/rule remove minha")
        assert not rule.exists()
        metas = get_collection(get_client()).get(where={"is_rule": True})["metadatas"]
        assert not any("minha.md" in m["file_path"] for m in metas)

    def test_usage_for_unknown_subcommand(self, project):
        with patch.object(console, "print") as mock_print:
            commands.handle_rule("/rule")
        assert "Uso: /rule add" in _printed(mock_print)

    def test_find_rules(self, project):
        files, sections = find_rules("god_class.md")
        assert [f.name for f in files] == ["god_class"]
        files, sections = find_rules("solid-dip")
        assert files == [] and [s.id for s in sections] == ["SOLID-DIP"]

    def test_active_rules_skip_disabled(self, project):
        set_rule_disabled("anemic_domain", True)
        names = {r.name for r in list_active_rules()}
        assert "anemic_domain" not in names and "solid" in names
        assert "anemic_domain" in {r.name for r in list_rule_files()}
