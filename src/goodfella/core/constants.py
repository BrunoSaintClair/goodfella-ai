"""
Constantes globais do projeto Goodfella.

Centraliza todas as constantes utilizadas pelo sistema para
evitar magic strings e facilitar manutenção.
"""

# === Diretórios e Arquivos ===
GOODFELLA_DIR = ".goodfella"
VECTOR_DB_DIR = "vector_db"
LEGACY_CHROMA_DIR = "chroma_db"  # índice das versões que usavam ChromaDB (removido na migração)
CHAT_HISTORY_FILE = "chat_history.json"
CONFIG_FILE = "config.toml"
GLOBAL_CONFIG_FILE = ".goodfella_config"

# === Diretórios Ignorados na Ingestão ===
IGNORED_DIRS: frozenset[str] = frozenset({
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".git",
    ".goodfella",
    "dist",
    "build",
    ".next",
    ".nuxt",
    "target",
    ".idea",
    ".vscode",
    "vendor",
    "coverage",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
})

# Pastas ignoradas pelo sufixo do nome (o prefixo varia, ex: goodfella.egg-info)
IGNORED_DIR_SUFFIXES: tuple[str, ...] = (".egg-info",)

# === Extensões Suportadas para Ingestão ===
SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({
    ".py", ".js", ".ts", ".tsx", ".jsx",
    ".java", ".kt", ".go", ".rs", ".rb",
    ".c", ".cpp", ".h", ".hpp", ".cs",
    ".php", ".swift", ".scala", ".ex", ".exs",
    ".md", ".txt", ".yaml", ".yml", ".toml",
    ".json", ".xml", ".html", ".css", ".scss",
    ".sql", ".sh", ".bash", ".zsh",
    ".dockerfile", ".tf", ".hcl",
})

# === Limites de indexação ===
MAX_INDEXED_FILES = 5000  # acima disso a indexação é abortada (configurável via "max_index_files")

# === Chunking ===
DEFAULT_CHUNK_SIZE = 1000
DEFAULT_CHUNK_OVERLAP = 150

# === Modelos ===
DEFAULT_OLLAMA_MODEL = "qwen2.5-coder:1.5b"
DEFAULT_OLLAMA_NUM_CTX = 8192  # janela de contexto pedida ao Ollama (o padrão dele é muito pequeno)
DEFAULT_EMBEDDING_MODEL = "nomic-embed-text"

# === Prefixos de Comando ===
COMMAND_PREFIX = "/"

# === Metadados ===
APP_NAME = "Goodfella"
APP_DESCRIPTION = "Strict Pair Programmer CLI"
