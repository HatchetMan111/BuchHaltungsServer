"""SQLite-Datenbank: Buchungen (aus Paperless extrahiert) + Bestell-Importe.

Eine SQLite-Datei im Dashboard-Volume reicht für die Buchhaltungsmenge
eines Kleinbetriebs völlig — Backup = Datei kopieren.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import date, datetime, timezone
from typing import Any, Iterable, Optional


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: str) -> sqlite3.Connection:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    paperless_id INTEGER UNIQUE,
    content_hash TEXT,
    source TEXT NOT NULL DEFAULT 'paperless',
    title TEXT,
    vendor TEXT,
    doc_date TEXT,
    invoice_no TEXT,
    amount_gross REAL,
    amount_net REAL,
    vat_rate REAL,
    vat_amount REAL,
    due_date TEXT,
    category TEXT,
    konto TEXT,
    document_type TEXT,
    direction TEXT NOT NULL DEFAULT 'ausgabe',
    notes TEXT,
    paid_at TEXT,
    confidence REAL,
    status TEXT NOT NULL DEFAULT 'neu',
    duplicate_of INTEGER,
    raw_json TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    approved_at TEXT,
    exported_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_bookings_status ON bookings(status);
CREATE INDEX IF NOT EXISTS idx_bookings_hash ON bookings(content_hash);
CREATE INDEX IF NOT EXISTS idx_bookings_vendor_inv ON bookings(vendor, invoice_no);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL DEFAULT 'csv',
    external_id TEXT,
    order_date TEXT,
    vendor TEXT,
    description TEXT,
    amount REAL,
    matched_booking_id INTEGER,
    raw_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_orders_ext ON orders(source, external_id);

CREATE TABLE IF NOT EXISTS meta (
    k TEXT PRIMARY KEY,
    v TEXT
);
"""


# Spalten, die in älteren DB-Ständen fehlen können (Migration per ALTER TABLE)
_MIGRATION_COLUMNS = {
    "direction": "TEXT NOT NULL DEFAULT 'ausgabe'",
    "notes": "TEXT",
    "paid_at": "TEXT",
}


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    existing = {r["name"] for r in conn.execute("PRAGMA table_info(bookings)").fetchall()}
    for col, ddl in _MIGRATION_COLUMNS.items():
        if col not in existing:
            conn.execute(f"ALTER TABLE bookings ADD COLUMN {col} {ddl}")
    conn.commit()


def set_meta(conn: sqlite3.Connection, k: str, v: str) -> None:
    conn.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))
    conn.commit()


def get_meta(conn: sqlite3.Connection, k: str, default: str = "") -> str:
    row = conn.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return row["v"] if row else default


def _norm_inv(vendor: Optional[str], invoice_no: Optional[str]) -> tuple[str, str]:
    return ((vendor or "").strip().lower(), (invoice_no or "").strip().lower())


def find_duplicate(
    conn: sqlite3.Connection, content_hash: Optional[str], vendor: Optional[str], invoice_no: Optional[str]
) -> Optional[int]:
    if content_hash:
        row = conn.execute(
            "SELECT id FROM bookings WHERE content_hash=? AND status!='abgelehnt' LIMIT 1", (content_hash,)
        ).fetchone()
        if row:
            return int(row["id"])
    v, inv = _norm_inv(vendor, invoice_no)
    if v and inv:
        rows = conn.execute(
            "SELECT id, vendor, invoice_no FROM bookings WHERE status NOT IN ('abgelehnt','duplikat') "
            "AND invoice_no IS NOT NULL AND invoice_no!=''"
        ).fetchall()
        for r in rows:
            if _norm_inv(r["vendor"], r["invoice_no"]) == (v, inv):
                return int(r["id"])
    return None


BOOKING_FIELDS = [
    "paperless_id", "content_hash", "source", "title", "vendor", "doc_date", "invoice_no",
    "amount_gross", "amount_net", "vat_rate", "vat_amount", "due_date", "category", "konto",
    "document_type", "direction", "notes", "paid_at", "confidence", "status", "duplicate_of",
    "raw_json", "error",
]


