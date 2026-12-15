#!/usr/bin/env bash
# =============================================================================
#  BuchhaltungsAssistant-Proxmox – Harness
#   - bash -n über alle Installer-Skripte
#   - python compileall (App + Tests)
#   - pytest (Fakes, kein Netzwerk) mit PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
#     (die lokale pytest-asyncio-Plugin-Version ist sonst inkompatibel)
#   - Compose-/Doku-Assertions (Ports, Services, Schalter)
#   - Installer-Trockenlauf (DRY_RUN=1): 3 CTs, Reihenfolge, Verdrahtung
#  Usage: bash harness/run.sh   (Exit 0 = alles grün)
# =============================================================================
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
cd "$ROOT"

PASSED=0; FAILED=0
pass() { PASSED=$((PASSED + 1)); echo "  ✔ $1"; }
fail() { FAILED=$((FAILED + 1)); echo "  ✘ $1"; }
check() { # check <Beschreibung> <exitcode>
  if [[ "$2" == "0" ]]; then pass "$1"; else fail "$1"; fi
}

echo "=== bash -n (Installer) ==="
for f in install/*.sh harness/run.sh; do
  bash -n "$f" 2>/dev/null
  check "bash -n $f" "$?"
done

echo "=== python compileall ==="
python3 -m compileall -q dashboard/app tests >/dev/null 2>&1
check "compileall dashboard/app + tests" "$?"

echo "=== pytest ==="
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest tests -q 2>&1 | tail -3
# pytest-Exitcode sauber einsammeln (ohne pipefail aus dem tail schlucken zu lassen)
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest tests -q >/dev/null 2>&1
check "pytest komplett grün" "$?"

echo "=== Compose-/Code-Assertions ==="
grep -q "paperless-ngx/paperless-ngx" compose/paperless.yml && grep -q "postgres:15" compose/paperless.yml && grep -q 'PAPERLESS_PORT' compose/paperless.yml
check "Paperless-Compose: Web+DB+Port" "$?"
grep -q "ollama/ollama" compose/ollama.yml && grep -q "11434" compose/ollama.yml
check "Ollama-Compose: Image+Port 11434" "$?"
grep -q "build: ../dashboard" compose/dashboard.yml && grep -q "8795" compose/dashboard.yml
check "Dashboard-Compose: Build-Kontext+Port 8795" "$?"
grep -q "app.main:create_app" dashboard/Dockerfile
check "Dashboard startet per Factory (kein Modul-Level-App)" "$?"
grep -q "LLM_BASE_URL=http://127.0.0.1:11434/v1" compose/dashboard.env.example
check "Env-Beispiel: Ollama-Default /v1" "$?"
grep -q "openrouter.ai/api/v1" compose/dashboard.env.example
check "Env-Beispiel: OpenRouter-Alternative dokumentiert" "$?"
grep -q "PAPERLESS_API_TOKEN=" install/buchhaltung.sh
check "Installer verdrahtet Paperless-Token ins Dashboard" "$?"
grep -q "btnSync" dashboard/static/index.html && grep -q "btnImap" dashboard/static/index.html && grep -q "fileCsv" dashboard/static/index.html
check "Dashboard-UI: Sync/E-Mail/CSV-Schalter vorhanden" "$?"
grep -q "btnManual" dashboard/static/index.html && grep -q "btnReextract" dashboard/static/index.html && grep -q "f_notes" dashboard/static/index.html && grep -q "f_paid" dashboard/static/index.html
check "Dashboard-UI: manuell erfassen + KI erneut + Notizen/Bezahlt" "$?"
grep -q "chkKlein" dashboard/static/index.html && grep -q "export-eur" dashboard/static/index.html
check "Dashboard-UI: §19-Schalter + EÜR-Export" "$?"
grep -q "reextract" dashboard/app/main.py && grep -q "export-eur" dashboard/app/main.py && grep -q "kleinunternehmer" dashboard/app/main.py
check "API: Reextraktion, EÜR-Export, §19-Settings" "$?"
grep -q "/api/connections" dashboard/app/main.py && grep -q "viewConnections" dashboard/static/index.html && grep -q "btnSaveConnections" dashboard/static/index.html
check "UI-Verbindungen: API + Ansicht + Speichern-Button" "$?"
grep -q "cdn.jsdelivr.net/gh/HatchetMan111/BuchHaltungsServer@main/install/buchhaltung.sh" install/buchhaltung.sh
check "Installer: Einzeiler (jsDelivr) im Header" "$?"
grep -q "resolve_root_dir" install/buchhaltung.sh && grep -q "SCRIPT_DIR=\"\$ROOT_DIR/install\"" install/buchhaltung.sh
check "Installer: robuste Repo-Auflösung für Pipe-Start" "$?"
grep -q 'pct create "$id" "${TEMPLATE_STORAGE}:vztmpl/${TEMPLATE}"' install/buchhaltung.sh && ! grep -qE '^[[:space:]]+--ostemplate' install/buchhaltung.sh
check "pct create: ostemplate als Positionsargument (nicht Flag)" "$?"
grep -q "pveam available --section system" install/buchhaltung.sh && grep -q 'tpl##\*/' install/buchhaltung.sh
check "Template-Auflösung: available==section, Dateiname gekürzt" "$?"
grep -q "BUCHHALTUNG_REEXEC" install/buchhaltung.sh && grep -q 'exec bash "$ROOT_DIR/install/buchhaltung.sh"' install/buchhaltung.sh
check "Trampolin: nach Clone wird frische Repo-Fassung ausgeführt" "$?"
grep -q 'pct status "$ID_COUNTER"' install/buchhaltung.sh
check "ID-Vergabe überspringt belegte CTs" "$?"
grep -q "nesting=1" install/buchhaltung.sh
check "Installer setzt nesting=1 (Docker in LXCs)" "$?"

