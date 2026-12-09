"""Goodfella"""

from importlib.metadata import PackageNotFoundError, version

# Fonte única da versão: o pyproject.toml. Para lançar uma versão nova, altere só ele
# (e rode `uv lock`); aqui ela é lida dos metadados do pacote instalado.
try:
    __version__ = version("goodfella")
except PackageNotFoundError:  # código rodando direto do fonte, sem instalação
    __version__ = "0.0.0+unknown"
