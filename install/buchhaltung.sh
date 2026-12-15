#!/usr/bin/env bash
# =============================================================================
#  BuchhaltungsAssistant – Proxmox-Master-Installer (3 LXCs, 1 Dashboard)
#
#  Erstellt auf dem PVE-Host:
#    CT-A  buchhaltung-paperless   Paperless-ngx (Docker)      Port 8000
#    CT-B  buchhaltung-ollama      Ollama + Modell             Port 11434
#    CT-C  buchhaltung-dashboard   Dashboard-App (FastAPI)    Port 8795  ← Einstieg
#
#  Start (auf dem Proxmox-Host, als root, aus dem Repo-Verzeichnis):
#    bash install/buchhaltung.sh
#
#  Einzeiler (lädt dieses Skript, klont sich das Repo selbst):
#    bash -c "$(wget -qLO - https://cdn.jsdelivr.net/gh/HatchetMan111/BuchHaltungsServer@main/install/buchhaltung.sh)"
#  Trockenlauf:  DRY_RUN=1 bash -c "$(wget -qLO - https://cdn.jsdelivr.net/gh/HatchetMan111/BuchHaltungsServer@main/install/buchhaltung.sh)"
#  Mit OpenRouter: LLM_PROVIDER=openrouter OPENROUTER_API_KEY=sk-or-... bash -c "$(wget -qLO - https://cdn.jsdelivr.net/gh/HatchetMan111/BuchHaltungsServer@main/install/buchhaltung.sh)"
#
#  Trockenlauf (druckt alle pct-Befehle, ändert nichts – für Tests/Harness):
#    DRY_RUN=1 bash install/buchhaltung.sh
#
#  Optionen (Env davor):
#    CTID_PAPERLESS / CTID_OLLAMA / CTID_DASHBOARD   (leer = nächste freie ID)
#    BRIDGE=vmbr0  STORAGE=local-lvm  TEMPLATE_STORAGE=local  FORCE=0
#    PAPERLESS_CORES=2 MEMORY=4096 DISK=10   | OLLAMA_CORES=4 MEMORY=12288 DISK=40
#    DASHBOARD_CORES=1 MEMORY=1024 DISK=8
#    OLLAMA_MODEL=qwen3:8b  WITH_VISION=0  VISION_MODEL=qwen2.5vl:7b
#    LLM_PROVIDER=local|openrouter
#    OPENROUTER_API_KEY=…  OPENROUTER_MODEL=anthropic/claude-sonnet-4.5
#    SYNC_INTERVAL_MINUTES=15
# =============================================================================
set -euo pipefail

### ---- Variablen -----------------------------------------------------------
BRIDGE="${BRIDGE:-vmbr0}"
STORAGE="${STORAGE:-local-lvm}"
TEMPLATE_STORAGE="${TEMPLATE_STORAGE:-local}"
FORCE="${FORCE:-0}"
DRY_RUN="${DRY_RUN:-0}"

CTID_PAPERLESS="${CTID_PAPERLESS:-}"
CTID_OLLAMA="${CTID_OLLAMA:-}"
CTID_DASHBOARD="${CTID_DASHBOARD:-}"

PAPERLESS_CORES="${PAPERLESS_CORES:-2}"; PAPERLESS_MEMORY="${PAPERLESS_MEMORY:-4096}"; PAPERLESS_DISK="${PAPERLESS_DISK:-10}"
OLLAMA_CORES="${OLLAMA_CORES:-4}";       OLLAMA_MEMORY="${OLLAMA_MEMORY:-12288}";       OLLAMA_DISK="${OLLAMA_DISK:-40}"
DASHBOARD_CORES="${DASHBOARD_CORES:-1}";  DASHBOARD_MEMORY="${DASHBOARD_MEMORY:-1024}";  DASHBOARD_DISK="${DASHBOARD_DISK:-8}"

OLLAMA_MODEL="${OLLAMA_MODEL:-qwen3:8b}"
WITH_VISION="${WITH_VISION:-0}"
VISION_MODEL="${VISION_MODEL:-qwen2.5vl:7b}"
[[ "$WITH_VISION" == "1" ]] || VISION_MODEL=""

