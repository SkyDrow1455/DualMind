"""Path resolution helpers that work cleanly in both dev mode and frozen PyInstaller .exe."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from app.version import APP_NAME


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_resource_dir() -> Path:
    """Return the `app/` resource directory containing `static/` and `assets/`."""
    if is_frozen() and hasattr(sys, "_MEIPASS"):
        candidate = Path(sys._MEIPASS) / "app"
        if candidate.exists():
            return candidate
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent


def get_project_root() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_user_data_dir() -> Path:
    """Return writable per-user data directory (`%APPDATA%\\DualMind` on Windows)."""
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    data_dir = base / APP_NAME
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def get_config_path() -> Path:
    """
    Return `%APPDATA%\\DualMind\\config.json`.
    Automatically migrates a legacy project-local `config.json` once if present,
    so existing API keys and settings carry over seamlessly into the installed app.
    """
    target = get_user_data_dir() / "config.json"
    if not target.exists():
        legacy = get_project_root() / "config.json"
        if legacy.exists() and legacy.resolve() != target.resolve():
            try:
                shutil.copy2(legacy, target)
            except Exception:
                pass
    return target


def get_crash_log_path() -> Path:
    return get_user_data_dir() / "crash.log"
