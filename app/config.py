"""Persistent local configuration management for Screen Copilot."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app.paths import get_config_path

CONFIG_PATH = get_config_path()


@dataclass
class AppConfig:
    api_key: str = ""
    model: str = ""
    monitor_index: int = 1
    auto_mode: bool = False
    auto_paused: bool = False
    debounce_seconds: float = 3.5
    periodic_check_seconds: float = 10.0
    sensitivity: str = "medium"  # "low", "medium", "high"
    ignore_taskbar: bool = True
    web_search: bool = True
    context: str = ""
    max_image_width: int = 1600
    jpeg_quality: int = 86

    def to_public_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["has_api_key"] = bool(self.api_key.strip())
        # Mask API key when returning to frontend so it isn't casually exposed
        if self.api_key:
            key = self.api_key.strip()
            data["api_key_masked"] = (
                f"{key[:6]}...{key[-4:]}" if len(key) > 12 else "****"
            )
        else:
            data["api_key_masked"] = ""
        data.pop("api_key", None)
        return data


def load_config(path: Path = CONFIG_PATH) -> AppConfig:
    if not path.exists():
        return AppConfig()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        valid_fields = {f.name for f in AppConfig.__dataclass_fields__.values()}
        filtered = {k: v for k, v in raw.items() if k in valid_fields}
        cfg = AppConfig(**filtered)
        cfg.debounce_seconds = max(1.0, min(10.0, float(cfg.debounce_seconds)))
        periodic = float(cfg.periodic_check_seconds)
        cfg.periodic_check_seconds = 0.0 if periodic <= 0 else max(5.0, min(60.0, periodic))
        if cfg.sensitivity not in ("low", "medium", "high"):
            cfg.sensitivity = "medium"
        return cfg
    except Exception:
        return AppConfig()


def save_config(cfg: AppConfig, path: Path = CONFIG_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(asdict(cfg), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