echo "=== Installer-Trockenlauf (DRY_RUN=1) ==="
DRY_OUT="$(LOG=/tmp/buchhaltungs-harness.log DRY_RUN=1 bash install/buchhaltung.sh 2>&1)"
DRY_RC=$?
check "DRY_RUN-Installer exit 0" "$DRY_RC"

N_CREATE="$(printf '%s\n' "$DRY_OUT" | grep -c '^+ pct create' || true)"
[[ "$N_CREATE" == "3" ]]; check "genau 3 pct create (Paperless/Ollama/Dashboard)" "$?"

for host in buchhaltung-paperless buchhaltung-ollama buchhaltung-dashboard; do
  printf '%s\n' "$DRY_OUT" | grep -q "$host"
  check "Hostname $host im Trockenlauf" "$?"
done

printf '%s\n' "$DRY_OUT" | grep -q 'pct create 120 local:vztmpl/debian-12-standard'
check "Trockenlauf: ostemplate positional mit Storage-Pfad" "$?"

printf '%s\n' "$DRY_OUT" | grep -q "OLLAMA_MODEL=qwen3:8b"
check "Settings schreiben OLLAMA_MODEL=qwen3:8b" "$?"

printf '%s\n' "$DRY_OUT" | grep -q "http://10.120.1.52:8795"
check "Zusammenfassung zeigt Dashboard-URL :8795" "$?"

CREATE_LINE="$(printf '%s\n' "$DRY_OUT" | grep -n '^+ pct create' | tail -1 | cut -d: -f1)"
ENV_LINE="$(printf '%s\n' "$DRY_OUT" | grep -n 'stack/.env' | tail -1 | cut -d: -f1)"
if [[ -n "$CREATE_LINE" && -n "$ENV_LINE" && "$CREATE_LINE" -lt "$ENV_LINE" ]]; then
  pass "Reihenfolge: CTs erstellen VOR Dashboard-Verdrahtung"
else
  fail "Reihenfolge: CTs vor Dashboard-Env (create=$CREATE_LINE env=$ENV_LINE)"
fi

echo "=== Einzeiler-Simulation (Skript aus Pipe, DRY_RUN) ==="
PIPE_OUT="$(LOG=/tmp/buchhaltungs-pipe.log DRY_RUN=1 bash < install/buchhaltung.sh 2>&1)"
PIPE_RC=$?
check "Pipe-Start (wie Einzeiler) exit 0" "$PIPE_RC"
printf '%s\n' "$PIPE_OUT" | grep -q "git clone --depth 1 https://github.com/HatchetMan111/BuchHaltungsServer.git"
check "Pipe-Start klont das Repo als Fallback" "$?"

echo
echo "════════════════════════════════════════════════════════════"
echo "  Ergebnis: $PASSED ✔ bestanden, $FAILED ✘ fehlgeschlagen"
echo "════════════════════════════════════════════════════════════"
[[ "$FAILED" == "0" ]]
