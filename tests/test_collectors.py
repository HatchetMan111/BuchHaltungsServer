from email.message import EmailMessage

from app import collectors, db
from conftest import FakeLLM, FakePaperless, make_docs


def test_sync_paperless_end_to_end(conn, cfg):
    paperless = FakePaperless(make_docs())
    stats = collectors.sync_paperless(conn, cfg, paperless, FakeLLM())
    assert stats["new"] == 3
    assert stats["extracted"] == 3
    assert stats["duplicates"] == 1  # Doc 2 = gleicher Hash wie Doc 1

    rows = db.list_bookings(conn)
    by_status = {}
    for r in rows:
        by_status.setdefault(r["status"], []).append(r)
    assert len(by_status["bereit"]) == 1
    assert by_status["bereit"][0]["vendor"] == "Müller GmbH"
    assert by_status["bereit"][0]["amount_gross"] == 119.0
    assert len(by_status["unsicher"]) == 1
    assert len(by_status["duplikat"]) == 1

    # Zweiter Sync: alles schon bekannt, nichts Neues
    stats2 = collectors.sync_paperless(conn, cfg, paperless, FakeLLM())
    assert stats2["new"] == 0
    assert db.summary(conn)["total"] == 3


def test_extract_attachments_from_eml():
    msg = EmailMessage()
    msg["Subject"] = "Ihre Rechnung"
    msg.set_content("Hallo, Rechnung im Anhang.")
    msg.add_attachment(b"%PDF-fake-content", maintype="application", subtype="pdf", filename="rechnung.pdf")
    msg.add_attachment(b"textcontent", maintype="text", subtype="plain", filename="notiz.txt")

    atts = collectors.extract_attachments(msg.as_bytes())
    assert [a["filename"] for a in atts] == ["rechnung.pdf"]
    assert atts[0]["content"] == b"%PDF-fake-content"


AMAZON_CSV = (
    "Order Date;Order ID;Title;Store;Total OIDO\n"
    "2026-11-03;AMZ001;USB-Kabel;Amazon EU;119,00\n"
    "2026-11-04;AMZ002;Maus;Amazon EU;25,50\n"
    "kein;betrag;hier;;\n"
).encode("utf-8")


def test_parse_orders_csv_amazon_de():
    rows = collectors.parse_orders_csv(AMAZON_CSV)
    assert len(rows) == 2
    assert rows[0]["source"] == "amazon"
    assert rows[0]["external_id"] == "AMZ001"
    assert rows[0]["amount"] == 119.0
    assert rows[0]["order_date"] == "2026-11-03"


def test_orders_match_bookings(conn):
    db.upsert_booking(
        conn,
        {
            "paperless_id": 42, "content_hash": "hx", "source": "paperless", "title": "Rechnung",
            "vendor": "Müller GmbH", "doc_date": "2026-11-03", "invoice_no": "RE-1",
            "amount_gross": 119.0, "confidence": 0.99,
        },
    )
    inserted = db.insert_orders(conn, collectors.parse_orders_csv(AMAZON_CSV))
    assert inserted == 2
    orders = db.list_orders(conn)
    matched = [o for o in orders if o["matched_booking_id"]]
    assert len(matched) == 1
    assert matched[0]["external_id"] == "AMZ001"
    # Erneuter Import derselben CSV: keine Duplikate
    assert db.insert_orders(conn, collectors.parse_orders_csv(AMAZON_CSV)) == 0
