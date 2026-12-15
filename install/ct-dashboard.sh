#!/usr/bin/env bash
# Läuft IM Dashboard-LXC: App bauen + starten.
# Erwartet: /opt/buchhaltung/dashboard.tar.gz (Inhalt: dashboard/)
#           /opt/buchhaltung/stack/docker-compose.yml + .env
set -euo pipefail
cd "$(dirname "$0")"
. ./ct-common.sh

ensure_docker
tar xzf /opt/buchhaltung/dashboard.tar.gz -C /opt/buchhaltung
cd /opt/buchhaltung/stack
docker compose up -d --build
wait_http_ok "http://127.0.0.1:${DASHBOARD_PORT:-8795}/api/health" "Dashboard" 60
echo "✔ Dashboard läuft"
