"""Observabilidad común a los servicios de SmartCampus (gateway y backend).

- Logs JSON por stdout con ts, level, service, msg, trace_id, span_id (+ route, status...).
- Métricas Prometheus: http_requests_total y http_request_duration_seconds.
- Middleware que mide cada petición con la RUTA PLANTILLA (/bookings/{booking_id}),
  nunca la URL real, para no disparar la cardinalidad.
- Errores no controlados: se marcan en la traza (ERROR + record_exception) y se loguean.

Las trazas las crea la instrumentación automática (opentelemetry-instrument); aquí solo
se leen el trace_id y el span_id del span activo para meterlos en cada log.
"""

import json
import logging
import os
import sys
import time
from datetime import UTC, datetime

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

SERVICE_NAME = os.getenv("OTEL_SERVICE_NAME", "smartcampus")
APP_ENV = os.getenv("APP_ENV", "development")

# Rutas que no cuentan como tráfico de usuario: ni métricas ni log de acceso.
EXCLUDED_PATHS = ("/metrics", "/health")

# ---------------------------------------------------------------- métricas
HTTP_REQUESTS = Counter(
    "http_requests_total",
    "Peticiones HTTP atendidas",
    ["method", "route", "status"],
)
HTTP_DURATION = Histogram(
    "http_request_duration_seconds",
    "Duración de las peticiones HTTP en segundos",
    ["method", "route"],
    # Cubos alrededor del objetivo de 500 ms (SLO) para que p95/p99 sean precisos.
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 10),
)


# ---------------------------------------------------------------- logs
# Campos extra que se copian del `extra=` de cada llamada al JSON del log.
EXTRA_FIELDS = (
    "route", "method", "status", "duration_ms", "error", "upstream",
    "booking_id", "aula_id", "usuario", "fault",
)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ctx = trace.get_current_span().get_span_context()
        entry = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "service": SERVICE_NAME,
            "env": APP_ENV,
            "msg": record.getMessage(),
            "trace_id": format(ctx.trace_id, "032x") if ctx.is_valid else None,
            "span_id": format(ctx.span_id, "016x") if ctx.is_valid else None,
        }
        for field in EXTRA_FIELDS:
            if hasattr(record, field):
                entry[field] = getattr(record, field)
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False)


def setup_logging() -> logging.Logger:
    """Un único handler JSON en stdout para la app y para uvicorn."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())
    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers = []
        lg.propagate = True
    # El log de acceso lo escribe nuestro middleware (con route plantilla y trace_id).
    logging.getLogger("uvicorn.access").disabled = True
    # httpx loguea cada llamada con la URL completa: redundante con las trazas.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return logging.getLogger(SERVICE_NAME)


def mask(value: str | None) -> str | None:
    """Enmascara datos personales para los logs: 'fmelero' -> 'fm***'."""
    if not value:
        return value
    return value[:2] + "***"


# ---------------------------------------------------------------- middleware
def instrument(app: FastAPI, log: logging.Logger) -> None:
    """Añade /metrics, el middleware de métricas + log de acceso y el manejo de errores."""

    @app.get("/metrics", include_in_schema=False)
    def metrics():
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.middleware("http")
    async def observe(request: Request, call_next):
        path = request.url.path
        if path.startswith(EXCLUDED_PATHS):
            return await call_next(request)

        start = time.perf_counter()
        try:
            response = await call_next(request)
            status = response.status_code
        except Exception as exc:  # error no controlado: 500 y queda en traza y log
            span = trace.get_current_span()
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, str(exc)))
            log.error("Error no controlado: %s", exc, exc_info=exc,
                      extra={"route": _route(request), "method": request.method, "status": 500})
            response = JSONResponse({"detail": "Error interno"}, status_code=500)
            status = 500

        elapsed = time.perf_counter() - start
        route = _route(request)
        HTTP_REQUESTS.labels(request.method, route, str(status)).inc()
        HTTP_DURATION.labels(request.method, route).observe(elapsed)

        level = logging.ERROR if status >= 500 else logging.WARNING if status >= 400 else logging.INFO
        log.log(level, "%s %s -> %s", request.method, route, status,
                extra={"route": route, "method": request.method, "status": status,
                       "duration_ms": round(elapsed * 1000, 1)})
        return response


def mark_error(exc: Exception) -> None:
    """Marca el span activo como fallido con la excepción (para errores que sí controlamos)."""
    span = trace.get_current_span()
    span.record_exception(exc)
    span.set_status(Status(StatusCode.ERROR, str(exc)))


def _route(request: Request) -> str:
    """Ruta plantilla de FastAPI (/bookings/{booking_id}); 'unmatched' si no hay ruta (404)."""
    route = request.scope.get("route")
    return getattr(route, "path", None) or "unmatched"
