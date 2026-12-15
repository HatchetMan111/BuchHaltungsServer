"""Manuelle Nacharbeit + Selbständigen-Features (Einnahmen, EÜR, USt, §19)."""
import sqlite3
from datetime import date

from fastapi.testclient import TestClient

from app import db, exporter
from app.extractor import normalize_extraction
from app.main import create_app
from conftest import FakeLLM, FakePaperless, make_docs


def make_client(cfg):
    return TestClient(create_app(cfg, FakePaperless(make_docs()), FakeLLM()))


def test_normalize_einnahme_direction_and_konto():
    out = normalize_extraction(
        {"document_type": "ausgangsrechnung", "amount_gross": 1190.0, "category": ""}
    )
    assert out["direction"] == "einahme"
    assert out["konto"] == "3000"


def test_normalize_konto_suggestion_ausgabe():
    out = normalize_extraction({"category": "Waren/Material", "amount_gross": 119.0, "vat_rate": 19})
    assert out["direction"] == "ausgabe"
    assert out["konto"] == "3200"


def test_manual_create_api(cfg):
    client = make_client(cfg)
    r = client.post(
        "/api/bookings",
        json={
            "vendor": "Stadtwerke", "doc_date": "2026-11-20", "invoice_no": "SW-9",
            "amount_gross": "119,00", "amount_net": "100,00", "vat_rate": "19 %",
            "category": "Energie", "notes": "Abschlag November",
        },
    )
    assert r.status_code == 201
    b = r.json()
    assert b["source"] == "manuell"
    assert b["status"] == "bereit"
    assert b["amount_gross"] == 119.0
    assert b["vat_rate"] == 19.0
    assert b["notes"] == "Abschlag November"

    # Gleiche Lieferant+Rechnungsnr. von Hand → Duplikat-Schutz greift auch manuell
    r2 = client.post(
        "/api/bookings",
        json={"vendor": "Stadtwerke", "doc_date": "2026-11-21", "invoice_no": "SW-9", "amount_gross": 119.0},
    )
    assert r2.json()["status"] == "duplikat"


def test_manual_incomplete_is_unsicher(cfg):
    client = make_client(cfg)
    r = client.post("/api/bookings", json={"vendor": "Nur ein Name"})
    assert r.json()["status"] == "unsicher"


def test_reextract_preserves_manual_edits(cfg):
    client = make_client(cfg)
    conn = client.app.state.conn
    bid, _ = db.upsert_booking(
        conn,
        {
            "paperless_id": 1, "content_hash": "hx", "source": "paperless", "title": "Alt",
            "vendor": "Falscher Name", "konto": "4900", "notes": "Rückfrage offen",
            "paid_at": "2026-11-04", "status": "bereit", "confidence": 0.5,
        },
    )
    r = client.post(f"/api/bookings/{bid}/reextract")
    assert r.status_code == 200
    b = r.json()
    assert b["vendor"] == "Müller GmbH"      # KI hat neu extrahiert
    assert b["konto"] == "4900"              # manuelles Konto bleibt
    assert b["notes"] == "Rückfrage offen"   # Notizen bleiben
    assert b["paid_at"] == "2026-11-04"      # Bezahlt-Status bleibt


def test_reextract_manual_booking_rejected(cfg):
    client = make_client(cfg)
    r = client.post(
        "/api/bookings",
        json={"vendor": "Handladen", "doc_date": "2026-11-01", "amount_gross": 10.0},
    )
    bid = r.json()["id"]
    assert client.post(f"/api/bookings/{bid}/reextract").status_code == 400


def _month_day(day: int) -> str:
    t = date.today()
    return f"{t.year:04d}-{t.month:02d}-{day:02d}"


