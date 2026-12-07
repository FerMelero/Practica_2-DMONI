# SmartCampus: observabilidad integral

Práctica 2 de Despliegue y Monitorización en la Nube (UCJC).

La aplicación SmartCampus (gestión de aulas y reservas) incorpora observabilidad con las tres señales:
**métricas** (Prometheus y Grafana, con alertas en Alertmanager), **logs** (Fluent Bit y Loki) y **trazas** (OpenTelemetry y Jaeger), enlazadas entre sí mediante el `trace_id`.

> Los apartados marcados como *pendiente* corresponden a la parte de la pila que todavía no está integrada.

## Arranque

```bash
cp .env.example .env          # cambiar DB_PASSWORD y FAULT_ADMIN_TOKEN
docker compose up -d --build
docker compose ps             # todos los servicios en running (healthy)
scripts/load.sh 120           # genera 2 minutos de tráfico
```

Parada: `docker compose down` (conserva los datos) o `docker compose down -v` (borra también los volúmenes).

## Arquitectura

```
cliente ──► frontend (nginx, :8081) ──► gateway (:8080) ──► backend (:8000) ──► PostgreSQL
                                           │                   │
                                           └──── OTLP ─────────┴──► Jaeger (:16686)
```

| Servicio | Puerto | Descripción |
|----------|--------|-------------|
| gateway  | 8080   | Punto de entrada de la API (FastAPI). Reenvía cada petición al backend por HTTP |
| backend  | 8000   | API con la lógica de negocio y el acceso a la base de datos (FastAPI). Incluye la inyección de fallos |
| database | 5433 (host) | PostgreSQL 16 |
| frontend | 8081   | Web estática servida por nginx; las llamadas a `/api/*` van al gateway |
| jaeger   | 16686 (UI), 4317/4318 (OTLP) | Jaeger v2 (2.20.0) |
| Prometheus, Alertmanager, Grafana, Loki | 9090, 9093, 3000, 3100 | *pendiente* |

El puerto de entrada es el **8080** (gateway). La web pasa al 8081.

El gateway existe para que cada petición atraviese dos servicios de aplicación y genere una traza distribuida.
`common/smartobs.py` contiene la observabilidad compartida por ambos servicios: logs JSON, métricas y tratamiento de errores.

```
docker-compose.yml   .env.example   README.md
app/
  common/smartobs.py    logs JSON, métricas HTTP, middleware y errores (compartido)
  gateway/              servicio de entrada
  backend/              API, inyección de fallos (app/faults.py) y tests
  frontend/             web (nginx)
  database/init.sql
scripts/
  load.sh               generador de carga
  fault.sh              activa y desactiva fallos en el backend
docs/                   capturas e informe del incidente
```

## Qué se monitoriza

### Métricas

Los dos servicios exponen `/metrics` (`gateway:8080` y `backend:8000`).

| Métrica | Tipo | Labels | Servicio |
|---------|------|--------|----------|
| `http_requests_total` | counter | `method`, `route`, `status` | gateway y backend |
| `http_request_duration_seconds` | histogram | `method`, `route` | gateway y backend |
| `smartcampus_bookings_created_total` | counter | — | backend (negocio) |
| `smartcampus_bookings_rejected_total` | counter | `reason` (`overlap`, `room_not_found`) | backend (negocio) |

- `route` es la ruta plantilla de FastAPI (`/bookings/{booking_id}`). Las peticiones a rutas inexistentes se agrupan como `unmatched`.
- `/metrics` y `/health*` no se contabilizan, para que los healthchecks no alteren el tráfico ni la latencia.
- Cubos del histograma: 5 ms, 10 ms, 25 ms, 50 ms, 100 ms, 250 ms, **500 ms**, 750 ms, 1 s, 2,5 s, 5 s y 10 s. Hay uno en 500 ms para que el objetivo de servicio y la alerta de latencia se midan con precisión.

Comprobación: `curl -s localhost:8080/metrics | grep http_requests_total`

### Logs

Cada servicio escribe una línea JSON por evento en stdout:

```json
{"ts": "2026-12-05T11:57:40.008+00:00", "level": "error", "service": "backend", "env": "development",
 "msg": "Fallo en la petición: Timeout consultando la base de datos (fallo inyectado)",
 "trace_id": "eb250b0cfd9d30c4d04da8900bc8037b", "span_id": "017c9d9b4f2d2d50", "fault": true}
```

| Campo | Presencia |
|-------|-----------|
| `ts`, `level`, `service`, `env`, `msg` | siempre |
| `trace_id`, `span_id` | en todo log emitido dentro de una petición |
| `route`, `method`, `status`, `duration_ms` | en el log de acceso de cada petición |
| `booking_id`, `aula_id`, `usuario` | al crear o rechazar una reserva |
| `upstream`, `fault`, `exception` | en los errores |

- **Datos personales:** el único dato personal de la aplicación es `usuario` (quien reserva). En los logs aparece enmascarado (`us***`) y no se añade nunca a trazas ni métricas.
- **Recogida (*pendiente*):** Fluent Bit enviará a Loki solo con las labels `app` y `env`. `trace_id`, `usuario`, `route` y las URL permanecen dentro del JSON y se filtran en LogQL con `| json`.

### Trazas

- **Instrumentación automática** con `opentelemetry-instrument`: FastAPI, httpx y psycopg. El contexto viaja del gateway al backend en la cabecera `traceparent`.
- **Spans manuales con atributos de negocio:**
  - `gateway.create_booking`: `booking.aula_id`, `booking.room_capacity`, `booking.result`.
  - `booking.create` (backend): `booking.aula_id`, `booking.weekday`, `booking.duration_minutes`, `booking.result`, `booking.id`.
  - `fault_injection` (backend): solo existe con un fallo activo e incluye `fault.latency_ms` y `fault.error_rate`.
