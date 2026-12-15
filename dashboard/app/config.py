"""Konfiguration aus Umgebungsvariablen (12-Factor, keine Secrets im Code)."""
from __future__ import annotations

import os
from dataclasses import dataclass


def _get_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, "1" if default else "0").strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    db_path: str = "/data/buchhaltung.db"
    paperless_base_url: str = "http://127.0.0.1:8000"
    paperless_api_token: str = ""
    llm_base_url: str = "http://127.0.0.1:11434/v1"
    llm_api_key: str = "ollama"
    llm_model: str = "qwen3:8b"
    llm_timeout_s: float = 180.0
    vision_model: str = ""
    sync_interval_minutes: int = 15
    sync_on_start: bool = True
    paperless_page_size: int = 50
    confidence_threshold: float = 0.80
    imap_enabled: bool = False
    imap_host: str = ""
    imap_port: int = 993
    imap_user: str = ""
    imap_password: str = ""
    imap_folder: str = "INBOX"
    imap_tls: bool = True
    dashboard_token: str = ""

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            db_path=os.getenv("DB_PATH", "/data/buchhaltung.db"),
            paperless_base_url=os.getenv("PAPERLESS_BASE_URL", "http://127.0.0.1:8000").rstrip("/"),
            paperless_api_token=os.getenv("PAPERLESS_API_TOKEN", ""),
            llm_base_url=os.getenv("LLM_BASE_URL", "http://127.0.0.1:11434/v1").rstrip("/"),
            llm_api_key=os.getenv("LLM_API_KEY", "ollama"),
            llm_model=os.getenv("LLM_MODEL", "qwen3:8b"),
            llm_timeout_s=float(os.getenv("LLM_TIMEOUT_S", "180")),
            vision_model=os.getenv("VISION_MODEL", ""),
            sync_interval_minutes=int(os.getenv("SYNC_INTERVAL_MINUTES", "15")),
            sync_on_start=_get_bool("SYNC_ON_START", True),
            paperless_page_size=int(os.getenv("PAPERLESS_PAGE_SIZE", "50")),
            confidence_threshold=float(os.getenv("CONFIDENCE_THRESHOLD", "0.80")),
            imap_enabled=_get_bool("IMAP_ENABLED", False),
            imap_host=os.getenv("IMAP_HOST", ""),
            imap_port=int(os.getenv("IMAP_PORT", "993")),
            imap_user=os.getenv("IMAP_USER", ""),
            imap_password=os.getenv("IMAP_PASSWORD", ""),
            imap_folder=os.getenv("IMAP_FOLDER", "INBOX"),
            imap_tls=_get_bool("IMAP_TLS", True),
            dashboard_token=os.getenv("DASHBOARD_TOKEN", ""),
        )
