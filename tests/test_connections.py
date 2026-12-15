"""Verbindungen per UI: maskieren, speichern, Env-Fallback, Test-Endpunkte."""
from fastapi.testclient import TestClient

from app.config import Config
from app.main import create_app
from conftest import FakeLLM, FakePaperless


def make_client(cfg):
    factory = lambda c: (FakePaperless([]), FakeLLM())  # noqa: E731
    return TestClient(create_app(cfg, client_factory=factory))


def test_get_masks_secrets(cfg):
    cfg.paperless_api_token = "geheim-token-1234"
    cfg.llm_api_key = "sk-or-test-9876"
    client = make_client(cfg)
    r = client.get("/api/connections")
    assert r.status_code == 200
    data = r.json()
    assert "geheim-token-1234" not in r.text
    assert "sk-or-test-9876" not in r.text
    assert data["secrets"]["paperless_api_token"]["set"] is True
    assert data["secrets"]["paperless_api_token"]["hint"].endswith("1234")
    assert data["values"]["llm_model"] == cfg.llm_model
    assert data["sources"]["llm_model"] == "env"


def test_patch_persists_and_survives_restart(cfg):
    client = make_client(cfg)
    r = client.patch(
        "/api/connections",
        json={
            "llm_model": "qwen2.5:14b",
            "imap_enabled": True,
            "imap_host": "imap.test",
            "paperless_api_token": "neuer-token-7777",
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["values"]["llm_model"] == "qwen2.5:14b"
    assert data["values"]["imap_enabled"] is True
    assert data["sources"]["llm_model"] == "ui"
    assert data["secrets"]["paperless_api_token"]["hint"].endswith("7777")
    assert client.app.state.cfg.llm_model == "qwen2.5:14b"

    # „Neustart": frische App auf dieselbe DB → UI-Werte gelten weiter
    cfg2 = Config(db_path=cfg.db_path, sync_on_start=False, sync_interval_minutes=0)
    client2 = make_client(cfg2)
    data2 = client2.get("/api/connections").json()
    assert data2["values"]["llm_model"] == "qwen2.5:14b"
    assert data2["secrets"]["paperless_api_token"]["hint"].endswith("7777")


def test_secret_empty_keeps_and_delete_restores_env(tmp_path):
    cfg = Config(
        db_path=str(tmp_path / "c.db"),
        paperless_api_token="env-token-1111",
        sync_on_start=False,
        sync_interval_minutes=0,
    )
    client = make_client(cfg)
    client.patch("/api/connections", json={"paperless_api_token": "ui-token-2222"})
    # leer = unverändert
    client.patch("/api/connections", json={"paperless_api_token": ""})
    hint = client.get("/api/connections").json()["secrets"]["paperless_api_token"]["hint"]
    assert hint.endswith("2222")
    # löschen = zurück auf .env-Startwert
    client.patch("/api/connections", json={"paperless_api_token": "__DELETE__"})
    data = client.get("/api/connections").json()
    assert data["secrets"]["paperless_api_token"]["hint"].endswith("1111")
    assert data["sources"]["paperless_api_token"] == "env"


def test_patch_validation(cfg):
    client = make_client(cfg)
    assert client.patch("/api/connections", json={"imap_port": 99999}).status_code == 400
    assert client.patch("/api/connections", json={"unbekannt": 1}).status_code == 400
    assert client.patch("/api/connections", json={"llm_timeout_s": 0}).status_code == 400


def test_test_endpoints(cfg):
    client = make_client(cfg)
    r = client.post("/api/connections/test", json={"target": "llm", "overrides": {"llm_model": "irrelevant"}})
    assert r.status_code == 200 and r.json()["ok"] is True

    r = client.post("/api/connections/test", json={"target": "paperless", "overrides": {}})
    assert r.status_code == 200 and r.json()["ok"] is True

    # IMAP deaktiviert → ehrliche Fehlermeldung statt Connect-Versuch
    r = client.post(
        "/api/connections/test",
        json={"target": "imap", "overrides": {"imap_enabled": False, "imap_host": "imap.test"}},
    )
    assert r.status_code == 200 and r.json()["ok"] is False

    assert client.post("/api/connections/test", json={"target": "fax", "overrides": {}}).status_code == 400


def test_ui_has_connections_view(cfg):
    client = make_client(cfg)
    html = client.get("/").text
    for needle in ("viewConnections", "Verbindungen", "btnSaveConnections", "testPaperless", "testLlm", "testImap"):
        assert needle in html
