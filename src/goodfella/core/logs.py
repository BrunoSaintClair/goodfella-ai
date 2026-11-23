"""
Log em arquivo do Goodfella (<projeto>/.goodfella/goodfella.log).

Falhas recuperáveis (RAG indisponível, arquivo ilegível, histórico corrompido) não devem
derrubar o chat, mas também não podem sumir: elas são registradas aqui.
"""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from goodfella.core.env import GOODFELLA_DIR

LOG_FILE_NAME = "goodfella.log"
_LOGGER_NAME = "goodfella"

def get_log_path() -> Path:
    return Path.cwd() / GOODFELLA_DIR / LOG_FILE_NAME

def get_logger() -> logging.Logger:
    """
    Retorna o logger do Goodfella, apontando para o log do diretório atual.
    Se .goodfella/ ainda não existir, descarta as mensagens (não cria pastas como efeito colateral).
    """
    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    log_path = get_log_path()
    current = next((h for h in logger.handlers if isinstance(h, RotatingFileHandler)), None)
    if current is not None and Path(current.baseFilename) == log_path:
        return logger

    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    if log_path.parent.is_dir():
        try:
            handler = RotatingFileHandler(log_path, maxBytes=512_000, backupCount=2, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            logger.addHandler(handler)
        except OSError:
            logger.addHandler(logging.NullHandler())
    else:
        logger.addHandler(logging.NullHandler())
    return logger