LLM_PROVIDER="${LLM_PROVIDER:-local}"
OPENROUTER_API_KEY="${OPENROUTER_API_KEY:-}"
OPENROUTER_MODEL="${OPENROUTER_MODEL:-anthropic/claude-sonnet-4.5}"
OPENROUTER_BASE_URL="${OPENROUTER_BASE_URL:-https://openrouter.ai/api/v1}"

PAPERLESS_PORT="${PAPERLESS_PORT:-8000}"
OLLAMA_PORT="${OLLAMA_PORT:-11434}"
DASHBOARD_PORT="${DASHBOARD_PORT:-8795}"
SYNC_INTERVAL_MINUTES="${SYNC_INTERVAL_MINUTES:-15}"
PAPERLESS_ADMIN_USER="${PAPERLESS_ADMIN_USER:-admin}"

# Repo-Wurzel auflösen – funktioniert auch beim Einzeiler (Skript kommt aus
# einer Pipe, BASH_SOURCE zeigt dann auf /dev/fd/... statt auf eine Datei;
# dann greift unten der Clone-Fallback).
resolve_root_dir() {
  local src="${BASH_SOURCE[0]:-}" d=""
  if [[ -n "$src" && -f "$src" ]]; then
    d="$(cd "$(dirname "$src")" 2>/dev/null && pwd || true)"
    if [[ -n "$d" && -f "$d/../compose/paperless.yml" ]]; then
      (cd "$d/.." && pwd); return
    fi
  fi
  echo ""
}
ROOT_DIR="$(resolve_root_dir)"
SCRIPT_DIR=""
[[ -n "$ROOT_DIR" ]] && SCRIPT_DIR="$ROOT_DIR/install"
LOG="${LOG:-/var/log/buchhaltungs-install.log}"
WORK="$(mktemp -d /tmp/buchhaltungs-install.XXXXXX)"
### ---- /Variablen ----------------------------------------------------------

step() { echo; echo "### $* ###"; }

run() {
  if [[ "$DRY_RUN" == "1" ]]; then
    printf '+ %s\n' "$*"
  else
    "$@"
  fi
}

rand_hex() {
  openssl rand -hex 32 2>/dev/null \
    || python3 -c "import secrets; print(secrets.token_hex(32))"
}

# CT-ID ermitteln: Env gewinnt, sonst ab der nächsten freien Cluster-ID fortlaufend.
# Wichtig: pvesh/nextid liefert vor jeder CT-Erstellung dieselbe ID – deshalb
# Basis einmal holen und lokal hochzählen. Ergebnis in NEXT_ID_RESULT (kein
# $(...) – sonst geht der Zähler in der Subshell verloren).
ID_COUNTER=""
NEXT_ID_RESULT=""
next_id() {
  local want="$1"
  if [[ -n "$want" ]]; then NEXT_ID_RESULT="$want"; return; fi
  if [[ -z "$ID_COUNTER" ]]; then
    if [[ "$DRY_RUN" == "1" ]]; then
      ID_COUNTER="${CTID_START:-120}"
    else
      ID_COUNTER="$(pvesh get /cluster/nextid | tr -d '[:space:]')"
    fi
  fi
  # Belegte IDs überspringen (nextid liefert die kleinste freie – Lücken
  # dahinter, z. B. 115=bookorbit, wären sonst Kollisionen).
  if [[ "$DRY_RUN" != "1" ]]; then
    while pct status "$ID_COUNTER" >/dev/null 2>&1; do
      ID_COUNTER=$((ID_COUNTER + 1))
    done
  fi
  NEXT_ID_RESULT="$ID_COUNTER"
  ID_COUNTER=$((ID_COUNTER + 1))
}

