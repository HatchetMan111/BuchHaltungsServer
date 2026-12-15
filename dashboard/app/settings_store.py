"""Laufzeit-Einstellungen aus der UI (Verbindungen) – persistiert in der SQLite-meta-Tabelle.

Prinzip: Umgebung (.env) ist der Startwert, alles was der Nutzer im Dashboard
unter „Verbindungen" speichert, überschreibt die Umgebungswerte zur Laufzeit
und bleibt über Neustarts erhalten — ganz ohne Datei-Editieren. Secrets
(API-Tokens, IMAP-Passwort) werden in der API nie im Klartext zurückgegeben.
"""
from __future__ import annotations

import copy
import json
from typing import Any

from .config import Config

META_KEY = "runtime_settings"

SECRET_KEYS = {"paperless_api_token", "llm_api_key", "imap_password"}
DELETE_MARKER = "__DELETE__"

TYPES: dict[str, type] = {
    "paperless_base_url": str,
    "paperless_api_token": str,
    "llm_base_url": str,
    "llm_api_key": str,
    "llm_model": str,
    "llm_timeout_s": float,
    "vision_model": str,
    "imap_enabled": bool,
    "imap_host": str,
    "imap_port": int,
    "imap_user": str,
    "imap_password": str,
    "imap_folder": str,
    "imap_tls": bool,
    "sync_interval_minutes": int,
}
ALLOWED_KEYS = set(TYPES)


def _cast(key: str, value: Any) -> Any:
    typ = TYPES[key]
    if typ is bool:
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "yes", "on")
    if typ is int:
        return int(float(value)) if isinstance(value, str) and "." in value else int(value)
    if typ is float:
        return float(value)
    s = str(value).strip()
    if key in ("paperless_base_url", "llm_base_url"):
        s = s.rstrip("/")
    return s


def _validate(cfg_like: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if "imap_port" in cfg_like and not (1 <= int(cfg_like["imap_port"]) <= 65535):
        errors.append("imap_port muss zwischen 1 und 65535 liegen")
    if "llm_timeout_s" in cfg_like and float(cfg_like["llm_timeout_s"]) <= 0:
        errors.append("llm_timeout_s muss größer als 0 sein")
    if "sync_interval_minutes" in cfg_like and int(cfg_like["sync_interval_minutes"]) < 0:
        errors.append("sync_interval_minutes darf nicht negativ sein")
    return errors


def load_runtime(conn) -> dict[str, Any]:
    from . import db as _db  # lokal, vermeidet Zirkular

    raw = _db.get_meta(conn, META_KEY, "")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return {k: v for k, v in data.items() if k in ALLOWED_KEYS} if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def merge_payload(current: dict[str, Any], payload: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """UI-Payload auf den gespeicherten Stand falten.

    Secret-Regeln: leer = unverändert behalten, DELETE_MARKER = löschen.
    Rückgabe: (neuer Runtime-Stand, Fehlerliste).
    """
    errors = [f"Unbekannte Einstellung: {k}" for k in payload if k not in ALLOWED_KEYS]
    merged = dict(current)
    for key, value in payload.items():
        if key not in ALLOWED_KEYS or value is None:
            continue
        if key in SECRET_KEYS:
            if isinstance(value, str) and value == DELETE_MARKER:
                merged.pop(key, None)
            elif isinstance(value, str) and value.strip() == "":
                continue  # leer = unverändert
            else:
                merged[key] = value
        else:
            merged[key] = value
    try:
        casted = {k: _cast(k, v) for k, v in merged.items()}
        errors += _validate(casted)
    except (ValueError, TypeError) as e:
        errors.append(f"Ungültiger Wert: {e}")
        return current, errors
    return merged, errors


def save_runtime(conn, settings: dict[str, Any]) -> None:
    from . import db as _db

    _db.set_meta(conn, META_KEY, json.dumps(settings, ensure_ascii=False))


def apply_overrides(cfg: Config, overrides: dict[str, Any]) -> Config:
    """Werte (mit Typumwandlung) auf das Config-Objekt anwenden – in-place."""
    for key, value in overrides.items():
        if key in ALLOWED_KEYS:
            setattr(cfg, key, _cast(key, value))
    return cfg


def candidate_config(cfg: Config, runtime: dict[str, Any], payload: dict[str, Any]) -> Config:
    """Config-Kopie für Verbindungstests: aktuelle Werte + Payload (ohne Persistieren)."""
    merged, errors = merge_payload(runtime, payload)
    if errors:
        raise ValueError("; ".join(errors))
    new_cfg = copy.deepcopy(cfg)
    apply_overrides(new_cfg, merged)
    return new_cfg


def public_view(cfg: Config, runtime: dict[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    secrets: dict[str, Any] = {}
    sources: dict[str, str] = {}
    for key in ALLOWED_KEYS:
        sources[key] = "ui" if key in runtime else "env"
        eff = getattr(cfg, key)
        if key in SECRET_KEYS:
            s = str(eff or "")
            secrets[key] = {
                "set": bool(s),
                "hint": ("••••" + s[-4:]) if len(s) >= 4 else ("gesetzt" if s else ""),
            }
        else:
            values[key] = eff
    return {"values": values, "secrets": secrets, "sources": sources}
