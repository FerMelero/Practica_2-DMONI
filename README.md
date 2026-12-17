# SmartCampus: observabilidad integral

Práctica 2 de Despliegue y Monitorización en la Nube (UCJC).

La aplicación SmartCampus (gestión de aulas y reservas) incorpora observabilidad con las tres señales:
**métricas** (Prometheus y Grafana, con alertas en Alertmanager), **logs** (Fluent Bit y Loki) y **trazas** (OpenTelemetry y Jaeger), enlazadas entre sí mediante el `trace_id`.

## Arranque

```bash
cp .env.example .env          # opcional: cambiar contraseñas (sin .env se usan los valores de ejemplo)
docker compose up -d --build
docker compose ps             # todos en running; los que tienen healthcheck, en healthy
scripts/load.sh 300           # genera 5 minutos de tráfico
```

Parada: `docker compose down` (conserva los datos) o `docker compose down -v` (borra también los volúmenes).

| Interfaz | URL | Acceso |
|----------|-----|--------|
| Grafana | http://localhost:3000 | `admin` / `GRAFANA_ADMIN_PASSWORD` de `.env` (por defecto `cambia-esta-clave`) |
| Prometheus | http://localhost:9090 | |
| Alertmanager | http://localhost:9093 | |
| Jaeger | http://localhost:16686 | |
| API (gateway) | http://localhost:8080 | punto de entrada |
| Web | http://localhost:8081 | |

Al entrar en Grafana se abre directamente el dashboard **SmartCampus · Golden Signals**.

## Arquitectura

```
cliente ──► frontend (nginx, :8081) ──► gateway (:8080) ──► backend (:8000) ──► PostgreSQL
                                           │                   │
                   trazas (OTLP) ──────────┴───────────────────┴──► otel-collector ──► Jaeger
                   logs (stdout) ──────────┴───────────────────┴──► Fluent Bit ──────► Loki
                   métricas (/metrics) ◄── Prometheus ◄── node-exporter, cAdvisor
                                              │
                                              └── alertas ──► Alertmanager ──► webhook

                   Grafana: dashboards sobre Prometheus y Loki, trazas de Jaeger
```

| Servicio | Puerto | Descripción |
|----------|--------|-------------|
| gateway  | 8080   | Punto de entrada de la API (FastAPI). Reenvía cada petición al backend por HTTP |
| backend  | 8000   | API con la lógica de negocio y el acceso a la base de datos (FastAPI). Incluye la inyección de fallos |
| database | 5433 (host) | PostgreSQL 16 |
| frontend | 8081   | Web estática servida por nginx; las llamadas a `/api/*` van al gateway |
| prometheus | 9090 | Métricas y evaluación de las reglas de alerta |
| node-exporter, cadvisor | internos | Métricas del equipo y de cada contenedor |
| alertmanager | 9093 | Agrupa las alertas y las envía al webhook |
| webhook | interno | Receptor de las notificaciones (`docker compose logs -f webhook`) |
| loki | 3100 | Almacén de logs |
| fluent-bit | 24224 (solo local) | Recoge los logs de gateway y backend y los envía a Loki |
| otel-collector | 4317 / 4318 | Recibe las trazas (OTLP gRPC / HTTP), las muestrea y las envía a Jaeger |
| jaeger | 16686 | Jaeger v2 (2.20.0) |
| grafana | 3000 | Dashboards, Explore y correlación entre señales |

Puertos distintos de los habituales del enunciado: la web pasa al **8081** porque el **8080** es el gateway, y PostgreSQL se publica en el **5433** para no chocar con un PostgreSQL instalado en el equipo.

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
prometheus/             prometheus.yml (scrape) y alert.rules.yml (alertas)
alertmanager/           alertmanager.yml (rutas, agrupación e inhibición)
fluent-bit/             fluent-bit.conf
loki/                   loki.yml (almacenamiento y retención) y rules/ (alertas sobre logs)
otel-collector/         config.yaml (muestreo y batch)
grafana/
  provisioning/         fuentes de datos y proveedor de dashboards
  dashboards/           JSON del dashboard