resolve_template() {
  if [[ "$DRY_RUN" == "1" ]]; then
    echo "debian-12-standard_12.12-1_amd64.tar.zst"; return
  fi
  local tpl=""
  # Bereits heruntergeladen? `pveam list` liefert die volle VolID
  # (local:vztmpl/debian-12-standard_…_amd64.tar.zst) → unten auf Dateiname kürzen.
  tpl="$(pveam list "$TEMPLATE_STORAGE" 2>/dev/null | awk '/debian-12-standard.*amd64\.tar\.zst/{print $1}' | tail -n 1 || true)"
  if [[ -z "$tpl" ]]; then
    pveam update >/dev/null 2>&1 || true
    # `pveam available --section system` liefert: <section> <dateiname> …
    tpl="$(pveam available --section system 2>/dev/null | awk '/debian-12-standard.*amd64\.tar\.zst/{print $2}' | tail -n 1 || true)"
    [[ -n "$tpl" ]] || { echo "Kein Debian-12-Template gefunden (pveam available leer) – ggf. TEMPLATE=… setzen." >&2; exit 1; }
    pveam download "$TEMPLATE_STORAGE" "$tpl"
  fi
  echo "${tpl##*/}"
}

create_ct() {
  local id="$1" host="$2" cores="$3" mem="$4" disk="$5"
  if [[ "$DRY_RUN" != "1" ]] && pct status "$id" >/dev/null 2>&1; then
    if [[ "$FORCE" != "1" ]]; then
      echo "✘ CT $id ($host) existiert bereits. Mit FORCE=1 überschreiben." >&2
      exit 1
    fi
    run pct stop "$id" || true
    run pct destroy "$id"
  fi
  # ostemplate ist POSITIONAL (pct create <vmid> <ostemplate> [OPTIONS]) –
  # als --ostemplate-Flag quittiert PVE das mit "400 not enough arguments".
  run pct create "$id" "${TEMPLATE_STORAGE}:vztmpl/${TEMPLATE}" \
    --hostname "$host" \
    --cores "$cores" --memory "$mem" \
    --rootfs "${STORAGE}:${disk}" \
    --net0 "name=eth0,bridge=${BRIDGE},ip=dhcp" \
    --features "nesting=1,keyctl=1" \
    --unprivileged 1 --onboot 1
  run pct start "$id"
  if [[ "$DRY_RUN" != "1" ]]; then
    for _ in $(seq 1 30); do
      pct status "$id" 2>/dev/null | grep -q "running" && break
      sleep 2
    done
  fi
}

ct_ip() {
  local id="$1" fallback="$2"
  if [[ "$DRY_RUN" == "1" ]]; then echo "$fallback"; return; fi
  local ip=""
  for _ in $(seq 1 30); do
    ip="$(pct exec "$id" -- hostname -I 2>/dev/null | awk '{print $1}' || true)"
    [[ -n "$ip" ]] && break
    sleep 5
  done
  [[ -n "$ip" ]] || { echo "Keine IP für CT $id ermittelt" >&2; exit 1; }
  echo "$ip"
}

push_file() { run pct push "$1" "$2" "$3"; }
push_dir_tar() {
  # pct push kann keine Verzeichnisse zuverlaessig rekursiv kopieren → tar
  local tar_file="$WORK/$(basename "$1").tar.gz"
  if [[ "$DRY_RUN" == "1" ]]; then
    printf '+ tar czf %s -C %s %s\n' "$tar_file" "${ROOT_DIR:-<repo>}" "$1"
  else
    tar czf "$tar_file" -C "$ROOT_DIR" "$1"
  fi
  run pct push "$2" "$tar_file" "$3"
}
exec_ct() { run pct exec "$1" -- bash "$2"; }

### ---- 0) Voraussetzungen --------------------------------------------------
if [[ "$DRY_RUN" != "1" ]]; then
  [ "$(id -u)" -eq 0 ] || { echo "Bitte als root auf dem Proxmox-Host ausführen (oder DRY_RUN=1)." >&2; exit 1; }
  command -v pct >/dev/null || { echo "pct fehlt – kein Proxmox-Host?" >&2; exit 1; }
  command -v pvesh >/dev/null || { echo "pvesh fehlt – kein Proxmox-Host?" >&2; exit 1; }
  command -v pveam >/dev/null || { echo "pveam fehlt – kein Proxmox-Host?" >&2; exit 1; }
  mkdir -p "$(dirname "$LOG")"
  : >> "$LOG" 2>/dev/null || LOG="/tmp/buchhaltungs-install.log"
  exec > >(tee -a "$LOG") 2>&1
fi

