"""
Configuração por projeto: <projeto>/.goodfella/config.toml.

O ~/.goodfella_config vale para a máquina (provedor, chaves, modelos). Este arquivo guarda o que
muda de projeto para projeto:

    language = "english"            # idioma das respostas (opcional; padrão: o global)

    [rules]
    disabled = ["ddd", "SOLID-OCP"] # regras inteiras (nome do arquivo) ou seções (ID)
"""

import tomllib
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Union

from goodfella.core.config import load_config
from goodfella.core.constants import CONFIG_FILE, DEFAULT_RESPONSE_LANGUAGE
from goodfella.core.env import GOODFELLA_DIR
from goodfella.core.logs import get_logger

_HEADER = "# Configuração do Goodfella para este projeto (gerada pela CLI; pode ser editada à mão)\n"


def get_project_config_path(workspace_dir: Union[Path, str, None] = None) -> Path:
    base = Path.cwd() if workspace_dir is None else Path(workspace_dir)
    return base / GOODFELLA_DIR / CONFIG_FILE


def load_project_config(workspace_dir: Union[Path, str, None] = None) -> Dict[str, Any]:
    """Lê o config.toml do projeto. Ausente ou inválido: {} (o erro vai para o log, não derruba a CLI)."""
    path = get_project_config_path(workspace_dir)
    if not path.is_file():
        return {}
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except (tomllib.TOMLDecodeError, OSError, UnicodeDecodeError) as e:
        get_logger().warning("Configuração do projeto ilegível (%s): %s", path, e)
        return {}
    return data if isinstance(data, dict) else {}


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return f'"{escaped}"'
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    raise TypeError(f"Valor não suportado no config.toml: {type(value).__name__}")


def dump_toml(data: Dict[str, Any]) -> str:
    """Serializa o subconjunto de TOML usado aqui: escalares, listas e tabelas de um nível."""
    lines: List[str] = []
    tables = {k: v for k, v in data.items() if isinstance(v, dict)}
    for key, value in data.items():
        if key not in tables:
            lines.append(f"{key} = {_toml_value(value)}")
    for name, table in tables.items():
        if lines:
            lines.append("")
        lines.append(f"[{name}]")
        for key, value in table.items():
            lines.append(f"{key} = {_toml_value(value)}")
    return "\n".join(lines) + "\n"


def save_project_config(data: Dict[str, Any], workspace_dir: Union[Path, str, None] = None) -> None:
    path = get_project_config_path(workspace_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_text(_HEADER + dump_toml(data), encoding="utf-8")
    tmp.replace(path)


def get_disabled_rules(workspace_dir: Union[Path, str, None] = None) -> Set[str]:
    """Nomes de regras e IDs de seções desativados no projeto, em minúsculas."""
    rules = load_project_config(workspace_dir).get("rules")
    disabled = rules.get("disabled") if isinstance(rules, dict) else None
    if not isinstance(disabled, list):
        return set()
    return {str(item).strip().lower() for item in disabled if str(item).strip()}


def set_rule_disabled(name: str, disabled: bool, workspace_dir: Union[Path, str, None] = None) -> bool:
    """Ativa ou desativa uma regra/seção no projeto. Retorna False se nada mudou."""
    data = load_project_config(workspace_dir)
    rules = data.get("rules") if isinstance(data.get("rules"), dict) else {}
    current = [str(item) for item in rules.get("disabled", []) if isinstance(rules.get("disabled"), list)]
    key = name.strip().lower()
    present = any(item.strip().lower() == key for item in current)
    if disabled == present:
        return False
    if disabled:
        current.append(name.strip())
    else:
        current = [item for item in current if item.strip().lower() != key]
    rules["disabled"] = current
    data["rules"] = rules
    save_project_config(data, workspace_dir)
    return True


def _clean_language(value: Any) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def get_response_language(workspace_dir: Union[Path, str, None] = None) -> str:
    """Idioma das respostas: o do projeto, senão o global (~/.goodfella_config), senão português."""
    return (
        _clean_language(load_project_config(workspace_dir).get("language"))
        or _clean_language(load_config().get("language"))
        or DEFAULT_RESPONSE_LANGUAGE
    )