def upsert_booking(conn: sqlite3.Connection, data: dict[str, Any], confidence_threshold: float = 0.80) -> tuple[int, str]:
    """Legt eine Buchung an oder findet das vorhandene Original (Duplikat).

    Rückgabe: (id, status). Status 'duplikat' wenn gleicher Hash oder
    gleiche Lieferant+Rechnungsnr.-Kombination schon existiert.
    """
    now = _now()
    if data.get("paperless_id") is not None:
        row = conn.execute("SELECT id, status FROM bookings WHERE paperless_id=?", (data["paperless_id"],)).fetchone()
        if row:
            return int(row["id"]), str(row["status"])

    dup_of = find_duplicate(conn, data.get("content_hash"), data.get("vendor"), data.get("invoice_no"))
    status = data.get("status") or ""
    if dup_of:
        status = "duplikat"
    elif not status:
        if data.get("error"):
            status = "fehler"
        elif (data.get("confidence") or 0) < confidence_threshold:
            status = "unsicher"
        else:
            status = "bereit"

    cols = [c for c in BOOKING_FIELDS if c != "status"]
    vals = {c: data.get(c) for c in cols}
    vals["source"] = data.get("source") or "paperless"  # NOT NULL-Spalte: nie None einfügen
    vals["direction"] = data["direction"] if data.get("direction") in ("ausgabe", "einahme") else "ausgabe"
    vals["status"] = status
    vals["duplicate_of"] = dup_of if dup_of else data.get("duplicate_of")
    all_cols = cols + ["status", "created_at", "updated_at"]
    vals["created_at"] = now
    vals["updated_at"] = now
    placeholders = ",".join("?" for _ in all_cols)
    cur = conn.execute(
        f"INSERT INTO bookings ({','.join(all_cols)}) VALUES ({placeholders})",
        [vals.get(c) for c in all_cols],
    )
    conn.commit()
    return int(cur.lastrowid), status


def get_booking(conn: sqlite3.Connection, booking_id: int) -> Optional[dict[str, Any]]:
    row = conn.execute("SELECT * FROM bookings WHERE id=?", (booking_id,)).fetchone()
    return dict(row) if row else None


EDITABLE_FIELDS = [
    "title", "vendor", "doc_date", "invoice_no", "amount_gross", "amount_net", "vat_rate",
    "vat_amount", "due_date", "category", "konto", "document_type", "direction", "notes",
    "paid_at", "confidence",
]


def apply_extraction(conn: sqlite3.Connection, booking_id: int, fields: dict[str, Any], raw_json: str) -> Optional[dict[str, Any]]:
    """Ergebnis einer (erneuten) KI-Auswertung übernehmen; Fehler/Raw mitschreiben."""
    data = {k: v for k, v in fields.items() if k in EDITABLE_FIELDS}
    data["raw_json"] = raw_json
    data["error"] = None
    assignments = ",".join(f"{k}=?" for k in data)
    conn.execute(
        f"UPDATE bookings SET {assignments}, updated_at=? WHERE id=?",
        [*data.values(), _now(), booking_id],
    )
    conn.commit()
    return get_booking(conn, booking_id)


def update_booking(conn: sqlite3.Connection, booking_id: int, fields: dict[str, Any]) -> Optional[dict[str, Any]]:
    data = {k: v for k, v in fields.items() if k in EDITABLE_FIELDS}
    if data:
        assignments = ",".join(f"{k}=?" for k in data)
        conn.execute(
            f"UPDATE bookings SET {assignments}, updated_at=? WHERE id=?",
            [*data.values(), _now(), booking_id],
        )
        conn.commit()
    return get_booking(conn, booking_id)


def set_status(conn: sqlite3.Connection, booking_id: int, status: str) -> Optional[dict[str, Any]]:
    extra = ""
    params: list[Any] = [status]
    if status == "freigegeben":
        extra += ", approved_at=?"
        params.append(_now())
    if status == "exportiert":
        extra += ", exported_at=?"
        params.append(_now())
    params.append(_now())
    params.append(booking_id)
    conn.execute(f"UPDATE bookings SET status=?{extra}, updated_at=? WHERE id=?", params)
    conn.commit()
    return get_booking(conn, booking_id)


