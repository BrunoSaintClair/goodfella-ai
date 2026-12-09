"""
Sincronização do índice em segundo plano: o chat abre na hora, em vez de esperar o projeto inteiro
ser indexado (na primeira execução, minutos).

A thread nunca escreve no terminal (atrapalharia o que o usuário digita): o resultado fica guardado
e o REPL o mostra antes do próximo prompt (take_report). Comandos que escrevem no banco esperam a
sincronização terminar; o /review espera só as regras, que são sincronizadas primeiro.
"""

import threading
import time
from pathlib import Path
from typing import Callable, Optional, Tuple

from goodfella.core.logs import get_logger
from goodfella.rag.sync import WorkspaceTooLargeError

# (nível do tema do console, mensagem já escapada para o Rich)
Report = Tuple[str, str]


class IndexingJob:
    def __init__(
        self,
        workspace_dir: Path,
        sync_rules: Callable[[Path], object],
        index_workspace: Callable[[Path], object],
    ) -> None:
        self.workspace_dir = workspace_dir
        self._sync_rules = sync_rules
        self._index_workspace = index_workspace
        self.rules_ready = threading.Event()
        self.done = threading.Event()
        self.error: Optional[BaseException] = None
        self.files_indexed: Optional[int] = None
        self._started_at = 0.0
        self._finished_at = 0.0
        self._reported = False
        self._thread: Optional[threading.Thread] = None

    def start(self) -> "IndexingJob":
        self._started_at = time.time()
        # daemon: sair da CLI não espera a indexação (ela continua de onde parou na próxima execução)
        self._thread = threading.Thread(target=self._run, name="goodfella-indexing", daemon=True)
        self._thread.start()
        return self

    def _run(self) -> None:
        try:
            self._sync_rules(self.workspace_dir)
            self.rules_ready.set()
            count = self._index_workspace(self.workspace_dir)
            self.files_indexed = count if isinstance(count, int) and not isinstance(count, bool) else None
        except BaseException as e:  # inclusive KeyboardInterrupt: nada pode escapar da thread
            self.error = e
            if not isinstance(e, (WorkspaceTooLargeError, KeyboardInterrupt)):
                get_logger().error("Falha ao sincronizar a base vetorial: %s", e, exc_info=True)
        finally:
            self._finished_at = time.time()
            self.rules_ready.set()
            self.done.set()

    @property
    def running(self) -> bool:
        return self._thread is not None and not self.done.is_set()

    def wait(self, timeout: Optional[float] = None) -> bool:
        return self.done.wait(timeout)

    def status_text(self) -> str:
        if self._thread is None:
            return "não iniciada"
        if self.running:
            phase = "código" if self.rules_ready.is_set() else "regras"
            return f"em andamento ({phase}, há {time.time() - self._started_at:.0f}s)"
        if self.error is not None:
            return f"falhou: {self.error}" if str(self.error) else "interrompida"
        return f"concluída em {self._finished_at - self._started_at:.1f}s"

    def take_report(self) -> Optional[Report]:
        """Resultado da sincronização, uma única vez, depois que ela termina."""
        if self._reported or not self.done.is_set():
            return None
        self._reported = True
        from rich.markup import escape

        error = self.error
        if isinstance(error, WorkspaceTooLargeError):
            return "warning", f"Indexação ignorada: {escape(str(error))}"
        if isinstance(error, KeyboardInterrupt):
            return "warning", ("Sincronização interrompida. O chat segue sem contexto atualizado; "
                               "use /refresh quando quiser sincronizar.")
        if error is not None:
            return "warning", (
                f"Não foi possível sincronizar a base vetorial: {escape(str(error))}\n"
                "[info]O chat segue sem contexto atualizado. Se usa embeddings via Ollama, verifique se o "
                "modelo foi baixado. Detalhes em .goodfella/goodfella.log[/info]"
            )
        if self.files_indexed:
            return "info", f"✓ Índice atualizado: {self.files_indexed} arquivo(s) (re)indexado(s)."
        return None
