from __future__ import annotations

import os
from pathlib import Path
import sys

from dotenv import dotenv_values

_ENV_FILE_LOADED = False
_SOURCES = {}
_SHADOWED = set()
_CENTRAL_SETUP_STATE = "not_loaded"


def czjllm_env_source(key):
    if key in _SOURCES:
        return _SOURCES[key]
    return "process" if key in os.environ else "default"


def czjllm_env_shadowed(key):
    return key in _SHADOWED


def central_setup_state():
    return _CENTRAL_SETUP_STATE


def czjllm_env_file_priority(base_dir: str | None = None) -> list[Path]:
    """
    由低到高優先序（後者可覆蓋前者）：
    1) .env
    2) .env.<CZJLLM_ENV>
    3) .env.local
    """
    root = Path(base_dir or os.getcwd())
    env_name = str(os.getenv("CZJLLM_ENV", "")).strip()
    files: list[Path] = [root / ".env"]
    if env_name:
        files.append(root / f".env.{env_name}")
    files.append(root / ".env.local")
    return files


def load_czjllm_env_files_once(base_dir: str | None = None) -> None:
    """
    將 env 檔內容載入 os.environ（僅補缺，不覆蓋既有環境變數）：
    - 檔案優先序：.env < .env.<CZJLLM_ENV> < .env.local
    - 系統/命令列 export 的環境變數最高優先，永不被覆蓋
    """
    global _ENV_FILE_LOADED, _CENTRAL_SETUP_STATE
    if _ENV_FILE_LOADED:
        return
    _SOURCES.clear()
    _SHADOWED.clear()
    protected_keys = set(os.environ.keys())
    if sys.platform == "linux":
        from czjLLM.utilities.central_setup_file import read_setup

        try:
            configured = read_setup(Path(base_dir or os.getcwd()))
            _CENTRAL_SETUP_STATE = "present" if configured is not None else "absent"
            for key, value in (configured or {}).items():
                if key in protected_keys:
                    _SHADOWED.add(key)
                else:
                    os.environ[key] = value
                    _SOURCES[key] = "setup"
        except (OSError, ValueError):
            _CENTRAL_SETUP_STATE = "invalid"
    files = czjllm_env_file_priority(base_dir=base_dir)
    labels = ("env", "environment", "local") if len(files) == 3 else ("env", "local")
    for env_fp, source in zip(files, labels):
        if not env_fp.is_file():
            continue
        for key, value in dotenv_values(env_fp).items():
            if not key or value is None:
                continue
            k = str(key)
            if k in os.environ:
                _SHADOWED.add(k)
            if k in protected_keys:
                continue
            os.environ[k] = str(value)
            _SOURCES[k] = source
    _ENV_FILE_LOADED = True


def env_bool(name: str) -> bool | None:
    raw = os.getenv(name)
    if raw is None:
        return None
    val = str(raw).strip().lower()
    if val in {"1", "true", "yes", "on"}:
        return True
    if val in {"0", "false", "no", "off"}:
        return False
    return None


def env_int(name: str) -> int | None:
    raw = os.getenv(name)
    if raw is None:
        return None
    try:
        return int(str(raw).strip())
    except Exception:
        return None

