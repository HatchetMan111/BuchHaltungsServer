"""Export freigegebener Buchungen als DATEV-nahe CSV (Buchungsstapel).

Format: Semikolon, Dezimalkomma, Datum TT.MM.JJJJ — die Spalten sind so
gewählt, dass der Steuerberater sie direkt in DATEV/Lexoffice/sevdesk
übernehmen kann. Die finale Kontenzuordnung (Konto/Gegenkonto) wird mit
dem Steuerberater abgestimmt; hier ist sie editierbar pro Buchung.
"""
from __future__ import annotations

import csv
import io
from typing import Any

COLUMNS = [
    "Belegdatum", "Konto", "Gegenkonto", "Rechnungsnummer", "Buchungstext",
    "Richtung", "Lieferant/Kunde", "Bruttobetrag", "MwStSatz", "Nettobetrag", "MwStBetrag",
    "Faelligkeit", "Kategorie", "BezahltAm", "PaperlessID",
]


def _fmt_amount(v: Any) -> str:
    if v is None:
        return ""
    return f"{float(v):.2f}".replace(".", ",")


def _fmt_date(iso: Any) -> str:
    s = str(iso or "")[:10]
    parts = s.split("-")
    if len(parts) == 3 and len(parts[0]) == 4:
        return f"{parts[2]}.{parts[1]}.{parts[0]}"
    return s


def _booking_text(b: dict[str, Any]) -> str:
    kind = b.get("document_type") or "Beleg"
    return f"{kind.capitalize()} {b.get('invoice_no') or ''}".strip()


def to_datev_csv(bookings: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(COLUMNS)
    for b in bookings:
        writer.writerow(
            [
                _fmt_date(b.get("doc_date")),
                b.get("konto") or "",
                "",  # Gegenkonto: pro Buchung editierbar, sonst leer (Bank/OP setzen)
                b.get("invoice_no") or "",
                _booking_text(b),
                "Einnahme" if b.get("direction") == "einahme" else "Ausgabe",
                b.get("vendor") or "",
                _fmt_amount(b.get("amount_gross")),
                _fmt_amount(b.get("vat_rate")),
                _fmt_amount(b.get("amount_net")),
                _fmt_amount(b.get("vat_amount")),
                _fmt_date(b.get("due_date")),
                b.get("category") or "",
                _fmt_date(b.get("paid_at")),
                b.get("paperless_id") or "",
            ]
        )
    return buf.getvalue()


def _fmt(v: Any) -> str:
    return f"{float(v or 0):.2f}".replace(".", ",")


def eur_csv(aggregates: list[dict[str, Any]], year: int) -> str:
    """EÜR-Jahresliste für Selbständige: Summen je Richtung+Kategorie."""
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    w.writerow([f"EÜR {year} – BuchhaltungsAssistant"])
    w.writerow(["Richtung", "Kategorie", "Anzahl", "Netto", "MwSt", "Brutto"])
    total_ein = total_aus = 0.0
    for a in aggregates:
        w.writerow(
            [
                "Einnahme" if a["direction"] == "einahme" else "Ausgabe",
                a["category"], a["count"], _fmt(a["net"]), _fmt(a["vat"]), _fmt(a["gross"]),
            ]
        )
        if a["direction"] == "einahme":
            total_ein += a["gross"]
        else:
            total_aus += a["gross"]
    w.writerow([])
    w.writerow(["Summe Einnahmen (brutto)", "", "", "", "", _fmt(total_ein)])
    w.writerow(["Summe Ausgaben (brutto)", "", "", "", "", _fmt(total_aus)])
    w.writerow(["Überschuss (Einnahmen - Ausgaben)", "", "", "", "", _fmt(total_ein - total_aus)])
    return buf.getvalue()
