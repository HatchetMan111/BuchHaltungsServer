from app import db


def booking(**kw):
    base = {
        "paperless_id": 1,
        "content_hash": "h1",
        "source": "paperless",
        "title": "Rechnung",
        "vendor": "Müller GmbH",
        "doc_date": "2026-11-03",
        "invoice_no": "RE-100",
        "amount_gross": 119.0,
        "amount_net": 100.0,
        "vat_rate": 19.0,
        "vat_amount": 19.0,
        "category": "Waren/Material",
        "confidence": 0.97,
    }
    base.update(kw)
    return base


def test_upsert_ready_and_idempotent(conn):
    _id1, st1 = db.upsert_booking(conn, booking())
    _id2, st2 = db.upsert_booking(conn, booking())  # gleiche paperless_id
    assert _id1 == _id2
    assert st1 == st2 == "bereit"
    assert db.summary(conn)["total"] == 1


def test_low_confidence_is_unsicher(conn):
    _id, st = db.upsert_booking(conn, booking(confidence=0.4))
    assert st == "unsicher"


def test_duplicate_by_hash(conn):
    db.upsert_booking(conn, booking())
    _id, st = db.upsert_booking(conn, booking(paperless_id=2, invoice_no="RE-101"))
    assert st == "duplikat"


def test_duplicate_by_vendor_and_invoice_no(conn):
    db.upsert_booking(conn, booking())
    _id, st = db.upsert_booking(
        conn, booking(paperless_id=3, content_hash="anderer-hash", vendor="müller gmbh", invoice_no=" re-100 ")
    )
    assert st == "duplikat"


def test_error_status(conn):
    _id, st = db.upsert_booking(conn, booking(error="kaputt", confidence=None))
    assert st == "fehler"


def test_approve_and_export_flow(conn):
    bid, _ = db.upsert_booking(conn, booking())
    assert db.set_status(conn, bid, "freigegeben")["approved_at"]
    rows = db.bookings_for_export(conn)
    assert [r["id"] for r in rows] == [bid]
    assert db.set_status(conn, bid, "exportiert")["exported_at"]


def test_update_editable_only(conn):
    bid, _ = db.upsert_booking(conn, booking())
    updated = db.update_booking(conn, bid, {"vendor": "Müller GmbH & Co", "status": "freigegeben", "evil": "x"})
    assert updated["vendor"] == "Müller GmbH & Co"
    assert updated["status"] == "bereit"  # status nur über set_status


def test_summary_overdue_and_month(conn):
    db.upsert_booking(conn, booking(paperless_id=1, doc_date="2026-11-03", due_date="2020-01-01"))
    s = db.summary(conn)
    assert s["overdue"] == 1
    assert s["month_gross"] == 0.0  # November 2026 ist nicht der aktuelle Monat
    assert s["monthly"][0]["month"] == "2026-11"
