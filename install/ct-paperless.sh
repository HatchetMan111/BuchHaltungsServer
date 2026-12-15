#!/usr/bin/env bash
# Läuft IM Paperless-LXC: Docker-Stack starten, API-Token erzeugen.
# Erwartet unter /opt/buchhaltung/paperless/: docker-compose.yml + .env
set -euo pipefail
cd "$(dirname "$0")"
. ./ct-common.sh
cd /opt/buchhaltung/paperless

ensure_docker
docker compose up -d
wait_http_any "http://127.0.0.1:${PAPERLESS_PORT:-8000}/api/" "Paperless" 120

# Admin-User + Passwort stehen in der .env (PAPERLESS_ADMIN_USER).
ADMIN_USER="$(grep -E '^PAPERLESS_ADMIN_USER=' .env | cut -d= -f2-)"
ADMIN_USER="${ADMIN_USER:-admin}"

TOKEN=""
for attempt in $(seq 1 15); do
  TOKEN="$(docker exec paperless-web python manage.py shell -c \
    "from rest_framework.authtoken.models import Token; from django.contrib.auth import get_user_model; u=get_user_model().objects.get(username='${ADMIN_USER}'); t,_=Token.objects.get_or_create(user=u); print(t.key)" \
    2>/dev/null | tail -n 1 | tr -d '[:space:]' || true)"
  [[ -n "$TOKEN" ]] && break
  sleep 5
done
[[ -n "$TOKEN" ]] || { echo "✘ Paperless-API-Token konnte nicht erzeugt werden" >&2; exit 1; }

install -d -m 700 /opt/buchhaltung
printf '%s' "$TOKEN" > /opt/buchhaltung/paperless-api-token
chmod 600 /opt/buchhaltung/paperless-api-token
echo "✔ Paperless läuft, API-Token geschrieben (User: $ADMIN_USER)"