def list_bookings(
    conn: sqlite3.Connection, status: Optional[str] = None, q: Optional[str] = None, limit: int = 300
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM bookings WHERE 1=1"
    params: list[Any] = []
    if status:
        sql += " AND status=?"
        params.append(status)
    if q:
        sql += " AND (vendor LIKE ? OR invoice_no LIKE ? OR title LIKE ? OR category LIKE ?)"
        like = f"%{q}%"
        params += [like, like, like, like]
    sql += " ORDER BY COALESCE(doc_date, substr(created_at,1,10)) DESC, id DESC LIMIT ?"
    params.append(limit)
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def bookings_for_export(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM bookings WHERE status IN ('freigegeben','exportiert') ORDER BY doc_date, id"
        ).fetchall()
    ]


def summary(conn: sqlite3.Connection) -> dict[str, Any]:
    counts = {
        r["status"]: r["c"]
        for r in conn.execute("SELECT status, COUNT(*) AS c FROM bookings GROUP BY status").fetchall()
    }
    today = date.today().isoformat()
    month_start = today[:8] + "01"
    row = conn.execute(
        "SELECT COALESCE(SUM(amount_gross),0) AS s FROM bookings WHERE doc_date>=? "
        "AND status NOT IN ('abgelehnt','duplikat','fehler')",
        (month_start,),
    ).fetchone()
    overdue = conn.execute(
        "SELECT COUNT(*) AS c FROM bookings WHERE due_date IS NOT NULL AND due_date<? "
        "AND status IN ('bereit','freigegeben')",
        (today,),
    ).fetchone()["c"]
    monthly = [
        {"month": r["m"], "total": r["s"]}
        for r in conn.execute(
            "SELECT substr(doc_date,1,7) AS m, COALESCE(SUM(amount_gross),0) AS s FROM bookings "
            "WHERE doc_date IS NOT NULL AND status NOT IN ('abgelehnt','duplikat','fehler') "
            "GROUP BY m ORDER BY m DESC LIMIT 6"
        ).fetchall()
    ][::-1]
    open_orders = conn.execute("SELECT COUNT(*) AS c FROM orders WHERE matched_booking_id IS NULL").fetchone()["c"]

    # --- Selbständigen-Sicht: Einnahmen/Ausgaben, USt-Vorschau, offene Posten ---
    def _sum(sql: str, params: tuple = ()) -> float:
        r = conn.execute(sql, params).fetchone()
        return float(r["s"] or 0) if r else 0.0

    active = "status NOT IN ('abgelehnt','duplikat','fehler')"
    einnahmen_month = _sum(
        f"SELECT COALESCE(SUM(amount_gross),0) AS s FROM bookings WHERE doc_date>=? AND direction='einahme' AND {active}",
        (month_start,),
    )
    ausgaben_month = _sum(
        f"SELECT COALESCE(SUM(amount_gross),0) AS s FROM bookings WHERE doc_date>=? AND direction='ausgabe' AND {active}",
        (month_start,),
    )
    einnahmen_vat = _sum(
        f"SELECT COALESCE(SUM(vat_amount),0) AS s FROM bookings WHERE doc_date>=? AND direction='einahme' AND {active}",
        (month_start,),
    )
    ausgaben_vat = _sum(
        f"SELECT COALESCE(SUM(vat_amount),0) AS s FROM bookings WHERE doc_date>=? AND direction='ausgabe' AND {active}",
        (month_start,),
    )
    kleinunternehmer = get_meta(conn, "kleinunternehmer", "0") == "1"
    ust_zahllast = 0.0 if kleinunternehmer else round(einnahmen_vat - ausgaben_vat, 2)
    open_payables = _sum(
        "SELECT COALESCE(SUM(amount_gross),0) AS s FROM bookings WHERE direction='ausgabe' "
        "AND status='freigegeben' AND paid_at IS NULL"
    )
    return {
        "counts": counts,
        "total": sum(counts.values()),
        "month_gross": float(row["s"] or 0),
        "overdue": int(overdue),
        "monthly": monthly,
        "open_orders": int(open_orders),
        "last_sync_at": get_meta(conn, "last_sync_at", ""),
        "last_imap_at": get_meta(conn, "last_imap_at", ""),
        "einnahmen_month": einnahmen_month,
        "ausgaben_month": ausgaben_month,
        "ueberschuss_month": round(einnahmen_month - ausgaben_month, 2),
        "einnahmen_vat_month": einnahmen_vat,
        "ausgaben_vat_month": ausgaben_vat,
        "ust_zahllast_month": ust_zahllast,
        "kleinunternehmer": kleinunternehmer,
        "open_payables": open_payables,
    }