- **Errores:** las respuestas 5xx marcan el span con estado `ERROR` y `record_exception`. Los rechazos de negocio (404, 409) no se consideran errores.
- **Nombres de servicio:** `service.name` es `gateway` o `backend`. Un `POST /bookings` genera 11 spans repartidos entre los dos servicios.
- **Exportación:** OTLP/HTTP a Jaeger v2. Se usa la versión 2.20.0 porque a partir de la 2.21 desaparece la API `/api/services` que emplea la lista de verificación.

Comprobación: `curl -s localhost:16686/api/services` devuelve `backend` y `gateway`.

### Correlación entre señales

El `trace_id` de cada log es el mismo que el de su traza en Jaeger (`docs/capturas/log-traza-mismo-trace-id.png`).
*Pendiente:* un derived field en la fuente de datos de Loki en Grafana, con la expresión `"trace_id":\s*"(\w+)"` y enlace a la fuente de datos de Jaeger.

## Alertas (*pendiente*)

| Alerta | Condición | Severidad |
|--------|-----------|-----------|
| AppDown | `up == 0` en gateway o backend | critical |
| HighErrorRate | más del 5 % de respuestas 5xx en 5 min | critical |
| HighLatency | p95 por encima de 500 ms | warning |
| Saturación | CPU o memoria por encima del umbral | warning |

Consultas de referencia:

```promql
# Proporción de 5xx
sum by (job) (rate(http_requests_total{status=~"5.."}[5m])) / sum by (job) (rate(http_requests_total[5m]))

# p95 de latencia
histogram_quantile(0.95, sum by (job, le) (rate(http_request_duration_seconds_bucket[5m])))
```

## Simulación de incidentes

El backend permite inyectar errores y latencia sin reiniciar, en las rutas `/rooms*` y `/bookings*`:

```bash
scripts/fault.sh on 0.3 800    # 30 % de respuestas 500 y 800 ms de latencia añadida
scripts/fault.sh status
scripts/fault.sh off
```

El script llama a `PUT localhost:8000/admin/fault` con la cabecera `X-Admin-Token` (valor de `FAULT_ADMIN_TOKEN`).
Sin token válido el endpoint devuelve 401, y si la variable está vacía queda desactivado.
También se pueden fijar valores iniciales con `ERROR_RATE` y `LATENCY_MS` en `.env`.

Durante un fallo, el backend responde 500 y el gateway responde 502. La carga y la inyección se lanzan en terminales distintas.

Informe del incidente: `docs/incidente.md` (*pendiente*). Las notas de una prueba previa están en `docs/notas-prueba-incidente.md`.

## Decisiones

### Cardinalidad

- Las labels de las métricas tienen valores acotados: `method`, `route` (ruta plantilla), `status` y `reason` (2 valores).
- No se usan como label identificadores de usuario, `trace_id`, URL completas ni rutas con identificadores. Ese detalle está en los logs y en las trazas, que sí admiten valores únicos.
- Las métricas de negocio no llevan labels por aula ni por usuario, porque el número de aulas no está acotado.

### Muestreo de trazas

- **Desarrollo:** 100 % (`OTEL_TRACES_SAMPLER=parentbased_traceidratio`, `OTEL_TRACES_SAMPLER_ARG=1.0`). Cada petición deja traza, lo que facilita depurar y reproducir el incidente.
- **Producción (propuesta):** muestreo en **cola** en un OpenTelemetry Collector (`tail_sampling`). Se conserva el **100 % de las trazas con error o con duración superior a 500 ms** y un **10 % del resto**. Un muestreo en cabeza del 10 % perdería el 90 % de las trazas con error, justo las que hacen falta para diagnosticar un incidente. El muestreo en cola decide cuando la traza ya ha terminado, con el resultado conocido. `parentbased` garantiza que el gateway y el backend toman la misma decisión para una misma petición.

### Objetivo de servicio

- **Indicador:** proporción de peticiones al gateway que se responden en menos de 500 ms.
- **Objetivo:** 99 % en ventanas de 5 minutos.

```promql
sum(rate(http_request_duration_seconds_bucket{job="gateway", le="0.5"}[5m]))
  / sum(rate(http_request_duration_seconds_count{job="gateway"}[5m]))
```

Se mide en el gateway porque es el punto de entrada y refleja la latencia que percibe el usuario.

### Retención (*pendiente*)

Valores y justificación para Prometheus y Loki.

### Seguridad

- No hay secretos en el repositorio: `.env` está en `.gitignore` y `.env.example` solo contiene valores de ejemplo.
- El endpoint de inyección de fallos requiere token y se desactiva si `FAULT_ADMIN_TOKEN` está vacío.
- *Pendiente:* contraseña de Grafana definida en `.env`.

## Tests

```bash
docker run --rm --network practica_2-dmoni_smartcampus-net -v "$PWD/app:/src:ro" -w /src/backend \
  --env-file .env -e DB_HOST=database --entrypoint python practica_2-dmoni-backend -m pytest -q
```

## Capturas

| Captura | Contenido |
|---------|-----------|
| `docs/capturas/jaeger-trazas-2-servicios.png` | Búsqueda de trazas `POST /bookings` con spans de gateway y backend |
| `docs/capturas/jaeger-cascada-reserva.png` | Cascada de una reserva: gateway → backend → PostgreSQL |
| `docs/capturas/jaeger-traza-error-fault-injection.png` | Traza con error; el span `fault_injection` registra la excepción |
| `docs/capturas/log-traza-mismo-trace-id.png` | Logs del gateway y del backend con el `trace_id` de esa traza |
