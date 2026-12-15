#!/usr/bin/env bash
# Läuft IM Ollama-LXC: Stack starten und Modelle ziehen.
# Erwartet: /opt/buchhaltung/ollama/docker-compose.yml + /opt/buchhaltung/settings.env
set -euo pipefail
cd "$(dirname "$0")"
. ./ct-common.sh
cd /opt/buchhaltung/ollama

# shellcheck disable=SC1091
. /opt/buchhaltung/settings.env
OLLAMA_MODEL="${OLLAMA_MODEL:-qwen3:8b}"
VISION_MODEL="${VISION_MODEL:-}"

ensure_docker
docker compose up -d
wait_http_any "http://127.0.0.1:${OLLAMA_PORT:-11434}/api/tags" "Ollama" 60

echo "▶ Ziehe Modell $OLLAMA_MODEL …"
docker exec buch-ollama ollama pull "$OLLAMA_MODEL"
if [[ -n "$VISION_MODEL" ]]; then
  echo "▶ Ziehe Vision-Modell $VISION_MODEL …"
  docker exec buch-ollama ollama pull "$VISION_MODEL"
fi
docker exec buch-ollama ollama list
echo "✔ Ollama bereit (Modell: $OLLAMA_MODEL${VISION_MODEL:+, Vision: $VISION_MODEL})"
