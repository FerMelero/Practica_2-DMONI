#!/usr/bin/env bash
# Genera tráfico realista contra el gateway: lecturas, reservas nuevas, solapes (409) y 404.
# Uso: scripts/load.sh [segundos=300] [url=http://localhost:8080]
set -u
DURATION=${1:-300}
URL=${2:-http://localhost:8080}
END=$((SECONDS + DURATION))

# Asegura que hay al menos un aula
curl -s -o /dev/null -X POST "$URL/rooms" -H 'content-type: application/json' \
  -d '{"nombre":"Carga-1","edificio":"L","capacidad":40}'
ROOM=$(curl -s "$URL/rooms" | python3 -c 'import sys,json; print(json.load(sys.stdin)[0]["id"])' 2>/dev/null || echo 1)

echo "Generando carga contra $URL durante ${DURATION}s (aula $ROOM). Ctrl+C para parar."
n=0
while [ $SECONDS -lt $END ]; do
  r=$((RANDOM % 10))
  if   [ $r -lt 5 ]; then curl -s -o /dev/null "$URL/rooms"
  elif [ $r -lt 7 ]; then curl -s -o /dev/null "$URL/bookings"
  elif [ $r -lt 9 ]; then
    # Fecha y hora aleatorias: casi siempre 201, a veces 409 por solape
    day=$(printf '2027-%02d-%02d' $((RANDOM % 12 + 1)) $((RANDOM % 28 + 1)))
    h=$((RANDOM % 12 + 8))
    curl -s -o /dev/null -X POST "$URL/bookings" -H 'content-type: application/json' \
      -d "{\"aula_id\":$ROOM,\"usuario\":\"user$((RANDOM % 50))\",\"fecha\":\"$day\",\"hora_inicio\":\"$(printf %02d $h):00\",\"hora_fin\":\"$(printf %02d $((h + 1))):00\"}"
  else curl -s -o /dev/null "$URL/bookings/$((RANDOM + 100000))"   # 404
  fi
  n=$((n + 1)); [ $((n % 100)) -eq 0 ] && echo "  $n peticiones"
  sleep 0.1
done
echo "Fin: $n peticiones"
