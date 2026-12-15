#!/usr/bin/env bash
# Gemeinsame Helfer für die CT-internen Setup-Skripte (nichts Proxmox-spezifisches).
set -euo pipefail

ensure_deps() {
  if ! command -v curl >/dev/null 2>&1; then
    apt-get update -qq && apt-get install -y -qq ca-certificates curl >/dev/null
  fi
}

ensure_docker() {
  ensure_deps
  if ! command -v docker >/dev/null 2>&1; then
    curl -fsSL https://get.docker.com | sh
  fi
  systemctl enable --now docker >/dev/null 2>&1 || true
  docker compose version >/dev/null 2>&1 || {
    echo "docker compose plugin fehlt" >&2
    exit 1
  }
}

# Wartet, bis ein HTTP-Endpunkt antwortet (Status wird ignoriert –
# Paperless antwortet ohne Login z. B. mit 302 auf /admin/login/).
wait_http_any() {
  local url="$1" name="$2" tries="${3:-90}"
  for _ in $(seq 1 "$tries"); do
    local code
    code="$(curl -s -o /dev/null -w '%{http_code}' "$url" 2>/dev/null || echo 000)"
    if [[ "$code" =~ ^[23] || "$code" == "403" ]]; then
      echo "✔ $name antwortet ($url, HTTP $code)"
      return 0
    fi
    sleep 5
  done
  echo "✘ Timeout: $name ($url)" >&2
  return 1
}

wait_http_ok() {
  local url="$1" name="$2" tries="${3:-60}"
  for _ in $(seq 1 "$tries"); do
    if curl -fsS "$url" >/dev/null 2>&1; then
      echo "✔ $name antwortet ($url)"
      return 0
    fi
    sleep 5
  done
  echo "✘ Timeout: $name ($url)" >&2
  return 1
}
