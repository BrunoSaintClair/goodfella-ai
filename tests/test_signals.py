"""Sinais de código usados na busca de regras do /review (knowledge/signals.py)."""

import re
from pathlib import Path

import pytest

from goodfella.core.constants import GOD_CLASS_MIN_PUBLIC_METHODS, HIGH_COUPLING_MIN_IMPORTS
from goodfella.knowledge.signals import LANGUAGE_BY_EXTENSION, extract_code_signals

KNOWLEDGE_DIR = Path(__file__).resolve().parents[1] / "src" / "goodfella" / "knowledge"


def _functions(signals: str) -> list:
    match = re.search(r"funções: ([^|]+)", signals)
    return [n.strip() for n in match.group(1).split(",")] if match else []


class TestThresholdsMatchRules:
    """Antes o código usava 10 métodos e 8 imports; o god_class.md fala em 20 e 10."""

    def test_god_class_rule_states_the_same_limits(self):
        text = (KNOWLEDGE_DIR / "anti_patterns" / "god_class.md").read_text(encoding="utf-8")
        assert f"Mais de {GOD_CLASS_MIN_PUBLIC_METHODS - 1} métodos públicos" in text
        assert f"Importa {HIGH_COUPLING_MIN_IMPORTS}+ módulos" in text

    def _python_class(self, public: int, private: int = 0) -> str:
        methods = [f"    def method_{i}(self):\n        pass" for i in range(public)]
        methods += [f"    def _helper_{i}(self):\n        pass" for i in range(private)]
        return "class Huge:\n    def __init__(self):\n        pass\n" + "\n".join(methods) + "\n"

    def test_god_class_needs_more_than_20_public_methods(self):
        assert "god class" not in extract_code_signals(self._python_class(GOD_CLASS_MIN_PUBLIC_METHODS - 1))
        assert "god class" in extract_code_signals(self._python_class(GOD_CLASS_MIN_PUBLIC_METHODS))

    def test_private_methods_and_dunders_do_not_count(self):
        code = self._python_class(GOD_CLASS_MIN_PUBLIC_METHODS - 1, private=15)
        assert "god class" not in extract_code_signals(code)

    def test_import_limit(self):
        def code(n):
            return "\n".join(f"import lib_{i}" for i in range(n)) + "\n\nx = 1\n"
        assert "acoplamento" not in extract_code_signals(code(HIGH_COUPLING_MIN_IMPORTS - 1))
        assert f"{HIGH_COUPLING_MIN_IMPORTS} imports (alto acoplamento)" in extract_code_signals(
            code(HIGH_COUPLING_MIN_IMPORTS)
        )


