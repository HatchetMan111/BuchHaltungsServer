# BuchhaltungsAssistant-Proxmox

Ein Buchhaltungs-Assistent mit **genau einer Oberfläche**: Du scannst, fotografierst oder
leitest Belege weiter — das System erkennt Lieferant, Beträge, MwSt und Kategorie,
du gibst frei, dann geht alles als DATEV-CSV an den Steuerberater (oder Lexoffice/sevdesk).

**Manuelle Nacharbeit ist jederzeit möglich:** Buchungen von Hand erfassen, jedes Feld
editieren, Notizen schreiben, „bezahlt" markieren und die KI-Auswertung pro Beleg
erneut laufen lassen — ohne dass manuelle Eingaben verloren gehen.

**Für Selbständige optimiert:** Eigene Ausgangsrechnungen werden als **Einnahmen**
erkannt, dazu gibt es eine monatliche USt-Voranmeldungs-Vorschau (Zahllast), die
**EÜR-Jahresliste** zum Download, einen **§19-Kleinunternehmer-Schalter**, offene
Ausgaben auf einen Blick und wiederkehrende Buchungen (Abos etc.) werden markiert.

Repo: [github.com/HatchetMan111/BuchHaltungsServer](https://github.com/HatchetMan111/BuchHaltungsServer)

```
Scanner ──────────────┐
Handy-Foto (Upload) ───┤
E-Mail belege@… ───────┼─► CT-A Paperless-ngx ─► CT-C Dashboard ─► DATEV-CSV / Export
Amazon/eBay-CSVs ──────┤   (Ablage + OCR)        (Extraktion per   ▲
Amazon/eBay-Mails ─────┘                         CT-B Ollama oder
                                                 OpenRouter)     Freigabe durch dich
```

## Die drei Container

| CT | Hostname | Was läuft dort | Port | Größe (Default) |
|---|---|---|---|---|
| A | `buchhaltung-paperless` | Paperless-ngx + Postgres + Redis (Docker) | 8000 | 2 Cores / 4 GB / 10 GB |
| B | `buchhaltung-ollama` | Ollama lokal, Modell `qwen3:8b` | 11434 | 4 Cores / 12 GB / 40 GB |
| C | `buchhaltung-dashboard` | **Dashboard** (FastAPI + SQLite, Docker) | **8795** | 1 Core / 1 GB / 8 GB |

Das Dashboard ist der einzige Einstieg: Es synchronisiert neue Paperless-Dokumente,
extrahiert die Buchungsfelder per KI (lokal über Ollama oder wahlweise OpenRouter mit
Claude/OpenAI-Modellen), erkennt Duplikate (gleicher Datei-Hash oder gleiche
Lieferant+Rechnungsnr.), sammelt E-Mails und Amazon/eBay-CSVs ein, gleicht Bestellungen
ab und zeigt alles mit Freigabe-Queue. Kein n8n, kein separates Buchhaltungs-Tool nötig.

## Installation (Einzeiler auf dem Proxmox-Host, als root)

```bash
bash -c "$(wget -qLO - https://cdn.jsdelivr.net/gh/HatchetMan111/BuchHaltungsServer@main/install/buchhaltung.sh)"
```

Das Skript klont sich das Repo selbst, erstellt die drei LXCs und verdrahtet alles.
Es führt danach immer die frisch geklonte Repo-Fassung aus (schützt gegen alte
CDN-Caches). Fallback ohne CDN-Cache, falls die Zeile
`Template: local:vztmpl/debian-12-standard_…` nach dem Start fehlt:

```bash
bash -c "$(wget -qLO - https://raw.githubusercontent.com/HatchetMan111/BuchHaltungsServer/main/install/buchhaltung.sh)"
```
Erst nur ansehen (druckt alle `pct`-Befehle, ändert nichts):

```bash
DRY_RUN=1 bash -c "$(wget -qLO - https://cdn.jsdelivr.net/gh/HatchetMan111/BuchHaltungsServer@main/install/buchhaltung.sh)"
```

Klassisch aus einem Checkout geht es auch (`git clone` + `bash install/buchhaltung.sh`).
Danach die Dienste im Dashboard-**Tab „Verbindungen"** per UI verbinden/testen
(s. u.) — kein `.env`-Editieren nötig. Die Installation verdrahtet Paperless und
das lokale Ollama bereits fertig vor; im Tab pflegst du z. B. das E-Mail-Postfach
oder schaltest auf OpenRouter um.

Der Installer erstellt die 3 LXCs (nächste freie IDs, Debian 12, Docker darin,
`nesting=1`), zieht Zufalls-Passwörter, richtet Paperless-Admin + API-Token ein,
zieht das Ollama-Modell, verdrahtet alle `.env`-Dateien untereinander und legt die
Zugänge nach `/root/buchhaltung-zugaenge.txt` (chmod 600) auf dem Host ab.

**Optionen** (Env vor dem Befehl, Beispiele):

```bash
OLLAMA_MODEL=qwen2.5:14b WITH_VISION=1 bash install/buchhaltung.sh   # größeres Modell + Vision für Belegfotos
LLM_PROVIDER=openrouter OPENROUTER_API_KEY=sk-or-v1-... OPENROUTER_MODEL=anthropic/claude-sonnet-4.5 bash install/buchhaltung.sh
CTID_PAPERLESS=130 CTID_OLLAMA=131 CTID_DASHBOARD=132 bash install/buchhaltung.sh
FORCE=1 bash install/buchhaltung.sh   # vorhandene CT-IDs dieser Hosts ersetzen
```

## Nach der Installation

1. **Dashboard öffnen:** `http://<dashboard-ip>:8795` (steht in der Installer-Zusammenfassung).
2. **Scanner einrichten:** Scan-to-SMB/FTP auf den Paperless-Consume-Ordner
   (`\\<paperless-ip>\consume` laut Paperless-Doku) oder Dokumente direkt in der
   Paperless-Oberfläche (`http://<paperless-ip>:8000`) hochladen.
3. **Synchronisieren:** Im Dashboard „↻ Jetzt synchronisieren" — danach erscheinen
   die Belege mit extrahierten Feldern. Automatisch läuft der Sync alle 15 Minuten.
4. **Prüfen & freigeben:** Unsichere Belege (KI-Sicherheit < 80 %) zuerst öffnen,
   Felder korrigieren, „Freigeben". Beträge/Konten sind editierbar.
5. **Exportieren:** „⬇ DATEV-CSV Export" — enthält nur Freigegebenes
   (Semikolon, Dezimalkomma, Spalten: Belegdatum, Konto, Gegenkonto, Rechnungsnr.,
   Buchungstext, Richtung Ausgabe/Einnahme, Lieferant/Kunde, Brutto/Netto/MwSt,
   Fälligkeit, Kategorie, BezahltAm, Paperless-ID).

### Manuell nacharbeiten (jederzeit)

- **„✍️ Manuell erfassen"**: Buchung ganz ohne Dokument anlegen (z. B. Barbeleg,
  fehlende Rechnung) — alle Felder frei, Duplikat-Prüfung greift auch hier.