def test_ust_summary_and_kleinunternehmer(conn, cfg):
    db.upsert_booking(conn, {
        "source": "manuell", "vendor": "Kunde A", "doc_date": _month_day(3),
        "invoice_no": "E-1", "amount_gross": 1190.0, "amount_net": 1000.0,
        "vat_rate": 19.0, "vat_amount": 190.0, "direction": "einahme",
        "category": "Erlöse", "status": "freigegeben",
    })
    db.upsert_booking(conn, {
        "source": "manuell", "vendor": "Lieferant B", "doc_date": _month_day(4),
        "invoice_no": "L-1", "amount_gross": 119.0, "amount_net": 100.0,
        "vat_rate": 19.0, "vat_amount": 19.0, "direction": "ausgabe",
        "category": "Waren/Material", "status": "freigegeben",
    })
    s = db.summary(conn)
    assert s["einnahmen_month"] == 1190.0
    assert s["ausgaben_month"] == 119.0
    assert s["ueberschuss_month"] == 1071.0
    assert s["ust_zahllast_month"] == 171.0
    assert s["kleinunternehmer"] is False

    client = make_client(cfg)
    # gleiche DB wie conn? cfg zeigt auf dieselbe Datei – App sieht die Buchungen
    r = client.patch("/api/settings", json={"kleinunternehmer": True})
    assert r.json()["kleinunternehmer"] is True
    s2 = client.get("/api/summary").json()
    assert s2["kleinunternehmer"] is True
    assert s2["ust_zahllast_month"] == 0.0


def test_eur_year_and_csv(conn):
    y = date.today().year
    db.upsert_booking(conn, {
        "source": "manuell", "vendor": "Kunde A", "doc_date": f"{y}-03-03",
        "amount_gross": 1190.0, "amount_net": 1000.0, "vat_amount": 190.0,
        "direction": "einahme", "category": "Erlöse", "status": "exportiert",
    })
    db.upsert_booking(conn, {
        "source": "manuell", "vendor": "Lieferant B", "doc_date": f"{y}-03-04",
        "amount_gross": 119.0, "amount_net": 100.0, "vat_amount": 19.0,
        "direction": "ausgabe", "category": "Waren/Material", "status": "freigegeben",
    })
    rows = db.eur_year(conn, y)
    assert {(r["direction"], r["category"]) for r in rows} == {("einahme", "Erlöse"), ("ausgabe", "Waren/Material")}
    text = exporter.eur_csv(rows, y)
    assert "EÜR" in text
    assert "Überschuss" in text
    assert "1190,00" in text
    assert "1071,00" in text


def test_eur_export_endpoint(cfg):
    client = make_client(cfg)
    conn = client.app.state.conn
    y = date.today().year
    db.upsert_booking(conn, {
        "source": "manuell", "vendor": "Kunde A", "doc_date": f"{y}-01-15",
        "amount_gross": 59.5, "direction": "einahme", "category": "Erlöse", "status": "freigegeben",
    })
    r = client.get(f"/api/export-eur.csv?year={y}")
    assert r.status_code == 200
    assert "Einnahme" in r.content.decode("utf-8-sig")


def test_paid_status_and_open_payables(conn, cfg):
    bid, _ = db.upsert_booking(conn, {
        "source": "manuell", "vendor": "Lieferant", "doc_date": _month_day(2),
        "amount_gross": 119.0, "status": "freigegeben", "direction": "ausgabe",
    })
    assert db.summary(conn)["open_payables"] == 119.0
    client = make_client(cfg)
    client.patch(f"/api/bookings/{bid}", json={"paid_at": "2026-12-01"})
    assert db.summary(conn)["open_payables"] == 0.0
    assert client.get(f"/api/bookings/{bid}").json()["paid_at"] == "2026-12-01"


def test_migration_old_schema(tmp_path):
    path = str(tmp_path / "old.db")
    # Realistisches Altschema: aktuelles Schema erzeugen, dann die drei neuen
    # Spalten wieder entfernen (Stand vor Direction/Notes/Paid).
    conn0 = db.connect(path)
    db.init_db(conn0)
    for col in ("direction", "notes", "paid_at"):
        conn0.execute(f"ALTER TABLE bookings DROP COLUMN {col}")
    conn0.execute(
        "INSERT INTO bookings (paperless_id, source, status, created_at, updated_at) "
        "VALUES (5, 'paperless', 'bereit', '2026-11-01T00:00:00+00:00', '2026-11-01T00:00:00+00:00')"
    )
    conn0.commit(); conn0.close()

    conn = db.connect(path)
    db.init_db(conn)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(bookings)").fetchall()}
    assert {"direction", "notes", "paid_at"} <= cols
    row = conn.execute("SELECT direction FROM bookings WHERE paperless_id=5").fetchone()
    assert row["direction"] == "ausgabe"
    conn.close()
