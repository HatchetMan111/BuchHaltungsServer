"""Sammler: Paperless-Sync (Hauptweg), IMAP-Belege, Amazon/eBay-CSV-Import."""
from __future__ import annotations

import csv
import hashlib
import imaplib
import io
import json
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from typing import Any, Optional

from . import db
from .config import Config
from .extractor import (
    ExtractionError,
    LlmClient,
    build_prompt,
    build_vision_prompt,
    normalize_extraction,
    parse_de_amount,
    parse_llm_json,
)
from .paperless_client import PaperlessClient


def _extract_from_text(llm: LlmClient, title: str, text: str) -> tuple[dict[str, Any], str]:
    content = llm.chat(build_prompt(title, text))
    return normalize_extraction(parse_llm_json(content)), content


def _extract_from_vision(llm: LlmClient, image_b64: str, model: str) -> tuple[dict[str, Any], str]:
    content = llm.chat(build_vision_prompt(image_b64), model=model)
    return normalize_extraction(parse_llm_json(content)), content


def sync_paperless(
    conn,
    cfg: Config,
    paperless: PaperlessClient,
    llm: LlmClient,
    max_new: int = 100,
) -> dict[str, Any]:
    """Neue Paperless-Dokumente holen, per KI extrahieren, als Buchung ablegen."""
    stats = {"seen": 0, "new": 0, "extracted": 0, "vision": 0, "errors": 0, "duplicates": 0}
    for doc in paperless.iter_documents(page_size=cfg.paperless_page_size):
        stats["seen"] += 1
        pid = doc.get("id")
        if pid is None:
            continue
        existing = conn.execute("SELECT id FROM bookings WHERE paperless_id=?", (pid,)).fetchone()
        if existing:
            continue
        if stats["new"] >= max_new:
            break
        stats["new"] += 1
        detail = paperless.document_detail(int(pid))
        title = detail.get("title") or doc.get("title") or f"Dokument {pid}"
        text = (detail.get("content") or "").strip()
        content_hash = detail.get("checksum") or hashlib.sha256((text or title).encode("utf-8")).hexdigest()
        booking: dict[str, Any] = {
            "paperless_id": int(pid),
            "content_hash": content_hash,
            "source": "paperless",
            "title": title,
        }
        try:
            if len(text) < 80 and cfg.vision_model:
                thumb = paperless.download_thumbnail_b64(int(pid))
                if thumb:
                    fields, raw = _extract_from_vision(llm, thumb, cfg.vision_model)
                    stats["vision"] += 1
                else:
                    raise ExtractionError("Kein OCR-Text und kein Vorschaubild für Vision verfügbar")
            else:
                fields, raw = _extract_from_text(llm, title, text)
            booking.update(fields)
            booking["raw_json"] = raw
            stats["extracted"] += 1
        except Exception as e:  # noqa: BLE001 - Fehler wird als Buchung mit Status 'fehler' sichtbar
            booking["error"] = str(e)
            booking["status"] = "fehler"
            stats["errors"] += 1
        _id, status = db.upsert_booking(conn, booking, cfg.confidence_threshold)
        if status == "duplikat":
            stats["duplicates"] += 1
    db.set_meta(conn, "last_sync_at", datetime.now(timezone.utc).isoformat(timespec="seconds"))
    return stats


def reextract_booking(conn, cfg: Config, paperless: PaperlessClient, llm: LlmClient, booking_id: int) -> dict[str, Any]:
    """KI-Auswertung für eine vorhandene Buchung erneut laufen lassen.

    Manuelle Eingaben bleiben erhalten: Notizen, Bezahlt-Status und ein
    bereits gesetztes Konto werden nicht überschrieben; freigegebene/
    exportierte Buchungen behalten ihren Status.
    """
    booking = db.get_booking(conn, booking_id)
    if not booking:
        raise ValueError("Buchung nicht gefunden")
    if not booking.get("paperless_id"):
        raise ValueError("Keine Paperless-Verknüpfung – manuelle Buchung kann nicht per KI neu ausgewertet werden")
    detail = paperless.document_detail(int(booking["paperless_id"]))
    title = detail.get("title") or booking.get("title") or ""
    text = (detail.get("content") or "").strip()
    if len(text) < 80 and cfg.vision_model:
        thumb = paperless.download_thumbnail_b64(int(booking["paperless_id"]))
        if not thumb:
            raise ExtractionError("Kein OCR-Text und kein Vorschaubild für Vision verfügbar")
        fields, raw = _extract_from_vision(llm, thumb, cfg.vision_model)
    else:
        fields, raw = _extract_from_text(llm, title, text)
    if booking.get("konto"):
        fields["konto"] = booking["konto"]  # manuell gesetztes Konto nicht plattmachen
    fields.pop("notes", None)
    fields.pop("paid_at", None)
    updated = db.apply_extraction(conn, booking_id, fields, raw)
    if booking["status"] in ("fehler", "unsicher", "neu"):
        new_status = "bereit" if (fields.get("confidence") or 0) >= cfg.confidence_threshold else "unsicher"
        updated = db.set_status(conn, booking_id, new_status)
    return updated or {}


ALLOWED_ATTACHMENT_TYPES = ("application/pdf", "image/jpeg", "image/png", "image/tiff", "image/webp")