def eur_year(conn: sqlite3.Connection, year: int) -> list[dict[str, Any]]:
    """EÜR-Aggregate eines Jahres: Summen je Richtung+Kategorie (freigegebene Buchungen)."""
    rows = conn.execute(
        "SELECT direction, COALESCE(category,'Sonstiges') AS category, "
        "COALESCE(SUM(amount_gross),0) AS gross, COALESCE(SUM(amount_net),0) AS net, "
        "COALESCE(SUM(vat_amount),0) AS vat, COUNT(*) AS c FROM bookings "
        "WHERE status IN ('freigegeben','exportiert') AND doc_date LIKE ? "
        "GROUP BY direction, category ORDER BY direction, category",
        (f"{year}-%",),
    ).fetchall()
    return [
        {
            "direction": r["direction"] or "ausgabe",
            "category": r["category"],
            "gross": float(r["gross"] or 0),
            "net": float(r["net"] or 0),
            "vat": float(r["vat"] or 0),
            "count": int(r["c"]),
        }
        for r in rows
    ]


def insert_orders(conn: sqlite3.Connection, rows: Iterable[dict[str, Any]]) -> int:
    now = _now()
    inserted = 0
    for r in rows:
        if r.get("external_id"):
            exists = conn.execute(
                "SELECT id FROM orders WHERE source=? AND external_id=?", (r.get("source", "csv"), r["external_id"])
            ).fetchone()
            if exists:
                continue
        conn.execute(
            "INSERT INTO orders (source, external_id, order_date, vendor, description, amount, raw_json, created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                r.get("source", "csv"), r.get("external_id"), r.get("order_date"), r.get("vendor"),
                r.get("description"), r.get("amount"), r.get("raw_json", ""), now,
            ),
        )
        inserted += 1
    conn.commit()
    match_orders(conn)
    return inserted


def list_orders(conn: sqlite3.Connection, limit: int = 200) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in conn.execute("SELECT * FROM orders ORDER BY order_date DESC, id DESC LIMIT ?", (limit,)).fetchall()
    ]


def _parse_iso(d: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat((d or "")[:10]) if d else None
    except ValueError:
        return None


def match_orders(conn: sqlite3.Connection) -> int:
    """Matcht Import-Bestellungen (Amazon/eBay) auf Buchungen per Betrag ±14 Tage."""
    matched = 0
    orders = conn.execute("SELECT * FROM orders WHERE matched_booking_id IS NULL").fetchall()
    bookings = conn.execute(
        "SELECT id, amount_gross, doc_date, vendor FROM bookings "
        "WHERE amount_gross IS NOT NULL AND status NOT IN ('abgelehnt','duplikat','fehler')"
    ).fetchall()
    for o in orders:
        odate = _parse_iso(o["order_date"])
        for b in bookings:
            if abs(float(b["amount_gross"]) - float(o["amount"] or 0)) > 0.015:
                continue
            bdate = _parse_iso(b["doc_date"])
            if odate and bdate and abs((odate - bdate).days) > 14:
                continue
            conn.execute("UPDATE orders SET matched_booking_id=? WHERE id=?", (b["id"], o["id"]))
            matched += 1
            break
    conn.commit()
    return matched
