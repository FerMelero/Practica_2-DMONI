#!/usr/bin/env bash
# Activa/desactiva fallos en el backend en caliente (sin reiniciar).
# Uso: scripts/fault.sh on [error_rate=0.3] [latency_ms=800]
#      scripts/fault.sh off
#      scripts/fault.sh status
set -eu
cd "$(dirname "$0")/.."
TOKEN=$(grep -E '^FAULT_ADMIN_TOKEN=' .env | cut -d= -f2-)
URL=http://localhost:$(grep -E '^BACKEND_PORT=' .env | cut -d= -f2- || echo 8000)/admin/fault
put() { curl -s -X PUT "$URL" -H "X-Admin-Token: $TOKEN" -H 'content-type: application/json' \
          -d "{\"error_rate\":$1,\"latency_ms\":$2}"; echo; }
case "${1:-status}" in
  on)     put "${2:-0.3}" "${3:-800}"; echo "Fallo ACTIVADO a las $(date '+%H:%M:%S')" ;;
  off)    put 0 0;                     echo "Fallo DESACTIVADO a las $(date '+%H:%M:%S')" ;;
  status) curl -s "$URL" -H "X-Admin-Token: $TOKEN"; echo ;;
  *)      echo "Uso: $0 on [error_rate] [latency_ms] | off | status"; exit 1 ;;
esac