# Repo-Dateien da? Sonst aus GitHub klonen (Einzeiler-Fall).
if [[ -z "$ROOT_DIR" || ! -f "$ROOT_DIR/compose/paperless.yml" ]]; then
  REPO_URL="${REPO_URL:-https://github.com/HatchetMan111/BuchHaltungsServer.git}"
  if [[ "$DRY_RUN" != "1" ]] && ! command -v git >/dev/null 2>&1; then
    apt-get update -qq && apt-get install -y -qq git >/dev/null
  fi
  CLONE_DIR="$(mktemp -d /tmp/buchhaltungs-clone.XXXXXX)/repo"
  run git clone --depth 1 "$REPO_URL" "$CLONE_DIR"
  if [[ "$DRY_RUN" != "1" ]]; then
    ROOT_DIR="$CLONE_DIR"
    SCRIPT_DIR="$ROOT_DIR/install"
    # Trampolin: Das per Pipe/CDN geladene Skript kann eine alte Fassung sein
    # (jsDelivr-@main-Cache!). Immer die frisch geklonte Repo-Fassung ausführen.
    if [[ -z "${BUCHHALTUNG_REEXEC:-}" ]]; then
      export BUCHHALTUNG_REEXEC=1
      exec bash "$ROOT_DIR/install/buchhaltung.sh"
    fi
  fi
fi

TEMPLATE="$(resolve_template)"
echo "Template: ${TEMPLATE_STORAGE}:vztmpl/${TEMPLATE}"

echo "════════════════════════════════════════════════════════════"
echo "  BuchhaltungsAssistant – 3-LXC-Installation"
echo "  LLM_PROVIDER=$LLM_PROVIDER  OLLAMA_MODEL=$OLLAMA_MODEL  VISION=$WITH_VISION"
echo "  DRY_RUN=$DRY_RUN"
echo "════════════════════════════════════════════════════════════"

### ---- 1) IDs + Container anlegen -----------------------------------------
step "Container-IDs vergeben"
next_id "$CTID_PAPERLESS"; CTID_PAPERLESS="$NEXT_ID_RESULT"
next_id "$CTID_OLLAMA";    CTID_OLLAMA="$NEXT_ID_RESULT"
next_id "$CTID_DASHBOARD"; CTID_DASHBOARD="$NEXT_ID_RESULT"
echo "Paperless=$CTID_PAPERLESS  Ollama=$CTID_OLLAMA  Dashboard=$CTID_DASHBOARD"

step "CT-A Paperless-ngx erstellen ($PAPERLESS_CORES Cores / ${PAPERLESS_MEMORY} MB / ${PAPERLESS_DISK} GB)"
create_ct "$CTID_PAPERLESS" buchhaltung-paperless "$PAPERLESS_CORES" "$PAPERLESS_MEMORY" "$PAPERLESS_DISK"

step "CT-B Ollama erstellen ($OLLAMA_CORES Cores / ${OLLAMA_MEMORY} MB / ${OLLAMA_DISK} GB)"
create_ct "$CTID_OLLAMA" buchhaltung-ollama "$OLLAMA_CORES" "$OLLAMA_MEMORY" "$OLLAMA_DISK"

step "CT-C Dashboard erstellen ($DASHBOARD_CORES Cores / ${DASHBOARD_MEMORY} MB / ${DASHBOARD_DISK} GB)"
create_ct "$CTID_DASHBOARD" buchhaltung-dashboard "$DASHBOARD_CORES" "$DASHBOARD_MEMORY" "$DASHBOARD_DISK"

PAPERLESS_IP="$(ct_ip "$CTID_PAPERLESS" "${IP_PAPERLESS:-10.120.1.50}")"
OLLAMA_IP="$(ct_ip "$CTID_OLLAMA" "${IP_OLLAMA:-10.120.1.51}")"
DASHBOARD_IP="$(ct_ip "$CTID_DASHBOARD" "${IP_DASHBOARD:-10.120.1.52}")"
echo "IPs: Paperless=$PAPERLESS_IP  Ollama=$OLLAMA_IP  Dashboard=$DASHBOARD_IP"