# arquivo -> (código, tipos esperados, funções esperadas, imports esperados)
SAMPLES = {
    "svc.ts": (
        'import { Injectable } from "@angular/core";\n'
        'import axios from "axios";\n'
        'const fs = require("fs");\n\n'
        "export class OrderService {\n"
        "  constructor(private readonly repo: Repo) {}\n"
        "  async placeOrder(order: Order): Promise<void> {\n"
        "    if (order.items.length === 0) { throw new Error('x'); }\n"
        "    for (const i of order.items) { console.log(i); }\n"
        "  }\n"
        "  private validate(o: Order): boolean {\n    return true;\n  }\n"
        "}\n"
        "export function formatMoney(v: number): string { return `${v}`; }\n"
        "export const sendEmail = async (to: string) => { };\n",
        ["OrderService"], ["placeOrder", "validate", "formatMoney", "sendEmail"], 3,
    ),
    "Svc.java": (
        "package a.b;\nimport java.util.List;\nimport java.util.Map;\n\n"
        "public class OrderService {\n"
        "    public OrderService(Repo repo) { this.repo = repo; }\n"
        "    public void placeOrder(Order o) {\n        if (o == null) { return; }\n        repo.save(o);\n    }\n"
        "    private boolean validate(Order o) { return true; }\n"
        "    public static List<Order> findAll() { return null; }\n"
        "}\n",
        ["OrderService"], ["placeOrder", "validate", "findAll"], 2,
    ),
    "svc.cs": (
        "using System;\nusing System.Linq;\nnamespace Shop {\n"
        "    public class OrderService {\n"
        "        public OrderService(IRepo repo) { }\n"
        "        public async Task PlaceOrder(Order o) { }\n"
        "        private bool Validate(Order o) { return true; }\n"
        "    }\n}\n",
        ["OrderService"], ["PlaceOrder", "Validate"], 2,
    ),
    "svc.go": (
        'package orders\n\nimport (\n\t"context"\n\t"fmt"\n\tdb "github.com/x/db"\n)\n\n'
        "type OrderService struct { repo Repo }\n\n"
        "func NewOrderService(r Repo) *OrderService { return &OrderService{repo: r} }\n"
        "func (s *OrderService) PlaceOrder(ctx context.Context, o Order) error { return nil }\n"
        "func (s *OrderService) validate(o Order) bool { return true }\n",
        ["OrderService"], ["NewOrderService", "PlaceOrder", "validate"], 3,
    ),
    "svc.rs": (
        "use std::collections::HashMap;\nuse crate::repo::Repo;\n\n"
        "pub struct OrderService { repo: Repo }\n\n"
        "impl OrderService {\n"
        "    pub async fn place_order(&self, o: Order) -> Result<(), Error> { Ok(()) }\n"
        "    fn validate(&self, o: &Order) -> bool { true }\n"
        "}\n",
        ["OrderService"], ["place_order", "validate"], 2,
    ),
    "svc.kt": (
        "import a.b.C\n"
        "class OrderService(private val repo: Repo) {\n"
        "    fun placeOrder(o: Order) { }\n"
        "    private fun validate(o: Order): Boolean = true\n"
        "}\n",
        ["OrderService"], ["placeOrder", "validate"], 1,
    ),
    "svc.swift": (
        "import Foundation\nfinal class OrderService {\n"
        "    func placeOrder(_ o: Order) {}\n"
        "    private func validate(_ o: Order) -> Bool { true }\n}\n",
        ["OrderService"], ["placeOrder", "validate"], 1,
    ),
    "svc.php": (
        "<?php\nuse App\\Repo;\nrequire_once 'x.php';\n"
        "class OrderService {\n"
        "    public function __construct(Repo $r) {}\n"
        "    public function placeOrder($o) {}\n"
        "    private function validate($o) { return true; }\n}\n",
        ["OrderService"], ["placeOrder", "validate"], 2,
    ),
    "svc.rb": (
        "require 'json'\nrequire_relative 'repo'\n"
        "class OrderService\n  def initialize(repo); end\n  def place_order(o); end\n  def self.build; end\nend\n",
        ["OrderService"], ["place_order", "build"], 2,
    ),
    "svc.ex": (
        "defmodule Shop.OrderService do\n  alias Shop.Repo\n  import Ecto.Query\n"
        "  def place_order(o), do: :ok\n  defp validate(o), do: true\nend\n",
        ["Shop.OrderService"], ["place_order", "validate"], 2,
    ),
    "svc.cpp": (
        '#include <vector>\n#include "repo.h"\n'
        "class OrderService {\npublic:\n    void placeOrder(const Order& o);\n};\n"
        "void OrderService::placeOrder(const Order& o) {\n    if (o.empty()) { return; }\n}\n"
        "static bool validate(const Order& o)\n{\n    return true;\n}\n",
        ["OrderService"], ["placeOrder", "validate"], 2,
    ),
}


class TestLanguages:
    """Antes só Python era analisado; as outras linguagens caíam nas 5 primeiras linhas (imports)."""

    @pytest.mark.parametrize("filename", sorted(SAMPLES))
    def test_types_functions_and_imports(self, filename):
        code, types, functions, imports = SAMPLES[filename]
        signals = extract_code_signals(code, filename)
        assert f"classes: {', '.join(types)}" in signals
        assert _functions(signals) == functions  # sem construtores nem palavras de controle (if/for)
        assert LANGUAGE_BY_EXTENSION[Path(filename).suffix.lower()].count_imports(code) == imports

    @pytest.mark.parametrize("filename, public_method, private_method", [
        ("Big.java", "    public void op{i}() {{ }}", "    private void hidden{i}() {{ }}"),
        ("big.ts", "  op{i}(): void {{ }}", "  private hidden{i}(): void {{ }}"),
        ("big.go", "func (s *Big) Op{i}() {{}}", "func (s *Big) hidden{i}() {{}}"),
        ("big.rs", "    pub fn op{i}(&self) {{}}", "    fn hidden{i}(&self) {{}}"),
        ("big.kt", "    fun op{i}() {{}}", "    private fun hidden{i}() {{}}"),
    ])
    def test_god_class_counts_only_public_methods(self, filename, public_method, private_method):
        header = {
            "Big.java": "public class Big {", "big.ts": "export class Big {",
            "big.go": "type Big struct {}", "big.rs": "pub struct Big {}\nimpl Big {", "big.kt": "class Big {",
        }[filename]
        footer = "" if filename == "big.go" else "}"

        def code(public, private):
            body = [public_method.format(i=i) for i in range(public)]
            body += [private_method.format(i=i) for i in range(private)]
            return "\n".join([header, *body, footer]) + "\n"

        limit = GOD_CLASS_MIN_PUBLIC_METHODS
        assert "god class" not in extract_code_signals(code(limit - 1, 10), filename)
        assert f"{limit} métodos públicos" in extract_code_signals(code(limit, 0), filename)

    def test_without_filename_assumes_python(self):
        assert "funções: run" in extract_code_signals("def run():\n    pass\n")

    def test_unknown_extension_uses_first_lines(self):
        code = "# comentário\nname: app\nversion: 2\n"
        assert extract_code_signals(code, "config.yaml") == "name: app version: 2"

    def test_rich_language_signals_reach_the_review_query(self, tmp_path, monkeypatch):
        """O /review passa o nome do arquivo: um .java gera sinais de Java, não as primeiras linhas."""
        from unittest.mock import patch
        from goodfella.cli.commands import handle_review
        from goodfella.core.env import init_environment

        monkeypatch.chdir(tmp_path)
        init_environment()
        code, *_ = SAMPLES["Svc.java"]
        (tmp_path / "Svc.java").write_text(code, encoding="utf-8")

        with patch("goodfella.cli.commands.get_collection") as get_col:
            get_col.return_value.query.return_value = {"metadatas": [[]]}
            handle_review("/review Svc.java")
        queries = get_col.return_value.query.call_args.kwargs["query_texts"]
        assert queries == ["Svc.java: classes: OrderService | funções: placeOrder, validate, findAll"]