- **Jederzeit editieren**: Lieferant/Kunde, Datum, Rechnungsnr., Beträge, MwSt,
  Kategorie, SKR03-Konto, Fälligkeit, Richtung — Speichern übernimmt alles.
- **„🤖 KI erneut auswerten"**: Extraktion für ein Paperless-Dokument wiederholen.
  Manuelle Notizen, Bezahlt-Status und ein gesetztes Konto bleiben dabei erhalten.
- **Notizen** pro Buchung (Rückfrage, Reklamation, …) und **„Bezahlt"-Häkchen**
  mit Datum — offene freigegebene Ausgaben erscheinen im KPI-Bereich.
- Freigegebene Buchungen lassen sich per „Erneut öffnen" zurück in den
  Bearbeitungsstatus holen; Exporte sind wiederholbar.

### Dienste per UI verbinden (Tab „Verbindungen")

Kein Datei-Editieren nötig: Im Tab **„🔌 Verbindungen"** trägst du ein und testest:

- **Paperless-ngx:** URL + API-Token (+ „Verbindung testen")
- **KI:** Ollama-Adresse/Modell **oder** OpenRouter-URL + Key + Modell-ID
  (Claude/OpenAI), Timeout, optionales Vision-Modell (+ Test-Button, zeigt ob das
  Modell geladen ist)
- **E-Mail (IMAP):** Host, Port, Benutzer, Passwort, Ordner, TLS, Aktiv-Schalter
  (+ Test-Button mit echtem Login)
- **Auto-Sync-Takt**

„💾 Alle Verbindungen speichern" übernimmt die Werte sofort (Clients werden live
neu aufgebaut, kein Neustart) und speichert sie in der lokalen SQLite-DB — sie
überleben Neustarts und überschreiben die Installations-`.env`. Secrets werden in
der Oberfläche nie im Klartext gezeigt (nur ••••letzte4); leer lassen = unverändert,
per „✕ löschen" fällt man auf den `.env`-Startwert zurück. Die Secrets liegen
lokal im Dashboard-Volume — wie die .env-Dateien, nur eben bequem gepflegt.

