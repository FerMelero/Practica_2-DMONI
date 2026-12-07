# Notas de la prueba de incidente (5 dic 2026)

Prueba realizada solo con la aplicación y Jaeger, sin Prometheus ni Grafana.
Sirve de base para `docs/incidente.md`, que se completará repitiendo el incidente con alertas.

- Inyección: `scripts/fault.sh on 0.5 800` (50 % de errores y 800 ms de latencia en el backend), sobre las 12:57.
- Recuperación: `scripts/fault.sh off` a las 13:03:30. La desactivación prevista a las 12:59 no se ejecutó porque se introdujo en la terminal ocupada por `load.sh`; la carga y la inyección deben lanzarse en terminales distintas.
- Traza afectada: `eb250b0cfd9d30c4d04da8900bc8037b` (GET /rooms, 848 ms, 502).
  - Span culpable: `backend / fault_injection`, de 804 ms y en ERROR, con la excepción
    `InjectedFaultError: Timeout consultando la base de datos (fallo inyectado)`.
  - Propagación: backend 500, gateway 500 en la llamada y 502 al cliente.
  - No hay ningún SELECT: la petición falla antes de llegar a Postgres.
- Log que explica la causa (mismo trace_id):
  `{"level": "error", "service": "backend", "msg": "Fallo en la petición: Timeout consultando la base de datos (fallo inyectado)", "trace_id": "eb250b0c...", ...}`
- Observación adicional (traza sana de POST /bookings): `backend GET /rooms/{room_id}` tarda unos 45 ms y su SELECT solo 3 ms.
  El resto es abrir una conexión nueva a Postgres en cada petición, porque no hay pool de conexiones.
  Mejora propuesta: un pool (psycopg_pool).

Capturas: `capturas/jaeger-traza-error-fault-injection.png` y `capturas/log-traza-mismo-trace-id.png`.
