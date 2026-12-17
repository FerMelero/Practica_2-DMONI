# Informe del incidente simulado (17 dic 2026)

**Resumen:** durante 5 min 47 s el backend respondió con un 30 % de errores 500 y 800 ms de latencia añadida en `/rooms*` y `/bookings*`. El gateway propagó el fallo como 502. Lo detectó primero la alerta sobre logs, a los 1 min 37 s, y la traza señaló el span `fault_injection` del backend como culpable.

## 1. Estado normal (21:59 - 22:07)

Con `scripts/load.sh` el tráfico fue de ~8 peticiones/s en el backend y ~6,5 en el gateway, con 0 % de 5xx, p95 por debajo de 100 ms, SLO al 100 % y 0 alertas activas.
Captura: [`dashboard-estado-normal.png`](capturas/dashboard-estado-normal.png).

## 2. Inyección (22:07:45)

`scripts/fault.sh on 0.3 800`: un 30 % de respuestas 500 y 800 ms de latencia añadida, solo en el backend. Captura: [`terminal-inyeccion-fallo.png`](capturas/terminal-inyeccion-fallo.png).

## 3. Detección

| Alerta (severidad) | Firing | Desde el inicio |
|--------------------|--------|-----------------|
| `ErrorLogsBurst` backend y gateway (warning, ruler de Loki) | 22:09:22 | 1 min 37 s |
| `HighLatency` backend y gateway (warning) | 22:11:22 | 3 min 37 s |
| `HighErrorRate` gateway / backend (critical) | 22:11:37 / 22:11:52 | 3 min 52 s / 4 min 07 s |

Alertmanager agrupó los avisos por alerta y servicio y los entregó al webhook: los critical a `/critico` y los warning a `/warning` ([`webhook-notificaciones.png`](capturas/webhook-notificaciones.png), [`alertmanager-alertas-recibidas.png`](capturas/alertmanager-alertas-recibidas.png)).
Paneles que cambiaron ([`dashboard-incidente.png`](capturas/dashboard-incidente.png)):

- **Tasa de errores 5xx** subió hasta un ~33 %, por encima de la línea del 5 %.
- **Latencia p50 / p95 / p99** pasó de menos de 100 ms a más de 1 s de p95.
- **SLO < 500 ms (5 min)** bajó del 100 % al 0 %.
- **Peticiones por segundo** cayó a ~1/s: el generador de carga es secuencial y cada petición esperaba 800 ms.

## 4. Localización

Desde el panel de logs, la traza `97ee804fb0be40515ef72f30f7f73b4b` (`GET /rooms`, 810 ms, 502) recorre gateway → backend. El span culpable es **`backend / fault_injection`**: 800 ms (el 98,8 % de la traza), estado `ERROR` y excepción `InjectedFaultError`. Falla antes de llegar a PostgreSQL, porque la traza no tiene ningún span de base de datos.
Capturas: [`jaeger-traza-incidente.png`](capturas/jaeger-traza-incidente.png) y [`grafana-log-a-traza-jaeger.png`](capturas/grafana-log-a-traza-jaeger.png).

## 5. Causa

En Grafana, Explore → Loki con `{app="backend"} |= "fallo inyectado" | json | level="error"`, el enlace **Ver traza en Jaeger** de esta línea abre la traza anterior:

```json
{"level": "error", "service": "backend", "msg": "Fallo en la petición: Timeout consultando la base de datos (fallo inyectado)",
 "trace_id": "97ee804fb0be40515ef72f30f7f73b4b", "span_id": "7505ea75e8cc7b4f", "fault": true}
```

El gateway registra con el mismo `trace_id` el efecto: `Fallo llamando al backend: GET /rooms devolvió 500`.
Captura: [`grafana-log-error-enlace-traza.png`](capturas/grafana-log-error-enlace-traza.png).

## 6. Recuperación

`scripts/fault.sh off` a las **22:13:32**. Las alertas se resolvieron y Alertmanager envió los avisos `resolved`:
`HighErrorRate` a las 22:15:52 y 22:16:07 (2 min 20 s), `HighLatency` a las 22:17:07 y 22:17:22 (3 min 50 s) y `ErrorLogsBurst` a las 22:18:22 (4 min 50 s). Las ventanas de 5 minutos tardan en vaciarse de errores. El incidente consumió presupuesto: el SLO de la última hora quedó en el 93,9 % ([`dashboard-recuperacion.png`](capturas/dashboard-recuperacion.png)).

**Mejoras para detectarlo antes:**

1. **Alertas de error y latencia con dos ventanas** (*burn rate*): una corta de 1 min para avisar rápido y otra de 5 min para confirmar. Con solo 5 min, el tráfico sano previo diluyó los errores y `HighErrorRate` tardó casi 4 minutos.
2. **Alerta de caída de tráfico:** las peticiones bajaron un 85 % sin que saltara nada.
3. **Menos ruido:** un mismo fallo generó avisos críticos de gateway y backend. Una regla de inhibición que silencie el 502 del gateway cuando el backend ya tiene `HighErrorRate` dejaría un solo aviso, el del origen.
4. **Mantener la alerta sobre logs**, que fue la más rápida.