class TestClassSizeAndConstructorSignals:
    """Os outros dois sinais quantitativos do god_class.md: tamanho da classe e parâmetros do construtor."""

    def test_rule_states_the_same_limits(self):
        from goodfella.core.constants import GOD_CLASS_MIN_CONSTRUCTOR_PARAMS, GOD_CLASS_MIN_LINES
        text = (KNOWLEDGE_DIR / "anti_patterns" / "god_class.md").read_text(encoding="utf-8")
        assert f"Classe com mais de {GOD_CLASS_MIN_LINES - 1} linhas" in text
        assert f"Construtor com {GOD_CLASS_MIN_CONSTRUCTOR_PARAMS}+ parâmetros" in text

    def test_python_class_lines_stop_at_next_top_level_statement(self):
        from goodfella.core.constants import GOD_CLASS_MIN_LINES
        body = "\n".join(f"    x{i} = {i}" for i in range(GOD_CLASS_MIN_LINES - 2))
        small = f"class A:\n{body}\n\nhelper = 1\n" + "\n".join(f"y{i} = {i}" for i in range(600))
        assert "linhas" not in extract_code_signals(small)  # A tem 500 linhas; o resto do arquivo não conta
        big = f"class A:\n{body}\n    last = 1\n"
        assert f"classe com {GOD_CLASS_MIN_LINES} linhas (possível god class)" in extract_code_signals(big)

    def test_brace_language_class_lines(self):
        body = "\n".join(f"  private int f{i};" for i in range(520))
        code = f"public class Big {{\n{body}\n}}\nclass Other {{}}\n"
        assert "classe com 522 linhas" in extract_code_signals(code, "Big.java")

    @pytest.mark.parametrize("filename, code", [
        ("a.py", "class A:\n    def __init__(self, a, b, c, d, e, f, g):\n        pass\n"),
        ("a.py", "class A:\n    def __init__(\n        self,\n        a: Dict[str, int],\n        b, c, d, e, f, g,\n    ):\n        pass\n"),
        ("a.ts", "export class A {\n  constructor(private a: A, b: Map<string, number>, c, d, e, f, g) {}\n}\n"),
        ("A.java", "public class A {\n  public A(int a, Map<String, List<Integer>> b, int c, int d, int e, int f, int g) {}\n}\n"),
        ("a.kt", "class A(val a: A, val b: B, c: C, d: D, e: E, f: F, g: G) {}\n"),
        ("a.go", "type A struct{}\nfunc NewA(a, b, c, d, e, f, g int) *A { return nil }\n"),
        ("a.rs", "pub struct A {}\nimpl A {\n    pub fn new(a: A, b: B, c: C, d: D, e: E, f: F, g: G) -> Self { todo!() }\n}\n"),
        ("a.php", "class A {\n  public function __construct($a, $b, $c, $d, $e, $f, $g) {}\n}\n"),
        ("a.rb", "class A\n  def initialize(a, b, c, d, e, f, g); end\nend\n"),
        ("a.hpp", "class A {\npublic:\n  A(int a, int b, int c, int d, int e, int f, int g);\n};\n"),
    ])
    def test_constructor_with_7_params(self, filename, code):
        assert "construtor com 7 parâmetros (possível god class)" in extract_code_signals(code, filename)

    def test_six_params_and_self_do_not_count(self):
        code = "class A:\n    def __init__(self, a, b, c, d, e, f):\n        pass\n"
        assert "construtor" not in extract_code_signals(code)