def extract_attachments(raw_bytes: bytes) -> list[dict[str, Any]]:
    """Anhänge aus einer .eml (rein, testbar ohne IMAP-Server)."""
    msg = BytesParser(policy=policy.default).parsebytes(raw_bytes)
    out: list[dict[str, Any]] = []
    for part in msg.walk():
        filename = part.get_filename()
        if not filename:
            continue
        ctype = (part.get_content_type() or "").lower()
        if ctype not in ALLOWED_ATTACHMENT_TYPES and not filename.lower().endswith((".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp")):
            continue
        payload = part.get_payload(decode=True)
        if payload:
            out.append({"filename": filename, "content": payload, "content_type": ctype})
    return out


def _imap_connect(cfg: Config):
    server = (
        imaplib.IMAP4_SSL(cfg.imap_host, cfg.imap_port)
        if cfg.imap_tls
        else imaplib.IMAP4(cfg.imap_host, cfg.imap_port)
    )
    server.login(cfg.imap_user, cfg.imap_password)
    return server


def test_imap_connection(cfg: Config) -> dict[str, Any]:
    """Nur Login testen (Verbindungs-Button in der UI), nichts abholen."""
    if not cfg.imap_enabled:
        return {"ok": False, "error": "E-Mail-Sammler ist deaktiviert (IMAP_ENABLED aus) – zum Testen erst einschalten"}
    if not cfg.imap_host or not cfg.imap_user:
        return {"ok": False, "error": "IMAP-Host oder Benutzer fehlt"}
    server = None
    try:
        server = _imap_connect(cfg)
        typ, _data = server.select(cfg.imap_folder or "INBOX")
        return {"ok": typ == "OK", "folder": cfg.imap_folder or "INBOX", "host": cfg.imap_host}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}
    finally:
        if server is not None:
            try:
                server.logout()
            except Exception:  # noqa: BLE001
                pass


def sync_imap(cfg: Config, paperless: PaperlessClient, limit: int = 50) -> dict[str, Any]:
    """Ungesene Mails aus dem Belege-Postfach nach Paperless kippen (Anhänge)."""
    if not cfg.imap_enabled:
        return {"ok": False, "error": "IMAP_ENABLED=0 – E-Mail-Sammler ist aus", "uploaded": 0}
    stats: dict[str, Any] = {"ok": True, "mails": 0, "uploaded": 0, "errors": 0}
    server = None
    try:
        server = _imap_connect(cfg)
        server.select(cfg.imap_folder)
        _typ, data = server.search(None, "UNSEEN")
        uids = (data[0].split() if data and data[0] else [])[:limit]
        for uid in uids:
            stats["mails"] += 1
            _t, fetched = server.fetch(uid, "(RFC822)")
            if not fetched or not fetched[0]:
                continue
            raw = fetched[0][1]
            for att in extract_attachments(raw):
                try:
                    paperless.upload(att["filename"], att["content"])
                    stats["uploaded"] += 1
                except Exception:  # noqa: BLE001
                    stats["errors"] += 1
            server.store(uid, "+FLAGS", "\\Seen")
    except Exception as e:  # noqa: BLE001
        stats["ok"] = False
        stats["error"] = str(e)
    finally:
        if server is not None:
            try:
                server.logout()
            except Exception:  # noqa: BLE001
                pass
    return stats


_DATE_ALIASES = ["order date", "bestelldatum", "kaufdatum", "datum", "date", "orderdate"]
_AMOUNT_ALIASES = ["total oido", "order total", "grand total", "betrag", "gesamt", "total", "amount", "kaufpreis", "preis"]
_VENDOR_ALIASES = ["store", "shop", "verkäufer", "verkaeufer", "vendor", "anbieter", "plattform", "website"]
_DESC_ALIASES = ["title", "titel", "item", "product name", "produkt", "artikel", "beschreibung"]
_ID_ALIASES = ["order id", "orderid", "bestellnummer", "bestellnr", "order-number", "order number"]


def _norm_header(h: str) -> str:
    return (
        h.strip().lower()
        .replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    )


def _pick(row: dict[str, str], aliases: list[str]) -> Optional[str]:
    norm = {_norm_header(k): (v.strip() if isinstance(v, str) else v) for k, v in row.items() if k}
    for a in aliases:
        if a in norm and norm[a]:
            return str(norm[a])
    return None


def parse_orders_csv(raw: bytes, source_hint: str = "csv") -> list[dict[str, Any]]:
    """Amazon-/eBay-Bestell-CSVs mit heuristischer Spaltenzuordnung einlesen."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    first_line = text.splitlines()[0] if text.splitlines() else ""
    delimiter = ";" if first_line.count(";") > first_line.count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    rows: list[dict[str, Any]] = []
    for row in reader:
        amount_raw = _pick(row, _AMOUNT_ALIASES)
        amount = parse_de_amount(amount_raw)
        if amount is None:
            continue
        vendor = _pick(row, _VENDOR_ALIASES)
        source = source_hint
        hay = f"{vendor or ''} {' '.join(str(v) for v in row.values())}".lower()
        if "amazon" in hay:
            source = "amazon"
        elif "ebay" in hay:
            source = "ebay"
        date_raw = _pick(row, _DATE_ALIASES) or ""
        iso_date = None
        for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%m/%d/%Y", "%Y-%m-%d %H:%M:%S"):
            try:
                iso_date = datetime.strptime(date_raw[:19] if fmt.endswith("%S") else date_raw[:10], fmt).date().isoformat()
                break
            except ValueError:
                continue
        rows.append(
            {
                "source": source,
                "external_id": _pick(row, _ID_ALIASES),
                "order_date": iso_date,
                "vendor": vendor,
                "description": _pick(row, _DESC_ALIASES),
                "amount": float(amount),
                "raw_json": json.dumps({k: v for k, v in row.items() if k}, ensure_ascii=False),
            }
        )
    return rows