scripts/
  load.sh               generador de carga
  fault.sh              activa y desactiva fallos en el backend
docs/                   informe del incidente y capturas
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

**Prometheus** recoge 10 targets cada 15 s:

- La aplicación: `gateway` y `backend`.
- El propio `prometheus`.
- `node-exporter`: CPU, memoria y disco del equipo.
- `cadvisor`: CPU y memoria de cada contenedor.
- El resto de la pila (`alertmanager`, `loki`, `fluent-bit`, `otel-collector` y `grafana`), para saber también si falla la propia observabilidad.

**Grafana** se configura como código: las fuentes de datos (`grafana/provisioning/datasources/`) y el dashboard (`grafana/dashboards/`) se cargan solos al arrancar. El dashboard **SmartCampus · Golden Signals** tiene una variable **Servicio** (gateway, backend o ambos) y estas filas:

| Fila | Paneles |
|------|---------|
| Resumen | Servicios UP, SLO a 5 min y a 1 h, alertas activas |
| Tráfico | Peticiones por segundo, por servicio y por ruta |
| Errores | Tasa de errores 5xx (%) con el umbral del 5 %, respuestas por código |
| Latencia | p50 / p95 / p99 con el umbral de 500 ms, p95 por ruta |
| Saturación | CPU del equipo, CPU y memoria (% del límite) por contenedor |
| Negocio | Reservas creadas y rechazadas |
| Logs (Loki) | Volumen de logs por nivel, errores en logs por servicio, logs de error y warning |

Los paneles con umbral se colorean (verde, naranja y rojo) y las alertas activas aparecen como anotaciones rojas sobre las gráficas.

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

- **Recogida:** Docker entrega a Fluent Bit el stdout de gateway y backend con el driver `fluentd` (sección `logging` del compose). Fluent Bit convierte cada línea en campos y la envía a Loki. `docker compose logs` sigue funcionando porque Docker guarda además una copia local.
- **Labels en Loki:** solo `app` (gateway o backend) y `env` (development). `trace_id`, `usuario`, `route` y las URL siguen dentro del JSON y se filtran en LogQL con `| json`. Comprobación: `curl -s localhost:3100/loki/api/v1/labels` devuelve `["app","env"]`.
- **Datos personales:** el único dato personal de la aplicación es `usuario` (quien reserva). En los logs aparece enmascarado (`us***`) y nunca entra en trazas ni en métricas. Como segunda barrera, Fluent Bit elimina los campos `email`, `password` y `documento` si algún log los trajera.

Consultas LogQL útiles:

```logql
{env="development"} | json | level="error"                              # errores de todos los servicios
{app="backend"} |= "fallo inyectado" | json                             # filtro de texto (va primero: es lo más rápido)
sum by (app) (rate({env="development"} | json | level="error" [1m]))    # tasa de errores por servicio
```

### Trazas

- **Instrumentación automática** con `opentelemetry-instrument`: FastAPI, httpx y psycopg. El contexto viaja del gateway al backend en la cabecera `traceparent`.
- **Spans manuales con atributos de negocio:**
  - `gateway.create_booking`: `booking.aula_id`, `booking.room_capacity`, `booking.result`.
  - `booking.create` (backend): `booking.aula_id`, `booking.weekday`, `booking.duration_minutes`, `booking.result`, `booking.id`.
  - `fault_injection` (backend): solo existe con un fallo activo e incluye `fault.latency_ms` y `fault.error_rate`.
- **Errores:** las respuestas 5xx marcan el span con estado `ERROR` y `record_exception`. Los rechazos de negocio (404, 409) no se consideran errores.
- **Nombres de servicio:** `service.name` es `gateway` o `backend`. Un `POST /bookings` genera 11 spans repartidos entre los dos servicios.
- **Envío:** OTLP/HTTP al **OpenTelemetry Collector**, que aplica `memory_limiter`, muestreo probabilístico y `batch`, y reenvía a Jaeger v2 por OTLP/gRPC. Se usa Jaeger 2.20.0 porque a partir de la 2.21 desaparece la API `/api/services` que usa la lista de verificación.

