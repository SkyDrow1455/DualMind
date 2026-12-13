"""Persistent local configuration management for DualMind."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.paths import get_config_path

CONFIG_PATH = get_config_path()

DEFAULT_BACKUP_MODELS: dict[str, str] = {
    "groq": "meta-llama/llama-4-scout-17b-16e-instruct",
    "openrouter": "openrouter/free",
    "github": "openai/gpt-4o-mini",
    "mistral": "mistral-small-latest",
}


def _mask_secret(raw: str) -> str:
    key = raw.strip()
    if not key:
        return ""
    return f"{key[:6]}...{key[-4:]}" if len(key) > 12 else "****"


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
    # Multi-provider failover & Gemini model rotation
    auto_failover: bool = True
    rotate_gemini_models: bool = True
    fallback_order: list[str] = field(
        default_factory=lambda: ["groq", "openrouter", "github", "mistral"]
    )
    groq_api_key: str = ""
    groq_model: str = DEFAULT_BACKUP_MODELS["groq"]
    openrouter_api_key: str = ""
    openrouter_model: str = DEFAULT_BACKUP_MODELS["openrouter"]
    github_api_key: str = ""
    github_model: str = DEFAULT_BACKUP_MODELS["github"]
    mistral_api_key: str = ""
    mistral_model: str = DEFAULT_BACKUP_MODELS["mistral"]

    def get_provider_key(self, provider_id: str) -> str:
        mapping = {
            "gemini": self.api_key,
            "groq": self.groq_api_key,
            "openrouter": self.openrouter_api_key,
            "github": self.github_api_key,
            "mistral": self.mistral_api_key,
        }
        return mapping.get(provider_id, "").strip()

    def get_provider_model(self, provider_id: str) -> str:
        mapping = {
            "gemini": self.model,
            "groq": self.groq_model or DEFAULT_BACKUP_MODELS["groq"],
            "openrouter": self.openrouter_model or DEFAULT_BACKUP_MODELS["openrouter"],
            "github": self.github_model or DEFAULT_BACKUP_MODELS["github"],
            "mistral": self.mistral_model or DEFAULT_BACKUP_MODELS["mistral"],
        }
        return mapping.get(provider_id, "").strip()

    def has_any_api_key(self) -> bool:
        return any(
            bool(self.get_provider_key(p))
            for p in ("gemini", "groq", "openrouter", "github", "mistral")
        )

    def to_public_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["has_api_key"] = bool(self.api_key.strip())
        data["has_any_api_key"] = self.has_any_api_key()
        data["api_key_masked"] = _mask_secret(self.api_key)
        data.pop("api_key", None)

        for pid in ("groq", "openrouter", "github", "mistral"):
            secret = data.pop(f"{pid}_api_key", "")
            data[f"has_{pid}_key"] = bool(str(secret).strip())
            data[f"{pid}_key_masked"] = _mask_secret(str(secret))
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
        valid_backups = ["groq", "openrouter", "github", "mistral"]
        cleaned_order = [p for p in (cfg.fallback_order or []) if p in valid_backups]
        for p in valid_backups:
            if p not in cleaned_order:
                cleaned_order.append(p)
        cfg.fallback_order = cleaned_order
        return cfg
    except Exception:
        return AppConfig()


def save_config(cfg: AppConfig, path: Path = CONFIG_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(asdict(cfg), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