### ---- 2) Geheimnisse + .env-Dateien --------------------------------------
step "Konfiguration schreiben"
PAPERLESS_DBPASS="$(rand_hex)"
PAPERLESS_SECRET_KEY="$(rand_hex)$(rand_hex)"
if [[ -z "${PAPERLESS_ADMIN_PASSWORD:-}" ]]; then
  if [[ "$DRY_RUN" == "1" ]]; then PAPERLESS_ADMIN_PASSWORD="DRYRUN"; else PAPERLESS_ADMIN_PASSWORD="$(rand_hex)"; fi
fi

cat > "$WORK/paperless.env" <<EOF
PAPERLESS_SECRET_KEY=${PAPERLESS_SECRET_KEY}
PAPERLESS_ADMIN_USER=${PAPERLESS_ADMIN_USER}
PAPERLESS_ADMIN_PASSWORD=${PAPERLESS_ADMIN_PASSWORD}
PAPERLESS_DBNAME=paperless
PAPERLESS_DBUSER=paperless
PAPERLESS_DBPASS=${PAPERLESS_DBPASS}
PAPERLESS_PORT=${PAPERLESS_PORT}
PAPERLESS_OCR_LANGUAGE=deu+eng
PAPERLESS_URL=http://${PAPERLESS_IP}:${PAPERLESS_PORT}
EOF

cat > "$WORK/settings.env" <<EOF
OLLAMA_MODEL=${OLLAMA_MODEL}
VISION_MODEL=${VISION_MODEL}
OLLAMA_PORT=${OLLAMA_PORT}
EOF

### ---- 3) Paperless-CT --------------------------------------------------------
step "Paperless-CT einrichten"
run pct exec "$CTID_PAPERLESS" -- mkdir -p /opt/buchhaltung/paperless /opt/buchhaltung/install
push_file "$CTID_PAPERLESS" "$ROOT_DIR/compose/paperless.yml" /opt/buchhaltung/paperless/docker-compose.yml
push_file "$CTID_PAPERLESS" "$WORK/paperless.env" /opt/buchhaltung/paperless/.env
push_file "$CTID_PAPERLESS" "$SCRIPT_DIR/ct-common.sh" /opt/buchhaltung/install/ct-common.sh
push_file "$CTID_PAPERLESS" "$SCRIPT_DIR/ct-paperless.sh" /opt/buchhaltung/install/ct-paperless.sh
run pct exec "$CTID_PAPERLESS" -- chmod +x /opt/buchhaltung/install/ct-paperless.sh
PAPERLESS_PORT="$PAPERLESS_PORT" exec_ct "$CTID_PAPERLESS" /opt/buchhaltung/install/ct-paperless.sh

if [[ "$DRY_RUN" == "1" ]]; then
  PAPERLESS_TOKEN="DRYRUNTOKEN"
else
  PAPERLESS_TOKEN="$(pct exec "$CTID_PAPERLESS" -- cat /opt/buchhaltung/paperless-api-token)"
fi
[[ -n "$PAPERLESS_TOKEN" ]] || { echo "Paperless-Token fehlt" >&2; exit 1; }

### ---- 4) Ollama-CT -----------------------------------------------------------
step "Ollama-CT einrichten (Modell: $OLLAMA_MODEL)"
run pct exec "$CTID_OLLAMA" -- mkdir -p /opt/buchhaltung/ollama /opt/buchhaltung/install
push_file "$CTID_OLLAMA" "$ROOT_DIR/compose/ollama.yml" /opt/buchhaltung/ollama/docker-compose.yml
push_file "$CTID_OLLAMA" "$WORK/settings.env" /opt/buchhaltung/settings.env
push_file "$CTID_OLLAMA" "$SCRIPT_DIR/ct-common.sh" /opt/buchhaltung/install/ct-common.sh
push_file "$CTID_OLLAMA" "$SCRIPT_DIR/ct-ollama.sh" /opt/buchhaltung/install/ct-ollama.sh
run pct exec "$CTID_OLLAMA" -- chmod +x /opt/buchhaltung/install/ct-ollama.sh
OLLAMA_PORT="$OLLAMA_PORT" exec_ct "$CTID_OLLAMA" /opt/buchhaltung/install/ct-ollama.sh

