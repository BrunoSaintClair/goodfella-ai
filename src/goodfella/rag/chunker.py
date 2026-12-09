"""
Pipeline de divisão de textos (Chunking) e indexação no banco vetorial.
"""

import os
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple, Union

from langchain_text_splitters import Language, RecursiveCharacterTextSplitter

from goodfella.core.logs import get_logger
from goodfella.rag.db import get_chunk_settings, get_client, get_collection, get_index_format
from goodfella.rag.sync import (
    load_skipped_files,
    resolve_workspace_dir,
    save_skipped_files,
    sync_workspace,
)

EXTENSION_TO_LANGUAGE = {
    ".py": Language.PYTHON,
    ".js": Language.JS,
    ".ts": Language.TS,
    ".tsx": Language.TS,
    ".jsx": Language.JS,
    ".java": Language.JAVA,
    ".kt": Language.KOTLIN,
    ".go": Language.GO,
    ".rs": Language.RUST,
    ".rb": Language.RUBY,
    ".cpp": Language.CPP,
    ".c": Language.CPP,
    ".h": Language.CPP,
    ".hpp": Language.CPP,
    ".cs": Language.CSHARP,
    ".php": Language.PHP,
    ".swift": Language.SWIFT,
    ".scala": Language.SCALA,
    ".ex": Language.ELIXIR,
    ".exs": Language.ELIXIR,
    ".md": Language.MARKDOWN,
    ".html": Language.HTML,
}

def get_splitter_for_file(
    file_path: Path,
    chunk_size: Optional[int] = None,
    chunk_overlap: Optional[int] = None,
) -> RecursiveCharacterTextSplitter:
    """
    Retorna o text splitter otimizado para a linguagem do arquivo.
    Se não for uma linguagem conhecida, faz o fallback para o divisor genérico.
    Sem tamanho informado, usa o adequado ao modelo de embeddings ativo.
    """
    if chunk_size is None or chunk_overlap is None:
        default_size, default_overlap = get_chunk_settings()
        chunk_size = default_size if chunk_size is None else chunk_size
        chunk_overlap = default_overlap if chunk_overlap is None else chunk_overlap

    ext = file_path.suffix.lower()
    
    if ext in EXTENSION_TO_LANGUAGE:
        return RecursiveCharacterTextSplitter.from_language(
            language=EXTENSION_TO_LANGUAGE[ext],
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap
        )
        
    return RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap
    )

def chunk_line_ranges(content: str, chunks: List[str]) -> Iterator[Tuple[int, int]]:
    """
    (primeira, última) linha de cada trecho no arquivo, contadas a partir de 1, para o chat citar a origem.
    Os trechos aparecem em ordem e se sobrepõem; cada um é procurado a partir do início do anterior.
    """
    search_from = 0
    for chunk in chunks:
        start = content.find(chunk, search_from)
        if start == -1:  # não deveria acontecer (o splitter só recorta); sem posição, sem linhas
            yield 0, 0
            continue
        search_from = start + 1
        first_line = content.count("\n", 0, start) + 1
        yield first_line, first_line + chunk.count("\n")

def index_files(files: List[Path], workspace_dir: Union[Path, str] = None) -> None:
    """
    Lê os arquivos, quebra o conteúdo em chunks preservando a semântica 
    e insere os vetores no banco vetorial.
    """
    if not files:
        return
        
    # Absoluto: os caminhos vindos do sync são absolutos e relative_to exige a mesma base
    workspace_dir = resolve_workspace_dir(workspace_dir)
        
    client = get_client(workspace_dir)
    collection = get_collection(client)
    
    docs_to_add = []
    metadatas_to_add = []
    ids_to_add = []
    # Arquivos sem conteúdo indexável (vazios/não-UTF-8): registrados para o sync não relê-los
    skipped_now: Dict[str, float] = {}
    attempted: List[str] = []
    # Lidos uma vez só. O formato vai em cada trecho: o sync reindexa os arquivos
    # cujos trechos foram gerados com outro tamanho ou sem algum metadado atual
    chunk_size, chunk_overlap = get_chunk_settings()
    index_format = get_index_format()
    
    for file_path in files:
        file_path = Path(file_path).absolute()
        abs_path = str(file_path)
        attempted.append(abs_path)
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                content = f.read()
                
            if not content.strip():
                skipped_now[abs_path] = file_path.stat().st_mtime
                continue
                
            splitter = get_splitter_for_file(file_path, chunk_size, chunk_overlap)
            chunks = splitter.split_text(content)
            
            mtime = file_path.stat().st_mtime
            # relpath não falha para arquivos fora do workspace (ex: symlinks), ao contrário de relative_to
            rel_path = os.path.relpath(abs_path, workspace_dir)
            
            for i, (chunk, (start_line, end_line)) in enumerate(zip(chunks, chunk_line_ranges(content, chunks))):
                chunk_id = f"{abs_path}::{i}"
                
                docs_to_add.append(chunk)
                metadatas_to_add.append({
                    "file_path": abs_path,
                    "relative_path": rel_path,
                    "mtime": mtime,
                    "chunk_index": i,
                    "start_line": start_line,
                    "end_line": end_line,
                    "index_format": index_format,
                })
                ids_to_add.append(chunk_id)
                
        except UnicodeDecodeError as e:
            # Binário não detectado: só muda se o arquivo for alterado (mtime), então é registrado
            get_logger().warning("Arquivo não indexado (%s): %s", file_path, e)
            try:
                skipped_now[abs_path] = file_path.stat().st_mtime
            except OSError:
                pass
        except OSError as e:
            # Erro de permissão/leitura: pode ser corrigido sem mudar o mtime, então tenta de novo no próximo sync
            get_logger().warning("Arquivo não indexado (%s): %s", file_path, e)
            
    if docs_to_add:
        # Lotes limitam a memória usada pelos embeddings de uma vez em projetos grandes.
        batch_size = 5000
        for i in range(0, len(docs_to_add), batch_size):
            collection.upsert(
                documents=docs_to_add[i:i + batch_size],
                metadatas=metadatas_to_add[i:i + batch_size],
                ids=ids_to_add[i:i + batch_size]
            )

    # Atualiza o registro só depois do upsert: quem foi tentado sai, quem não tem conteúdo entra
    skipped = load_skipped_files(workspace_dir)
    updated = {p: m for p, m in skipped.items() if p not in attempted}
    updated.update(skipped_now)
    if updated != skipped:
        save_skipped_files(workspace_dir, updated)

def run_indexing_pipeline(workspace_dir: Union[Path, str] = None) -> int:
    """
    Orquestra a sincronização (diff) e injeta o backlog no indexador.
    Retorna o total de arquivos que precisaram de (re)indexação.
    """
    workspace_dir = resolve_workspace_dir(workspace_dir)
    files_to_index = sync_workspace(workspace_dir)
    
    if files_to_index:
        index_files(files_to_index, workspace_dir)
        
    return len(files_to_index)
