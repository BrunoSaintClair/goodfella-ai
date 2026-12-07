"""
Gerenciamento de memória e histórico de conversas do Goodfella.
"""

import json
from pathlib import Path
from typing import List, Dict

from langchain_core.messages import BaseMessage, HumanMessage, AIMessage

from goodfella.core.env import GOODFELLA_DIR
from goodfella.core.logs import get_logger


MAX_HISTORY_MESSAGES = 20
# Quantas mensagens o arquivo guarda (o resto é descartado ao salvar): mantém o JSON pequeno,
# pois cada save_message relê e reescreve o arquivo inteiro
MAX_STORED_HISTORY_MESSAGES = 200

def get_history_path(workspace_dir: Path = None) -> Path:
    if workspace_dir is None:
        workspace_dir = Path.cwd()
    return workspace_dir / GOODFELLA_DIR / "chat_history.json"

def load_history(workspace_dir: Path = None) -> List[BaseMessage]:
    """
    Carrega o histórico salvo e o converte para o formato de mensagens do LangChain.
    """
    history_path = get_history_path(workspace_dir)
    messages = []
    
    if not history_path.exists():
        return messages
        
    try:
        with open(history_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        if not isinstance(data, list):
            raise ValueError(f"esperava uma lista de mensagens, encontrou {type(data).__name__}")
            
        for msg in data:
            if not isinstance(msg, dict):
                continue  # entrada inválida: ignora só ela, preserva o resto do histórico
            content = msg.get("content", "")
            if not isinstance(content, str):
                content = "" if content is None else str(content)
            if msg.get("role") == "user":
                messages.append(HumanMessage(content=content))
            elif msg.get("role") == "ai":
                messages.append(AIMessage(content=content))
    except (ValueError, OSError) as e:
        # JSONDecodeError e UnicodeDecodeError são subclasses de ValueError
        get_logger().warning("Histórico de chat ilegível (%s): %s", history_path, e)
    
    if len(messages) > MAX_HISTORY_MESSAGES:
        messages = messages[-MAX_HISTORY_MESSAGES:]
        
    return messages

def clear_history(workspace_dir: Path = None) -> None:
    """
    Limpa o histórico da sessão atual.
    """
    history_path = get_history_path(workspace_dir)
    if history_path.exists():
        try:
            history_path.unlink()
        except IOError as e:
            get_logger().warning("Não foi possível apagar o histórico (%s): %s", history_path, e)

def save_message(role: str, content: str, workspace_dir: Path = None) -> None:
    """
    Salva uma nova mensagem no histórico local de forma isolada.
    Nota: Apenas a interação (Q&A) bruta é salva. O contexto do RAG não é persistido
    aqui para não inflar o JSON infinitamente.
    """
    history_path = get_history_path(workspace_dir)
    history_path.parent.mkdir(parents=True, exist_ok=True)
    
    data: List[Dict[str, str]] = []
    if history_path.exists():
        try:
            with open(history_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, list):
                raise ValueError(f"esperava uma lista de mensagens, encontrou {type(data).__name__}")
        except (ValueError, OSError) as e:
            data = []
            # O histórico corrompido será sobrescrito: preserva uma cópia para recuperação manual
            get_logger().warning("Histórico corrompido (%s), recomeçando do zero: %s", history_path, e)
            try:
                history_path.replace(history_path.with_suffix(".json.corrupt"))
            except OSError:
                pass
            
    data.append({"role": role, "content": content})
    data = data[-MAX_STORED_HISTORY_MESSAGES:]
    
    # Grava num temporário e substitui: uma interrupção no meio não corrompe o histórico
    tmp_path = history_path.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
    tmp_path.replace(history_path)