### ---- 5) Dashboard-CT --------------------------------------------------------
step "Dashboard-CT einrichten + verdrahten"
if [[ "$LLM_PROVIDER" == "openrouter" ]]; then
  [[ -n "$OPENROUTER_API_KEY" ]] || { echo "LLM_PROVIDER=openrouter, aber OPENROUTER_API_KEY ist leer" >&2; exit 1; }
  LLM_BASE_URL_VAL="$OPENROUTER_BASE_URL"
  LLM_API_KEY_VAL="$OPENROUTER_API_KEY"
  LLM_MODEL_VAL="$OPENROUTER_MODEL"
else
  LLM_BASE_URL_VAL="http://${OLLAMA_IP}:${OLLAMA_PORT}/v1"
  LLM_API_KEY_VAL="ollama"
  LLM_MODEL_VAL="$OLLAMA_MODEL"
fi

cat > "$WORK/dashboard.env" <<EOF
PAPERLESS_BASE_URL=http://${PAPERLESS_IP}:${PAPERLESS_PORT}
PAPERLESS_API_TOKEN=${PAPERLESS_TOKEN}
LLM_BASE_URL=${LLM_BASE_URL_VAL}
LLM_API_KEY=${LLM_API_KEY_VAL}
LLM_MODEL=${LLM_MODEL_VAL}
VISION_MODEL=${VISION_MODEL}
SYNC_INTERVAL_MINUTES=${SYNC_INTERVAL_MINUTES}
SYNC_ON_START=1
IMAP_ENABLED=0
DASHBOARD_PORT=${DASHBOARD_PORT}
EOF

run pct exec "$CTID_DASHBOARD" -- mkdir -p /opt/buchhaltung/stack /opt/buchhaltung/install
push_dir_tar dashboard "$CTID_DASHBOARD" /opt/buchhaltung/dashboard.tar.gz
push_file "$CTID_DASHBOARD" "$ROOT_DIR/compose/dashboard.yml" /opt/buchhaltung/stack/docker-compose.yml
push_file "$CTID_DASHBOARD" "$WORK/dashboard.env" /opt/buchhaltung/stack/.env
push_file "$CTID_DASHBOARD" "$SCRIPT_DIR/ct-common.sh" /opt/buchhaltung/install/ct-common.sh
push_file "$CTID_DASHBOARD" "$SCRIPT_DIR/ct-dashboard.sh" /opt/buchhaltung/install/ct-dashboard.sh
run pct exec "$CTID_DASHBOARD" -- chmod +x /opt/buchhaltung/install/ct-dashboard.sh
DASHBOARD_PORT="$DASHBOARD_PORT" exec_ct "$CTID_DASHBOARD" /opt/buchhaltung/install/ct-dashboard.sh

### ---- 6) Zugänge ablegen + Zusammenfassung ------------------------------------
step "Fertig"
ACCESS_FILE="$WORK/zugaenge.txt"
{
  echo "BuchhaltungsAssistant – Zugänge ($(date '+%F %T'))"
  echo "Dashboard (Einstieg) : http://${DASHBOARD_IP}:${DASHBOARD_PORT}   (CT $CTID_DASHBOARD)"
  echo "Paperless            : http://${PAPERLESS_IP}:${PAPERLESS_PORT}   (CT $CTID_PAPERLESS)"
  echo "  User: ${PAPERLESS_ADMIN_USER}   Passwort: ${PAPERLESS_ADMIN_PASSWORD}"
  echo "Ollama               : http://${OLLAMA_IP}:${OLLAMA_PORT}   (CT $CTID_OLLAMA, Modell $OLLAMA_MODEL)"
  echo "LLM-Provider         : $LLM_PROVIDER ($LLM_MODEL_VAL)"
  echo "Verbindungen         : im Dashboard Tab „Verbindungen“ pflegen/testen (Paperless, Ollama/OpenRouter, E-Mail)"
} > "$ACCESS_FILE"
cat "$ACCESS_FILE"
if [[ "$DRY_RUN" != "1" ]]; then
  install -m 600 "$ACCESS_FILE" /root/buchhaltung-zugaenge.txt
  echo "Zugänge gespeichert: /root/buchhaltung-zugaenge.txt (chmod 600)"
fi
echo
echo "Nächster Schritt: Scanner auf Paperless-Consume einstellen oder im Dashboard"
echo "einen Beleg hochladen, dann „Jetzt synchronisieren“ klicken."
