"""
Mecanismo de sincronização do RAG.
"""

import json
from pathlib import Path
from typing import List, Dict, Set, Tuple, Union

from goodfella.core.config import load_config, get_max_index_files
from goodfella.core.env import GOODFELLA_DIR
from goodfella.core.logs import get_logger
from goodfella.rag.db import get_client, get_collection, get_index_format
from goodfella.rag.scanner import scan_workspace

MTIME_TOLERANCE_SECONDS = 1e-3

# Arquivos vazios ou não-UTF-8 nunca geram vetores. Sem registrá-los, cada sync os trataria
# como novos e os releria do disco; aqui fica o mtime com que foram vistos pela última vez.
SKIPPED_FILES_NAME = "skipped_files.json"

def resolve_workspace_dir(workspace_dir: Union[Path, str, None]) -> Path:
    """Normaliza o workspace para caminho absoluto (None = diretório atual)."""
    return Path.cwd() if workspace_dir is None else Path(workspace_dir).absolute()

def mtime_changed(current: float, previous: float) -> bool:
    """
    Diferença em qualquer direção (não só ">"): restaurar backup, extrair tar ou `cp -p`
    mudam o conteúdo com mtime mais antigo. A tolerância absorve arredondamentos do float
    ao gravar/ler o mtime (o ChromaDB, usado antes, perdia ~1e-7 s), que reindexariam arquivos intactos.
    """
    return abs(current - previous) > MTIME_TOLERANCE_SECONDS

def get_skipped_files_path(workspace_dir: Path) -> Path:
    return workspace_dir / GOODFELLA_DIR / SKIPPED_FILES_NAME

def load_skipped_files(workspace_dir: Path) -> Dict[str, float]:
    """Carrega o registro de arquivos sem conteúdo indexável (caminho absoluto -> mtime)."""
    path = get_skipped_files_path(workspace_dir)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError) as e:
        get_logger().warning("Registro de arquivos ignorados ilegível (%s): %s", path, e)
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): float(v) for k, v in data.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}

def save_skipped_files(workspace_dir: Path, skipped: Dict[str, float]) -> None:
    path = get_skipped_files_path(workspace_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(skipped, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError as e:
        get_logger().warning("Não foi possível gravar o registro de arquivos ignorados (%s): %s", path, e)

class WorkspaceTooLargeError(Exception):
    """O projeto tem mais arquivos indexáveis do que o limite permitido."""

    def __init__(self, found: int, limit: int):
        self.found = found
        self.limit = limit
        super().__init__(
            f"{found} arquivos indexáveis (limite: {limit}). Esta pasta parece grande demais para ser um projeto; "
            "rode o Goodfella na raiz do projeto, adicione pastas ao .gitignore ou aumente 'max_index_files' em ~/.goodfella_config."
        )

def get_indexed_files(collection, index_format: str) -> Tuple[Dict[str, float], Set[str]]:
    """
    Lê os metadados do banco vetorial e retorna:
    - caminho absoluto -> mtime registrado de cada arquivo indexado;
    - os arquivos com algum trecho em outro formato (outro tamanho, metadados antigos ou
      de antes de o formato ser registrado): precisam ser reindexados mesmo sem mudança no disco.
    """
    result = collection.get(include=["metadatas"])
    metadatas = result.get("metadatas", [])
    
    indexed_files: Dict[str, float] = {}
    stale_format: Set[str] = set()
    for meta in metadatas:
        if meta and "file_path" in meta and "mtime" in meta:
            file_path = str(meta["file_path"])
            
            if file_path not in indexed_files:
                indexed_files[file_path] = float(meta["mtime"])
            if meta.get("index_format") != index_format:
                stale_format.add(file_path)
                
    return indexed_files, stale_format

def sync_workspace(workspace_dir: Union[Path, str] = None) -> List[Path]:
    """
    Sincroniza os arquivos físicos com o banco vetorial baseado em mtime.
    Remove documentos deletados ou desatualizados e retorna a lista de arquivos 
    que precisam ser indexados/reindexados.
    """
    workspace_dir = resolve_workspace_dir(workspace_dir)
        
    # 1. Escaneia a árvore física atual validada (antes de tocar no banco)
    valid_files_paths = scan_workspace(workspace_dir)

    limit = get_max_index_files(load_config())
    if len(valid_files_paths) > limit:
        raise WorkspaceTooLargeError(len(valid_files_paths), limit)

    client = get_client(workspace_dir)
    collection = get_collection(client)
    
    current_files = {}
    for p in valid_files_paths:
        try:
            # Armazena string absoluta e timestamp de modificação atual
            current_files[str(p.absolute())] = p.stat().st_mtime
        except FileNotFoundError:
            pass 
            
    # 2. Resgata o mapa de arquivos que já existem no banco vetorial
    indexed_files, stale_format = get_indexed_files(collection, get_index_format())

    # Arquivos já vistos sem conteúdo indexável; descarta os que sumiram do disco
    skipped_files = load_skipped_files(workspace_dir)
    pruned = {p: m for p, m in skipped_files.items() if p in current_files}
    if len(pruned) != len(skipped_files):
        save_skipped_files(workspace_dir, pruned)
    skipped_files = pruned
    
    # 3. Faz a diferença (Diff)
    current_paths_set = set(current_files.keys())
    indexed_paths_set = set(indexed_files.keys())
    
    # Órfãos diretos: existem no banco, mas não mais no disco (foram apagados/renomeados)
    orphan_files = indexed_paths_set - current_paths_set
    
    files_to_index = []
    
    for file_path, current_mtime in current_files.items():
        if file_path not in indexed_files:
            # Vazio/não-UTF-8 e inalterado desde a última tentativa: não há o que indexar
            if file_path in skipped_files and not mtime_changed(current_mtime, skipped_files[file_path]):
                continue
            # Arquivo novo
            files_to_index.append(Path(file_path))
        else:
            # Arquivo existente. Modificou?
            indexed_mtime = indexed_files[file_path]
            if mtime_changed(current_mtime, indexed_mtime) or file_path in stale_format:
                # Foi atualizado (ou indexado em outro formato).
                # Marca para reindexar e marca o velho para ser apagado.
                files_to_index.append(Path(file_path))
                orphan_files.add(file_path)
                
    # 4. Remove vetores obsoletos ou órfãos do banco vetorial
    if orphan_files:
        orphan_list = list(orphan_files)
        # Apaga em lotes para limitar o tamanho de cada consulta. Um .md pode ser ao mesmo tempo
        # código do workspace e regra (ex: ~/.goodfella_rules dentro do workspace): só os
        # chunks de código são removidos aqui; as regras são geridas por sync_rules.
        batch_size = 100
        for i in range(0, len(orphan_list), batch_size):
            batch = orphan_list[i:i + batch_size]
            found = collection.get(where={"file_path": {"$in": batch}}, include=["metadatas"])
            code_ids = [
                chunk_id
                for chunk_id, meta in zip(found.get("ids") or [], found.get("metadatas") or [])
                if not (meta or {}).get("is_rule")
            ]
            if code_ids:
                collection.delete(ids=code_ids)
            
    return files_to_index
