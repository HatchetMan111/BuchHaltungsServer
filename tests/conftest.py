"""Test-Fixtures: FakePaperless + FakeLLM (kein Netzwerk, kein echtes Modell)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dashboard"))

from app.config import Config  # noqa: E402
from app import db  # noqa: E402


class FakeLLM:
    """Gibt je nach Marker im Prompt unterschiedliche JSON-Antworten."""

    def __init__(self):
        self.calls = []

    def chat(self, messages, model=None):
        self.calls.append(messages)
        text = str(messages)
        if "FEHLERDOKUMENT" in text:
            return "Das ist kein JSON, leider."
        if "UNSICHER" in text:
            return (
                '{"vendor":"Unbekannt Laden","doc_date":"2026-11-05","invoice_no":"U-1",'
                '"amount_gross":50.0,"amount_net":42.02,"vat_rate":19,"vat_amount":7.98,'
                '"category":"Sonstiges","document_type":"beleg","confidence":0.4}'
            )
        return (
            '```json\n{"vendor":"Müller GmbH","doc_date":"2026-11-03","invoice_no":"RE-100",'
            '"amount_gross":119.0,"amount_net":100.0,"vat_rate":19,"vat_amount":19.0,'
            '"due_date":"2026-11-17","category":"Waren/Material","konto":"3200",'
            '"document_type":"rechnung","confidence":0.97}\n```'
        )

    def health(self):
        return {"ok": True, "model": "fake", "model_loaded": True}


class FakePaperless:
    def __init__(self, docs=None):
        self._docs = docs or []
        self.uploads = []

    def health(self):
        return {"ok": True, "base_url": "http://fake-paperless:8000"}

    def iter_documents(self, page_size=50):
        yield from self._docs

    def document_detail(self, doc_id):
        for d in self._docs:
            if d["id"] == doc_id:
                return d
        raise KeyError(doc_id)

    def download_thumbnail_b64(self, doc_id):
        return "Zm9v"  # "foo"

    def upload(self, filename, content):
        self.uploads.append((filename, content))
        new_id = 9000 + len(self._docs)
        self._docs.append(
            {"id": new_id, "title": filename, "content": "Rechnung von Müller GmbH RE-100", "checksum": f"up{new_id}"}
        )
        return {"ok": True, "id": new_id}


def make_docs():
    return [
        {"id": 1, "title": "Rechnung Müller", "content": "Rechnung von Müller GmbH, 119 Euro", "checksum": "hash1"},
        {"id": 2, "title": "Scan Müller Kopie", "content": "Rechnung von Müller GmbH, 119 Euro", "checksum": "hash1"},
        {"id": 3, "title": "Kassenbon UNSICHER", "content": "UNSICHER verwischter Bon", "checksum": "hash3"},
    ]


@pytest.fixture()
def cfg(tmp_path):
    return Config(
        db_path=str(tmp_path / "test.db"),
        paperless_base_url="http://fake-paperless:8000",
        sync_on_start=False,
        sync_interval_minutes=0,
    )


@pytest.fixture()
def conn(cfg):
    c = db.connect(cfg.db_path)
    db.init_db(c)
    yield c
    c.close()