### Für Selbständige

- **Einnahmen erkennen:** Eigene Ausgangsrechnungen (vom dir ausgestellte Rechnungen
  in Paperless) werden automatisch als Einnahme klassifiziert (Richtung/Kunde/Konto
  3000 vorgeschlagen) — Ausgaben bleiben Ausgaben.
- **USt-Vorschau:** Das Dashboard zeigt monatlich Einnahmen-/Ausgaben-MwSt und die
  **USt-Zahllast** (nur Vorschau zur Orientierung für die Voranmeldung).
- **§19 Kleinunternehmer:** Checkbox oben in der Toolbar — dann wird keine USt
  ausgewiesen und die Zahllast-Vorschau ausgeblendet.
- **EÜR-Jahresliste:** „⬇ EÜR-Jahresliste" lädt die Summen je Kategorie für das
  laufende Jahr (Einnahmen/Ausgaben, Überschuss) — nur freigegebene Buchungen.
- **Wiederkehrende Buchungen** (gleicher Lieferant + Betrag ≥ 3×, z. B. Abos,
  Miete) werden in der Liste markiert (↻ wiederkehrend).
- **SKR03-Kontenvorschläge** je Kategorie werden beim Erfassen eingetragen
  (editierbar, mit Steuerberater abstimmen).

### E-Mail-Sammler (belege@…)

Eigenes Postfach anlegen (nicht das private Hauptpostfach!) und Rechnungs-Mails
(auch Amazon/eBay) dorthin umleiten. Dann im Dashboard-Tab **„Verbindungen"** die
E-Mail-Karte ausfüllen (Host, Port 993, Benutzer, Passwort, Ordner INBOX, TLS an,
Aktiv-Schalter an), „Verbindung testen" — bei Erfolg „💾 Alle Verbindungen
speichern". Fertig, kein Neustart nötig.

Der Button „✉ E-Mail-Import" kippt Anhänge (PDF/Bild) nach Paperless und markiert
die Mails als gelesen. Danach normaler Sync.

### Amazon/eBay

