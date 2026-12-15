"""BuchhaltungsAssistant – FastAPI-Dashboard (einziger Einstieg des Systems).

Ablauf: Paperless-ngx liefert Dokumente+OCR, Ollama/OpenRouter liefert die
Extraktion, diese App führt Buchungen mit Freigabe-Queue, Export und den
Sammlern (Paperless-Sync, IMAP, CSV-Import, Upload).
"""
from __future__ import annotations

import asyncio
import copy
import dataclasses
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse

from . import collectors, db, exporter, settings_store
from .config import Config
from .extractor import CATEGORIES, DOC_TYPES, LlmClient, normalize_extraction
from .paperless_client import PaperlessClient

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def create_app(
    cfg: Optional[Config] = None,
    paperless: Optional[PaperlessClient] = None,
    llm: Optional[LlmClient] = None,
    client_factory=None,
) -> FastAPI:
    cfg = cfg or Config.from_env()
    env_snapshot = copy.deepcopy(cfg)  # Startwerte (.env) zum Zurücksetzen bei UI-Änderungen
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    runtime = settings_store.load_runtime(conn)
    settings_store.apply_overrides(cfg, runtime)

    def build_clients(c: Config):
        if client_factory is not None:
            return client_factory(c)
        return (
            PaperlessClient(c.paperless_base_url, c.paperless_api_token),
            LlmClient(c.llm_base_url, c.llm_api_key, c.llm_model, c.llm_timeout_s),
        )

    if paperless is None or llm is None:
        built_paperless, built_llm = build_clients(cfg)
        paperless = paperless or built_paperless
        llm = llm or built_llm

    async def run_sync(reason: str) -> dict:
        try:
            stats = await asyncio.to_thread(
                collectors.sync_paperless, conn, cfg, app.state.paperless, app.state.llm
            )
            print(f"[sync:{reason}] {stats}", flush=True)
            return stats
        except Exception as e:  # noqa: BLE001
            print(f"[sync:{reason}] Fehler: {e}", flush=True)
            return {"ok": False, "error": str(e)}

    async def scheduler() -> None:
        if cfg.sync_on_start:
            await run_sync("start")
        while cfg.sync_interval_minutes > 0:
            await asyncio.sleep(cfg.sync_interval_minutes * 60)
            if cfg.imap_enabled:
                try:
                    res = await asyncio.to_thread(collectors.sync_imap, cfg, app.state.paperless)
                    if res.get("uploaded"):
                        db.set_meta(conn, "last_imap_at", res.get("uploaded") and db.get_meta(conn, "last_imap_at"))
                except Exception as e:  # noqa: BLE001
                    print(f"[imap] Fehler: {e}", flush=True)
            await run_sync("timer")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(scheduler())
        try:
            yield
        finally:
            task.cancel()

    app = FastAPI(title="BuchhaltungsAssistant", lifespan=lifespan)
    app.state.cfg = cfg
    app.state.conn = conn
    app.state.paperless = paperless
    app.state.llm = llm

    def refresh_clients() -> None:
        """Nach dem Speichern neuer Verbindungen Clients live neu bauen."""
        p, l = build_clients(cfg)
        app.state.paperless = p
        app.state.llm = l

    @app.middleware("http")
    async def token_guard(request: Request, call_next):
        if cfg.dashboard_token and request.url.path.startswith("/api/") and request.url.path != "/api/health":
            given = request.headers.get("X-Dashboard-Token") or request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
            if given != cfg.dashboard_token:
                return PlainTextResponse("401 Unauthorized – DASHBOARD_TOKEN fehlt/falsch", status_code=401)
        return await call_next(request)

    # ---------- Basis ----------
    @app.get("/")
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/health")
    def health():
        return {
            "ok": True,
            "paperless": app.state.paperless.health(),
            "llm": app.state.llm.health(),
            "imap_enabled": cfg.imap_enabled,
            "bookings": conn.execute("SELECT COUNT(*) AS c FROM bookings").fetchone()["c"],
        }

    @app.get("/api/summary")
    def summary():
        return db.summary(conn)

    @app.get("/api/categories")
    def categories():
        return {"categories": CATEGORIES, "doc_types": DOC_TYPES}

    # ---------- Buchungen ----------
    @app.get("/api/bookings")
    def list_bookings(status: Optional[str] = None, q: Optional[str] = None, limit: int = Query(300, le=1000)):
        return db.list_bookings(conn, status=status, q=q, limit=limit)

    @app.get("/api/bookings/{booking_id}")
    def get_booking(booking_id: int):
        b = db.get_booking(conn, booking_id)
        if not b:
            raise HTTPException(404, "Buchung nicht gefunden")
        return b

    @app.post("/api/bookings", status_code=201)
    async def create_booking_manual(request: Request):
        """Buchung komplett manuell erfassen (ohne Paperless-Dokument)."""
        payload = await request.json()
        fields = normalize_extraction(payload)
        if fields["direction"] == "einahme" and not fields.get("category"):
            fields["category"] = "Erlöse"
        title = payload.get("title") or " ".join(
            x for x in [fields.get("vendor"), fields.get("invoice_no")] if x
        ) or "Manuelle Buchung"
        complete = bool(fields.get("vendor") and fields.get("amount_gross") is not None and fields.get("doc_date"))
        data = {
            "source": "manuell",
            "title": title,
            "notes": payload.get("notes"),
            "paid_at": payload.get("paid_at"),
            "confidence": payload.get("confidence") if payload.get("confidence") is not None else 1.0,
            "status": payload.get("status") or ("bereit" if complete else "unsicher"),
            **fields,
        }
        bid, _status = db.upsert_booking(conn, data, cfg.confidence_threshold)
        booking = db.get_booking(conn, bid)
        if not booking:
            raise HTTPException(500, "Buchung konnte nicht angelegt werden")
        return booking

    @app.post("/api/bookings/{booking_id}/reextract")
    async def reextract_booking(booking_id: int):
        """KI-Auswertung für diese Buchung erneut laufen lassen (Nacharbeit)."""
        try:
            return await asyncio.to_thread(
                collectors.reextract_booking, conn, cfg, app.state.paperless, app.state.llm, booking_id
            )
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.patch("/api/bookings/{booking_id}")
    async def patch_booking(booking_id: int, request: Request):
        payload = await request.json()
        if "status" in payload:
            updated = db.set_status(conn, booking_id, str(payload.pop("status")))
        else:
            updated = db.update_booking(conn, booking_id, payload)
        if not updated:
            raise HTTPException(404, "Buchung nicht gefunden")
        return updated

    @app.post("/api/bookings/{booking_id}/approve")
    def approve(booking_id: int):
        b = db.set_status(conn, booking_id, "freigegeben")
        if not b:
            raise HTTPException(404, "Buchung nicht gefunden")
        return b

    @app.post("/api/bookings/{booking_id}/reject")
    def reject(booking_id: int):
        b = db.set_status(conn, booking_id, "abgelehnt")
        if not b:
            raise HTTPException(404, "Buchung nicht gefunden")
        return b

    @app.post("/api/bookings/{booking_id}/reopen")
    def reopen(booking_id: int):
        b = db.set_status(conn, booking_id, "bereit")
        if not b:
            raise HTTPException(404, "Buchung nicht gefunden")
        return b

    # ---------- Einstellungen, EÜR ----------
    @app.get("/api/settings")
    def get_settings():
        return {"kleinunternehmer": db.get_meta(conn, "kleinunternehmer", "0") == "1"}

    @app.patch("/api/settings")
    async def patch_settings(request: Request):
        payload = await request.json()
        if "kleinunternehmer" in payload:
            db.set_meta(conn, "kleinunternehmer", "1" if payload["kleinunternehmer"] else "0")
        return {"kleinunternehmer": db.get_meta(conn, "kleinunternehmer", "0") == "1"}

    @app.get("/api/export-eur.csv")
    def export_eur(year: int = Query(0, ge=0)):
        from datetime import date as _date

        y = year or _date.today().year
        if y < 2000 or y > 2100:
            raise HTTPException(400, "Ungültiges Jahr")
        text = exporter.eur_csv(db.eur_year(conn, y), y)
        return PlainTextResponse(
            text,
            media_type="text/csv; charset=utf-8-sig",
            headers={"Content-Disposition": f"attachment; filename=eur_{y}.csv"},
        )

    # ---------- Verbindungen (UI-Einstellungen statt .env-Editieren) ----------
    @app.get("/api/connections")
    def get_connections():
        return settings_store.public_view(cfg, settings_store.load_runtime(conn))

    @app.patch("/api/connections")
    async def patch_connections(request: Request):
        payload = await request.json()
        merged, errors = settings_store.merge_payload(settings_store.load_runtime(conn), payload)
        if errors:
            raise HTTPException(400, "; ".join(errors))
        settings_store.save_runtime(conn, merged)
        # Wirksame Config komplett neu aufbauen: .env-Werte als Basis,
        # dann UI-Overrides darüber (gelöschte Secrets fallen auf .env zurück).
        for f in dataclasses.fields(cfg):
            setattr(cfg, f.name, getattr(env_snapshot, f.name))
        settings_store.apply_overrides(cfg, merged)
        refresh_clients()
        return settings_store.public_view(cfg, merged)

    @app.post("/api/connections/test")
    async def test_connection(request: Request):
        payload = await request.json()
        target = payload.get("target")
        overrides = payload.get("overrides") or {}
        try:
            candidate = settings_store.candidate_config(cfg, settings_store.load_runtime(conn), overrides)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if target == "paperless":
            p_client, _l = build_clients(candidate)
            health = p_client.health()
            return {"target": target, "ok": bool(health.get("ok")), **health}
        if target == "llm":
            _p, l_client = build_clients(candidate)
            health = l_client.health()
            return {"target": target, "ok": bool(health.get("ok")), **health}
        if target == "imap":
            res = await asyncio.to_thread(collectors.test_imap_connection, candidate)
            return {"target": target, **res}
        raise HTTPException(400, "Unbekanntes Ziel (paperless|llm|imap)")

    # ---------- Sammler / Aktionen ----------
    @app.post("/api/sync")
    async def sync_now():
        return await run_sync("manuell")

    @app.post("/api/imap/sync")
    async def imap_sync():
        res = await asyncio.to_thread(collectors.sync_imap, cfg, app.state.paperless)
        stats = {}
        if res.get("uploaded"):
            stats = await run_sync("imap")
        return {"imap": res, "sync": stats}

    @app.post("/api/upload")
    async def upload(file: UploadFile = File(...)):
        content = await file.read()
        res = await asyncio.to_thread(app.state.paperless.upload, file.filename or "beleg", content)
        return {"ok": True, "paperless": res, "note": "Dokument wurde an Paperless übergeben; Extraktion beim nächsten Sync (oder sofort: /api/sync)."}

    @app.post("/api/import/orders")
    async def import_orders(file: UploadFile = File(...)):
        raw = await file.read()
        rows = collectors.parse_orders_csv(raw, source_hint="csv")
        inserted = db.insert_orders(conn, rows)
        by_source: dict[str, int] = {}
        for r in rows:
            by_source[r["source"]] = by_source.get(r["source"], 0) + 1
        return {"parsed": len(rows), "inserted": inserted, "by_source": by_source}

    @app.get("/api/orders")
    def list_orders(limit: int = Query(200, le=1000)):
        return db.list_orders(conn, limit=limit)

    # ---------- Export ----------
    @app.get("/api/export.csv")
    def export_csv(mark: int = 1):
        rows = db.bookings_for_export(conn)
        text = exporter.to_datev_csv(rows)
        if mark:
            for b in rows:
                if b["status"] == "freigegeben":
                    db.set_status(conn, int(b["id"]), "exportiert")
        return PlainTextResponse(
            text,
            media_type="text/csv; charset=utf-8-sig",
            headers={"Content-Disposition": "attachment; filename=datev_buchungsstapel.csv"},
        )

    return app


# Kein modulweites `app = create_app()` – Start über --factory (Dockerfile),
# damit Importe in Tests keine echte Config/DB anfassen:
#   uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8795