Comprobación: `curl -s localhost:16686/api/services` devuelve `backend` y `gateway`, más `jaeger`, que se traza a sí mismo.

### Correlación entre señales

- **De log a traza:** el `trace_id` de cada log es el mismo que el de su traza. La fuente Loki de Grafana tiene un *derived field* (`TraceID`, expresión `"trace_id":\s*"(\w+)"`) que convierte ese valor en el enlace **Ver traza en Jaeger**. En Explore → Loki, al desplegar un log de error, el enlace abre la cascada de esa petición en un panel al lado.
- **De traza a logs:** la fuente Jaeger tiene *Trace to logs* hacia Loki. Desde una traza, **Related logs** muestra las líneas de todos los servicios con ese `trace_id`.
- Las dos están en `grafana/provisioning/datasources/datasources.yml`, así que funcionan en un equipo limpio sin configurar nada a mano.

## Alertas

Las reglas están en `prometheus/alert.rules.yml`. Cada una lleva `for`, la etiqueta `severity` y las anotaciones `summary` (qué pasa) y `runbook` (qué mirar primero y en qué panel).

| Alerta | Condición | for | Severidad | Por qué |
|--------|-----------|-----|-----------|---------|
| `AppDown` | `up == 0` en gateway o backend | 1m | critical | El servicio no responde: nadie puede usar la aplicación |
| `HighErrorRate` | más del 5 % de respuestas 5xx en 5 min | 1m | critical | Síntoma directo que nota el usuario |
| `HighLatency` | p95 por encima de 500 ms | 2m | warning | Coincide con el objetivo de servicio: la aplicación va lenta pero funciona |
| `HostHighCpuUsage` | CPU del equipo por encima del 85 % | 5m | warning | Saturación: suele anticipar latencia y errores |
| `ContainerHighMemory` | un contenedor por encima del 85 % de su límite de memoria | 2m | warning | Saturación: al 100 %, Docker mata el contenedor (OOM) |
| `MonitoringTargetDown` | cualquier otro target caído | 2m | warning | Se pierde parte de la observabilidad |
| `ErrorLogsBurst` (Loki) | más de 10 líneas de error en 5 min en un servicio | 1m | warning | Alerta sobre logs (ruler de Loki, `loki/rules/`) |

Las reglas siguen un enfoque de síntomas: las critical avisan de lo que sufre el usuario (disponibilidad y errores) y las de recursos se quedan en warning. Para que `ContainerHighMemory` tenga sentido, gateway y backend tienen un límite de 256 MB.

**Alertmanager** (`alertmanager/alertmanager.yml`):

- Agrupa por `alertname` y `job`: un aviso por alerta y servicio.
- Envía las critical al receptor `equipo-critico` y el resto a `equipo-warning`. Los dos apuntan al webhook local (`/critico` y `/warning`), que escribe cada aviso en su log.
- Inhibición: si un servicio tiene `AppDown`, no se envían sus avisos warning.
- `send_resolved: true` avisa también cuando la alerta se resuelve.

Para ver los avisos recibidos:

```bash
docker compose logs webhook --no-log-prefix | grep '"POST"' | jq -r '.body | fromjson | "\(.receiver) \(.status) \([.alerts[].labels.alertname] | unique)"'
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

**Informe del incidente:** [`docs/incidente.md`](docs/incidente.md), que recorre alerta → traza → log con los tiempos medidos. Las notas de una prueba previa, hecha solo con Jaeger, están en `docs/notas-prueba-incidente.md`.

## Decisiones

### Nombres y cardinalidad

- Las métricas propias siguen la convención `<namespace>_<nombre>_<unidad>` (`smartcampus_bookings_created_total`): `_total` en los counters y `_seconds` en las duraciones. `http_requests_total` y `http_request_duration_seconds` conservan el nombre que pide el enunciado, que es el habitual de las métricas HTTP; el servicio se distingue por la label `job`.
- Las labels de las métricas tienen valores acotados: `method`, `route` (ruta plantilla), `status` y `reason` (2 valores).
- No se usan como label identificadores de usuario, `trace_id`, URL completas ni rutas con identificadores. Ese detalle está en los logs y en las trazas, que sí admiten valores únicos.
- Las métricas de negocio no llevan labels por aula ni por usuario, porque el número de aulas no está acotado.
- En Loki se aplica lo mismo: solo `app` y `env` son labels (cada combinación crea un *stream*), y Loki rechaza más de 5 labels por stream (`max_label_names_per_series`).
- **Se descartan las series que nadie usa.** Grafana publicaba unas 6.600 series internas, más de la mitad de todo Prometheus (12.500). De ellas solo se guardan las 4 de proceso. De cAdvisor solo se guardan CPU, memoria y límite de memoria. Las dos cosas se hacen con `metric_relabel_configs` en `prometheus.yml`.

### Retención

| Señal | Retención | Justificación |
|-------|-----------|---------------|
| Métricas (Prometheus) | **15 días o 2 GB**, lo primero que se alcance | Dos semanas permiten comparar con el mismo día de la semana anterior y revisar un incidente después de un fin de semana. Con el filtrado, Prometheus ingiere ~400 muestras/s, unos 50 MB al día comprimidos y ~0,8 GB en 15 días; el límite de 2 GB protege el disco. Un histórico de meses necesitaría almacenamiento remoto con *downsampling* (Thanos o Mimir). |
| Logs (Loki) | **7 días** (`retention_period: 168h`, lo aplica el compactor) | Es la señal más voluminosa: con la carga de prueba llegan ~1,2 KB/s, unos 100 MB al día sin comprimir. Sirven para diagnosticar incidentes recientes; las tendencias largas ya las dan las métricas. Además contienen datos de usuarios, aunque enmascarados, y por minimización (RGPD) conviene guardarlos solo el tiempo útil. |
| Trazas (Jaeger) | En memoria; se pierden al reiniciar | Suficiente en desarrollo. En producción haría falta un almacenamiento persistente (Elasticsearch, Cassandra o Badger) con 2-3 días de retención y el muestreo del apartado siguiente. |

Los valores de Prometheus se cambian en `.env` (`PROMETHEUS_RETENTION_TIME` y `PROMETHEUS_RETENTION_SIZE`).

### Objetivo de servicio

- **Indicador:** proporción de peticiones al gateway que se responden en menos de 500 ms.
- **Objetivo:** 99 % en ventanas de 5 minutos.

```promql
sum(rate(http_request_duration_seconds_bucket{job="gateway", le="0.5"}[5m]))
  / sum(rate(http_request_duration_seconds_count{job="gateway"}[5m]))
