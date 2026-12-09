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

# === Arquivos ignorados na ingestão (gerados por ferramentas, sem valor para revisão) ===
# Lockfiles têm extensões suportadas (.json/.yaml) e chegam a milhares de linhas: poluíam a busca do
# RAG e encareciam o /deep-review sem dizer nada sobre a arquitetura do projeto.
IGNORED_FILENAMES: frozenset[str] = frozenset({
    "package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock",
    "composer.lock", "poetry.lock", "pipfile.lock", "uv.lock", "cargo.lock", "gemfile.lock",
    "mix.lock", "go.sum", "packages.lock.json", "flake.lock", "pubspec.lock", "podfile.lock",
})
# Código minificado ou empacotado (nome termina com o sufixo, comparação sem maiúsculas)
IGNORED_FILE_SUFFIXES: tuple[str, ...] = (".min.js", ".min.css", ".min.mjs", ".bundle.js", ".chunk.js")
# Arquivos maiores que isso quase sempre são gerados (dumps, fixtures, dados); não são indexados
MAX_INDEXED_FILE_BYTES = 200_000

# === Limites de indexação ===
MAX_INDEXED_FILES = 5000  # acima disso a indexação é abortada (configurável via "max_index_files")

# === Chunking ===
# Tamanho dos trechos em caracteres (ver rag.db.get_chunk_settings). Precisa caber no que o modelo
# de embeddings lê: com o padrão (multilingual-e5-small, 512 tokens), 1000 caracteres de código
# dão no máximo ~510 tokens. O all-MiniLM-L6-v2, usado antes, lia só 256 e perdia o final de ~45%.
DEFAULT_CHUNK_SIZE = 1000
DEFAULT_CHUNK_OVERLAP = 150

# === Sinais de código para a busca de regras (knowledge/signals.py) ===
# Os mesmos limites que as regras citam (knowledge/anti_patterns/god_class.md). Um teste
# confere que os dois lados continuam iguais: se mudar aqui, mude no .md também.
GOD_CLASS_MIN_PUBLIC_METHODS = 21  # "Mais de 20 métodos públicos"
HIGH_COUPLING_MIN_IMPORTS = 10  # "Importa 10+ módulos/pacotes distintos"
GOD_CLASS_MIN_LINES = 501  # "Classe com mais de 500 linhas"
GOD_CLASS_MIN_CONSTRUCTOR_PARAMS = 7  # "Construtor com 7+ parâmetros"

# === Modelos ===
DEFAULT_OLLAMA_MODEL = "qwen2.5-coder:1.5b"
DEFAULT_OLLAMA_NUM_CTX = 8192  # janela de contexto pedida ao Ollama (o padrão dele é muito pequeno)
DEFAULT_OLLAMA_EMBEDDING_MODEL = "nomic-embed-text"  # usado quando "embedding.provider" é "ollama"

# === Respostas ===
DEFAULT_RESPONSE_LANGUAGE = "português"  # "language" no ~/.goodfella_config ou no .goodfella/config.toml

# === Prefixos de Comando ===
COMMAND_PREFIX = "/"

# === Metadados ===
APP_NAME = "Goodfella"
APP_DESCRIPTION = "Strict Pair Programmer CLI"
