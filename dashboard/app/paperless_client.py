"""Paperless-ngx API-Client (Token-Auth). Nur Lesen + Upload."""
from __future__ import annotations

import base64
from typing import Any, Optional

import httpx


class PaperlessError(RuntimeError):
    pass


class PaperlessClient:
    def __init__(self, base_url: str, token: str = "", timeout_s: float = 60.0):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout_s = timeout_s

    def _headers(self) -> dict[str, str]:
        h = {"Accept": "application/json"}
        if self.token:
            h["Authorization"] = f"Token {self.token}"
        return h

    def _client(self) -> httpx.Client:
        return httpx.Client(base_url=self.base_url, headers=self._headers(), timeout=self.timeout_s)

    def health(self) -> dict[str, Any]:
        try:
            with self._client() as c:
                r = c.get("/api/")
                r.raise_for_status()
            return {"ok": True, "base_url": self.base_url}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "base_url": self.base_url, "error": str(e)}

    def list_documents(self, page: int = 1, page_size: int = 50) -> dict[str, Any]:
        with self._client() as c:
            r = c.get("/api/documents/", params={"page": page, "page_size": page_size, "ordering": "created"})
            r.raise_for_status()
            return r.json()

    def iter_documents(self, page_size: int = 50):
        page = 1
        while True:
            data = self.list_documents(page=page, page_size=page_size)
            results = data.get("results", [])
            for doc in results:
                yield doc
            if not data.get("next") or not results:
                break
            page += 1

    def document_detail(self, doc_id: int) -> dict[str, Any]:
        with self._client() as c:
            r = c.get(f"/api/documents/{doc_id}/")
            r.raise_for_status()
            return r.json()

    def download_thumbnail_b64(self, doc_id: int) -> Optional[str]:
        """Vorschaubild (für Vision-Modelle, wenn OCR-Text fehlt)."""
        try:
            with self._client() as c:
                r = c.get(f"/api/documents/{doc_id}/thumb/")
                r.raise_for_status()
                return base64.b64encode(r.content).decode()
        except Exception:  # noqa: BLE001
            return None

    def upload(self, filename: str, content: bytes) -> dict[str, Any]:
        with self._client() as c:
            r = c.post(
                "/api/documents/post_document/",
                files={"document": (filename, content)},
                data={"title": filename.rsplit(".", 1)[0]},
            )
            if r.status_code not in (200, 201, 202):
                raise PaperlessError(f"Upload {filename} fehlgeschlagen: HTTP {r.status_code} {r.text[:300]}")
            try:
                return r.json()
            except ValueError:
                return {"status": r.status_code}