Es gibt (geprüft) kein reifes Open-Source-Tool mit Login-Zugriff — deshalb der
ehrliche Weg: Rechnungs-PDFs kommen per E-Mail-Sammler rein, Bestellübersichten
(Amazon: Bestellverlauf-Export; eBay: Kaufhistorie) lädst du als CSV über
„🛒 Amazon/eBay-CSV" hoch. Das Dashboard gleicht sie per Betrag ± 14 Tage gegen
die Buchungen ab („offene Bestellung" = Rechnung fehlt noch).

### KI-Modell wechseln (lokal ↔ OpenRouter)

- **Lokal (Default):** Ollama-CT, `LLM_BASE_URL=http://<ollama-ip>:11434/v1`,
  Modell `qwen3:8b` (deutsch gut). Qualitätsstufen: `qwen3:8b` → `qwen2.5:14b`.
- **OpenRouter:** `LLM_BASE_URL=https://openrouter.ai/api/v1`,
  `LLM_API_KEY=sk-or-v1-…`, `LLM_MODEL=<Modell-ID aus dem OpenRouter-Katalog>`
  (Claude- und OpenAI-Modelle unter einem Key mischbar; günstiges Mini-Modell für
  Masse, Vision-Modell nur für Fotos ohne OCR-Text).
- Umschalten: `.env` im Dashboard-CT editieren, dann
  `docker compose up -d` in `/opt/buchhaltung/stack`.
- **Vision (optional):** `WITH_VISION=1` beim Installer zieht zusätzlich
  `qwen2.5vl:7b`; Belege, bei denen Paperless keinen Text findet, werden dann per
  Bild erkannt. Ohne Vision sind Handy-Fotos über Paperless-OCR (Tesseract) meist ok.

## Konfiguration (Dashboard-.env = Startwerte, Auszug)

Die Werte unten schreibt der Installer; danach kannst du sie bequem im UI-Tab
„Verbindungen" ändern (UI-Werte überschreiben die .env zur Laufzeit).

| Variable | Default | Zweck |
|---|---|---|
| `LLM_BASE_URL` / `LLM_MODEL` | Ollama `/v1`, `qwen3:8b` | KI-Endpunkt (OpenAI-kompatibel) |
| `SYNC_INTERVAL_MINUTES` | `15` | Auto-Sync-Takt (0 = nur manuell) |
| `CONFIDENCE_THRESHOLD` | `0.80` | Darunter: „Zu prüfen" statt „Bereit" |
| `IMAP_ENABLED` … | aus | E-Mail-Sammler |
| `DASHBOARD_TOKEN` | leer | Optionaler API-Token-Schutz |

## Backup

1. **Paperless-CT:** CT-Snapshot oder die Docker-Volumes (`paperless_data/media/db_data`).
2. **Dashboard-CT:** SQLite-Datei im Volume `dashboard_data` (`/data/buchhaltung.db`)
   — das ist die Buchhaltungs-Datenbank, regelmäßig mitsichern.
3. **Ollama-CT:** Modelle sind herunterladbar, kein Backup nötig (nur Zeit).

## Tests

```bash
bash harness/run.sh
# 50 pytest-Tests (Fake-Paperless/Fake-LLM, kein Netzwerk) + Installer-Trockenlauf + Pipe-Simulation
```

## Grenzen (ehrlich)

- Der Export ist eine **DATEV-nahe CSV** (Buchungsstapel-Spalten), kein zertifiziertes
  EXTF-Verfahren. Gegenkonto/Konten mit dem Steuerberater abstimmen — dafür sind die
  Felder im Dashboard editierbar. Kein Ersatz für Steuerberatung.
- Lokales `qwen3:8b` ist bei sauberen Rechnungs-PDFs zuverlässig, bei verwischten
  Kassenbons unsicher — genau dafür gibt es die „Zu prüfen"-Queue und optional Vision.
- Amazon/eBay läuft bewusst **ohne** Konto-Login/Scraping (fragil, AGB-Grauzone):
  nur heruntergeladene CSVs und an das Belege-Postfach weitergeleitete Rechnungen.
- **Status:** Installer + App sind gebaut (50 Tests + Harness grün) und das Repo
  ist auf GitHub: [HatchetMan111/BuchHaltungsServer](https://github.com/HatchetMan111/BuchHaltungsServer).
  Der echte Proxmox-Lauf (3 CTs auf ProxSmartHome anlegen) steht noch aus —
  `DRY_RUN=1` zeigt vorher jeden Befehl.

## Struktur

```
compose/            paperless.yml · ollama.yml · dashboard.yml (+ .env-Beispiele)
dashboard/          Dockerfile · app/ (FastAPI) · static/index.html
install/            buchhaltung.sh (Master) · ct-*.sh (in den CTs)
tests/              pytest (Extractor, DB/Dubletten, Sammler, API)
harness/run.sh      alles auf einmal
```