```

Se mide en el gateway porque es el punto de entrada y refleja la latencia que percibe el usuario. El dashboard lo muestra a 5 minutos y a 1 hora, en rojo por debajo del 99 %. La alerta `HighLatency` (p95 > 500 ms) avisa antes de que se incumpla de forma sostenida.

### Muestreo de trazas

- **Desarrollo:** 100 %. La aplicación envía todas las trazas y el Collector conserva el porcentaje de `TRACE_SAMPLING_PERCENTAGE` (100 en `.env.example`). Cada petición deja traza, lo que facilita depurar y reproducir el incidente.
- **Producción (propuesta):** muestreo en **cola** en el Collector (`tail_sampling`). Se conserva el **100 % de las trazas con error o de más de 500 ms** y un **10 % del resto**. Un muestreo en cabeza del 10 % perdería el 90 % de las trazas con error, que son justo las que hacen falta para diagnosticar un incidente. El muestreo en cola decide cuando la traza ya ha terminado y se conoce su resultado. Como el Collector ya está entre la aplicación y Jaeger, el cambio solo afecta a su configuración, no a la aplicación.

### Seguridad

- No hay secretos en el repositorio: `.env` está en `.gitignore` y `.env.example` solo contiene valores de ejemplo, que son también los valores por defecto del compose.
- Grafana no usa `admin/admin`: la contraseña sale de `GRAFANA_ADMIN_PASSWORD`, el registro de usuarios y el acceso anónimo están desactivados, y la API responde 401 a la contraseña de fábrica.
- El endpoint de inyección de fallos requiere token y se desactiva si `FAULT_ADMIN_TOKEN` está vacío.
- Alertmanager no guarda credenciales. Un receptor real como Slack o el correo leería el secreto de un fichero (`api_url_file`, `auth_password_file`).
- El puerto de Fluent Bit (24224) solo escucha en `127.0.0.1`.

## Lista de verificación

Comprobada en un entorno limpio (`docker compose down -v` y `docker compose up -d --build`):

| Qué se comprueba | Comando | Resultado |
|------------------|---------|-----------|
| Contenedores | `docker compose ps` | 14 en running y los 11 con healthcheck en healthy. Loki, Fluent Bit y el Collector no tienen shell para un healthcheck; los vigila Prometheus (`MonitoringTargetDown`) |
| Métricas de la app | `curl -s localhost:8080/metrics \| grep http_requests_total` | Series con `method`, `route` y `status` |
| Targets | `curl -s localhost:9090/api/v1/targets` | 10 targets con `"health":"up"` |
| Reglas | `curl -s localhost:9090/api/v1/rules` | 6 reglas cargadas: las 4 obligatorias y 2 más |
| Alertas | `curl -s localhost:9093/api/v2/alerts` | Durante el incidente, `HighErrorRate`, `HighLatency` y `ErrorLogsBurst` activas |
| Logs | `curl -s localhost:3100/loki/api/v1/labels` | `["app","env"]` |
| Trazas | `curl -s localhost:16686/api/services` | `backend` y `gateway` (más `jaeger`) |
| Fuentes de Grafana | `curl -s -u admin:<contraseña> localhost:3000/api/datasources` | Prometheus, Loki, Jaeger y Alertmanager |
| Correlación | Explore → Loki → log de error → Ver traza en Jaeger | Se abre la traza de ese log |

## Tests

```bash
docker run --rm --network practica_2-dmoni_smartcampus-net -v "$PWD/app:/src:ro" -w /src/backend \
  --env-file .env -e DB_HOST=database --entrypoint python practica_2-dmoni-backend -m pytest -q
```

## Capturas

Todas están en `docs/capturas/`.

| Captura | Contenido |
|---------|-----------|
| `prometheus-targets-up.png` | Los 10 targets de Prometheus en UP |
| `dashboard-estado-normal.png` | Dashboard de Golden Signals con tráfico sano |
| `dashboard-incidente.png` | El mismo dashboard durante el incidente |
| `dashboard-recuperacion.png` | El incidente completo: estado normal, fallo y recuperación |
| `prometheus-alertas-firing.png` | `HighErrorRate` y `HighLatency` en firing, con su runbook |
| `alertmanager-alertas-recibidas.png` | Alertas recibidas y agrupadas en Alertmanager |
| `webhook-notificaciones.png` | Avisos `firing` y `resolved` entregados al webhook |
| `grafana-explore-loki-errores.png` | Explore de Loki con una consulta LogQL de errores |
| `grafana-log-error-enlace-traza.png` | Log de error desplegado con el enlace a su traza |
| `grafana-log-a-traza-jaeger.png` | El salto del log a su traza de Jaeger dentro de Grafana |
| `jaeger-traza-incidente.png` | Traza gateway → backend con el span `fault_injection` en ERROR y su excepción |
| `jaeger-trazas-2-servicios.png` | Búsqueda de trazas `POST /bookings` con spans de gateway y backend |
| `jaeger-cascada-reserva.png` | Cascada de una reserva: gateway → backend → PostgreSQL |
| `jaeger-traza-error-fault-injection.png` | Traza con error de la prueba previa |
| `log-traza-mismo-trace-id.png` | Logs del gateway y del backend con el mismo `trace_id` |
| `terminal-inyeccion-fallo.png`, `terminal-recuperacion.png` | Activación y desactivación del fallo |
| `terminal-verificacion-1.png`, `terminal-verificacion-2.png` | Lista de verificación ejecutada |
