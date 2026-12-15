from fastapi.testclient import TestClient

from app import db
from app.main import create_app
from conftest import FakeLLM, FakePaperless, make_docs


def make_client(cfg):
    return TestClient(create_app(cfg, FakePaperless(make_docs()), FakeLLM()))


def test_health_and_index(cfg):
    client = make_client(cfg)
    h = client.get("/api/health").json()
    assert h["ok"] is True
    assert h["paperless"]["ok"] is True
    assert h["llm"]["model_loaded"] is True
    idx = client.get("/")
    assert idx.status_code == 200
    assert "BuchhaltungsAssistant" in idx.text


def test_sync_then_list_approve_export(cfg):
    client = make_client(cfg)
    stats = client.post("/api/sync").json()
    assert stats["new"] == 3

    rows = client.get("/api/bookings").json()
    assert len(rows) == 3
    ready = [r for r in rows if r["status"] == "bereit"][0]

    # Patch (Konto setzen) + Freigabe
    r = client.patch(f"/api/bookings/{ready['id']}", json={"konto": "3200"})
    assert r.status_code == 200 and r.json()["konto"] == "3200"
    r = client.post(f"/api/bookings/{ready['id']}/approve")
    assert r.json()["status"] == "freigegeben"

    # Export enthält nur Freigegebenes, mit Dezimalkomma
    exp = client.get("/api/export.csv")
    assert exp.status_code == 200
    body = exp.content.decode("utf-8-sig")
    assert "Müller GmbH" in body
    assert "119,00" in body
    assert "3200" in body
    assert "RE-100" in body

    # Nach Export: Status exportiert
    after = client.get(f"/api/bookings/{ready['id']}").json()
    assert after["status"] == "exportiert"

    # Filter
    rows = client.get("/api/bookings?status=unsicher").json()
    assert len(rows) == 1 and rows[0]["status"] == "unsicher"


def test_upload_and_csv_import(cfg):
    client = make_client(cfg)
    r = client.post("/api/upload", files={"file": ("beleg.pdf", b"%PDF-x", "application/pdf")})
    assert r.status_code == 200 and r.json()["ok"] is True

    csv_bytes = b"Order Date,Order ID,Title,Store,Total OIDO\n2026-11-03,A1,Kabel,Amazon,10.50\n"
    r = client.post("/api/import/orders", files={"file": ("amazon.csv", csv_bytes, "text/csv")})
    data = r.json()
    assert data["parsed"] == 1
    assert data["by_source"].get("amazon") == 1
    orders = client.get("/api/orders").json()
    assert orders[0]["amount"] == 10.5


def test_404_and_token_guard(cfg):
    cfg.dashboard_token = "geheim"
    client = make_client(cfg)
    assert client.get("/api/bookings/999").status_code == 401
    assert client.get("/api/bookings/999", headers={"X-Dashboard-Token": "geheim"}).status_code == 404
    assert client.get("/api/health").status_code == 200  # Health bleibt offen (Installer-Warte)


def test_db_direct_booking_visible(cfg):
    client = make_client(cfg)
    conn = client.app.state.conn
    db.upsert_booking(conn, {"paperless_id": 7, "content_hash": "direct", "title": "Direkt", "confidence": 0.9})
    rows = client.get("/api/bookings?q=Direkt").json()
    assert len(rows) == 1
