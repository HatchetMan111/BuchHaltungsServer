"""KI-Extraktion: Dokumenttext -> strukturierte Buchungsfelder.

Der LLM-Aufruf geht über einen OpenAI-kompatiblen Endpunkt
(/chat/completions) — damit funktioniert dieselbe Codebasis für lokales
Ollama (http://<ollama>:11434/v1) und für OpenRouter
(https://openrouter.ai/api/v1, Modelle von Claude/OpenAI/…)
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Optional

CATEGORIES = [
    "Waren/Material", "Bürobedarf", "Software/Abonnement", "Telekommunikation",
    "Reisekosten", "Verpflegung", "Kfz", "Miete/Nebenkosten", "Personal",
    "Versicherung", "Energie", "Beratung/Recht", "Marketing", "Sonstiges",
]

DOC_TYPES = ["rechnung", "ausgangsrechnung", "quittung", "beleg", "vertrag", "mahnung", "sonstiges"]

DIRECTIONS = ["ausgabe", "einahme"]

# SKR03-Kontenvorschläge je Kategorie – Richtwerte, vor dem Export mit dem
# Steuerberater abgleichen/abändern; pro Buchung jederzeit editierbar.
CATEGORY_KONTO_SUGGESTION = {
    "Waren/Material": "3200",
    "Bürobedarf": "3260",
    "Software/Abonnement": "3270",
    "Telekommunikation": "4280",
    "Reisekosten": "5200",
    "Verpflegung": "4660",
    "Kfz": "4620",
    "Miete/Nebenkosten": "4200",
    "Personal": "4120",
    "Versicherung": "4300",
    "Energie": "4240",
    "Beratung/Recht": "4950",
    "Marketing": "4600",
    "Sonstiges": "4900",
}
EINNAHME_KONTO_SUGGESTION = "3000"  # SKR03 Erlöse 19 %


class ExtractionError(RuntimeError):
    pass


def parse_de_amount(value: Any) -> Optional[Decimal]:
    """Deutsche Zahlenformate sicher nach Decimal bringen.

    '1.234,56' -> 1234.56 | '85,00' -> 85.00 | '1.234' -> 1234 (Tausender)
    '1234.56' (LLM-float) -> 1234.56 | 19 -> 19
    """
    if value is None:
        return None
    if isinstance(value, (int, float, Decimal)):
        try:
            return Decimal(str(value))
        except InvalidOperation:
            return None
    s = (
        str(value).strip().replace("€", "").replace("EUR", "").replace("%", "")
        .replace(" ", "").replace("\u00a0", "")
    )
    if not s or s in ("-", "–"):
        return None
    neg = s.startswith("-")
    if neg:
        s = s[1:]
    try:
        if "," in s:
            s = s.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"\d{1,3}(\.\d{3})+", s):
            s = s.replace(".", "")
        d = Decimal(s)
        return -d if neg else d
    except InvalidOperation:
        return None


def parse_rate(value: Any) -> Optional[float]:
    """MwSt-Satz als Prozentzahl: '19 %' -> 19.0, 0.19 -> 19.0, 19 -> 19.0"""
    d = parse_de_amount(value)
    if d is None:
        return None
    f = float(d)
    if 0 < f < 1:
        f *= 100
    return round(f, 2)


def _parse_date(value: Any) -> Optional[str]:
    if not value:
        return None
    s = str(value).strip()[:10]
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _round2(d: Optional[Decimal]) -> Optional[float]:
    return float(d.quantize(Decimal("0.01"))) if d is not None else None


def build_prompt(title: str, text: str) -> list[dict[str, Any]]:
    today = date.today().isoformat()
    system = (
        "Du bist ein Buchhaltungs-Assistent für deutsche Kleinbetriebe. "
        "Extrahiere aus dem Dokument die Buchungsfelder und antworte AUSSCHLIESSLICH mit einem "
        "JSON-Objekt ohne Markdown, ohne Erklärungen. Beträge als Zahl in Euro (z. B. 1234.56). "
        "Datum als YYYY-MM-DD. Fehlende Werte als null.\n"
        "Felder: vendor, doc_date, invoice_no, amount_gross, amount_net, vat_rate, vat_amount, "
        "due_date, category, konto, document_type, direction, confidence.\n"
        "direction: 'ausgabe' wenn eine fremde Rechnung/Kosten an den Betrieb gehen, "
        "'einahme' wenn es eine eigene Ausgangsrechnung an einen Kunden ist. "
        "konto: SKR03-Kontonummer als String, wenn erkennbar, sonst null.\n"
        f"Kategorie möglichst aus: {', '.join(CATEGORIES)}.\n"
        f"document_type eine von: {', '.join(DOC_TYPES)}.\n"
        "confidence: deine Sicherheit 0.0–1.0. Bei unleserlichen Beträgen confidence deutlich senken. "
        f"Heutiges Datum: {today}."
    )
    user = f"Dokumenttitel: {title}\n\n--- Dokumenttext ---\n{text[:12000]}"
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def build_vision_prompt(image_b64: str, mime: str = "image/png") -> list[dict[str, Any]]:
    """Prompt für Vision-Modelle (Belegfoto ohne OCR-Text). OpenAI-Content-Format."""
    today = date.today().isoformat()
    text = (
        "Lies dieses Dokument/Bild und extrahiere die Buchungsfelder. Antworte AUSSCHLIESSLICH mit "
        "einem JSON-Objekt ohne Markdown.\n"
        "Felder: vendor, doc_date, invoice_no, amount_gross, amount_net, vat_rate, vat_amount, "
        f"due_date, category, konto, document_type, direction, confidence.\n"
        "direction: 'ausgabe' bei fremder Rechnung, 'einahme' bei eigener Ausgangsrechnung.\n"
        "Kategorie möglichst aus: "
        f"{', '.join(CATEGORIES)}.\ndocument_type eine von: {', '.join(DOC_TYPES)}.\n"
        f"Beträge als Zahl in Euro, Datum als YYYY-MM-DD. Heutiges Datum: {today}."
    )
    return [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": text},
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image_b64}"}},
            ],
        }
    ]


def parse_llm_json(content: str) -> dict[str, Any]:
    s = (content or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    start = s.find("{")
    if start < 0:
        raise ExtractionError("LLM-Antwort enthält kein JSON-Objekt")
    try:
        obj, _ = json.JSONDecoder().raw_decode(s[start:])
    except json.JSONDecodeError as e:
        raise ExtractionError(f"LLM-JSON nicht parsebar: {e}") from e
    if not isinstance(obj, dict):
        raise ExtractionError("LLM-JSON ist kein Objekt")
    return obj


def normalize_extraction(raw: dict[str, Any]) -> dict[str, Any]:
    """Rohe LLM-Felder auf konsistente Buchungswerte bringen (Betragsrechnung prüfen)."""
    gross = parse_de_amount(raw.get("amount_gross"))
    net = parse_de_amount(raw.get("amount_net"))
    vat_amt = parse_de_amount(raw.get("vat_amount"))
    rate = parse_rate(raw.get("vat_rate"))

    if gross is not None and net is not None and vat_amt is None:
        vat_amt = gross - net
    if gross is not None and net is None and rate is not None and rate > -100:
        net = (gross / (Decimal(1) + Decimal(str(rate)) / Decimal(100))).quantize(Decimal("0.01"))
        if vat_amt is None:
            vat_amt = gross - net
    if net is not None and vat_amt is not None and gross is None:
        gross = net + vat_amt
    if rate is None and net not in (None, Decimal(0)) and vat_amt is not None:
        rate = round(float(vat_amt / net * Decimal(100)), 2)
    if gross is not None and net is not None and vat_amt is not None:
        # kleine Rundungsdifferenzen aus dem LLM angleichen
        if abs((net + vat_amt) - gross) > Decimal("0.02"):
            vat_amt = gross - net
    conf = raw.get("confidence")
    try:
        conf_f = float(conf) if conf is not None else None
    except (TypeError, ValueError):
        conf_f = None
    if conf_f is not None and conf_f > 1:
        # Prozent-Angabe (z. B. 97) vs. schlampiges Über-1.0 (z. B. 1.4)
        conf_f = conf_f / 100.0 if conf_f > 10 else 1.0
    if conf_f is not None:
        conf_f = max(0.0, min(1.0, conf_f))

    doc_type = str(raw.get("document_type") or "").strip().lower()
    if doc_type and doc_type not in DOC_TYPES:
        doc_type = "sonstiges"
    category = (str(raw.get("category") or "").strip() or None)
    if category and category not in CATEGORIES and category.lower() not in [c.lower() for c in CATEGORIES]:
        category = category  # Freitext erlauben, UI/Ledger entscheidet

    direction = str(raw.get("direction") or "").strip().lower()
    if doc_type == "ausgangsrechnung":
        direction = "einahme"
    if direction not in DIRECTIONS:
        direction = "ausgabe"

    konto = (str(raw.get("konto") or "").strip() or None)
    if not konto:
        if direction == "einahme":
            konto = EINNAHME_KONTO_SUGGESTION
        elif category in CATEGORY_KONTO_SUGGESTION:
            konto = CATEGORY_KONTO_SUGGESTION[category]

    return {
        "vendor": (str(raw.get("vendor") or "").strip() or None),
        "doc_date": _parse_date(raw.get("doc_date")),
        "invoice_no": (str(raw.get("invoice_no") or "").strip() or None),
        "amount_gross": _round2(gross),
        "amount_net": _round2(net),
        "vat_rate": rate,
        "vat_amount": _round2(vat_amt),
        "due_date": _parse_date(raw.get("due_date")),
        "category": category,
        "konto": konto,
        "document_type": doc_type or None,
        "direction": direction,
        "confidence": conf_f,
    }


ChatFn = Callable[..., str]


def extract_with_chat(messages: list[dict[str, Any]], chat_fn: ChatFn) -> dict[str, Any]:
    content = chat_fn(messages)
    return normalize_extraction(parse_llm_json(content))


class LlmClient:
    """OpenAI-kompatibler Chat-Client (Ollama /v1 oder OpenRouter)."""

    def __init__(self, base_url: str, api_key: str, model: str, timeout_s: float = 180.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_s = timeout_s

    def chat(self, messages: list[dict[str, Any]], model: Optional[str] = None) -> str:
        import httpx  # lazy: Tests ohne Netzwerk/httpx bleiben möglich

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload = {
            "model": model or self.model,
            "messages": messages,
            "temperature": 0,
            "stream": False,
        }
        last_exc: Optional[Exception] = None
        for attempt in range(2):
            try:
                with httpx.Client(timeout=self.timeout_s) as client:
                    resp = client.post(f"{self.base_url}/chat/completions", headers=headers, json=payload)
                    resp.raise_for_status()
                    data = resp.json()
                    return str(data["choices"][0]["message"]["content"])
            except Exception as e:  # noqa: BLE001 - ein Retry, dann ehrlicher Fehler
                last_exc = e
                if attempt == 0:
                    time.sleep(2)
        raise ExtractionError(f"LLM-Aufruf fehlgeschlagen ({self.base_url}): {last_exc}")

    def health(self) -> dict[str, Any]:
        import httpx

        try:
            with httpx.Client(timeout=5) as client:
                r = client.get(f"{self.base_url}/models", headers=self.headers())
                r.raise_for_status()
                ids = [m.get("id") for m in r.json().get("data", [])]
            return {"ok": True, "model": self.model, "model_loaded": self.model in ids, "models": ids[:20]}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "model": self.model, "model_loaded": False, "error": str(e)}

    def headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        return h
