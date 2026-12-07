"""Gateway de SmartCampus: punto de entrada (puerto 8080) que llama al backend por HTTP.

Existe para que una misma traza recorra dos servicios de aplicación:
cliente -> gateway -> backend -> PostgreSQL. La instrumentación automática de httpx
propaga el contexto (cabecera traceparent) en cada llamada al backend.
"""

import os

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from opentelemetry import trace
from smartobs import instrument, mark_error, setup_logging

BACKEND_URL = os.getenv("BACKEND_URL", "http://backend:8000")
TIMEOUT_S = float(os.getenv("BACKEND_TIMEOUT_S", "10"))

log = setup_logging()
tracer = trace.get_tracer("smartcampus.gateway")
client = httpx.AsyncClient(base_url=BACKEND_URL, timeout=TIMEOUT_S)

app = FastAPI(title="SmartCampus gateway")
instrument(app, log)


class UpstreamError(Exception):
    """El backend ha fallado (5xx) o no responde."""


@app.exception_handler(UpstreamError)
async def upstream_error_handler(request: Request, exc: UpstreamError):
    mark_error(exc)
    log.error("Fallo llamando al backend: %s", exc, extra={"upstream": "backend"})
    return JSONResponse({"detail": "Backend no disponible"}, status_code=502)


async def call_backend(method: str, path: str, **kwargs) -> httpx.Response:
    try:
        resp = await client.request(method, path, **kwargs)
    except httpx.HTTPError as exc:
        raise UpstreamError(f"{method} {path}: {type(exc).__name__}") from exc
    if resp.status_code >= 500:
        raise UpstreamError(f"{method} {path} devolvió {resp.status_code}")
    return resp


def relay(resp: httpx.Response) -> Response:
    return Response(content=resp.content, status_code=resp.status_code,
                    media_type=resp.headers.get("content-type"))


# ---------------------------------------------------------------- salud
@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/health/ready")
@app.get("/health/db")  # la web (frontend/web/app.js) comprueba la conexión con esta ruta
async def ready():
    """Listo si el backend (y a través de él la base de datos) responde."""
    try:
        await call_backend("GET", "/health/db")
    except UpstreamError:
        return JSONResponse({"status": "degraded", "database": "error"}, status_code=503)
    return {"status": "ok", "database": "ok"}


# ---------------------------------------------------------------- aulas
# Rutas explícitas (no un proxy genérico) para que la etiqueta `route` sea la plantilla.
@app.get("/rooms")
async def list_rooms():
    return relay(await call_backend("GET", "/rooms"))


@app.post("/rooms")
async def create_room(request: Request):
    return relay(await call_backend("POST", "/rooms", content=await request.body(),
                                    headers={"content-type": "application/json"}))


@app.get("/rooms/{room_id}")
async def get_room(room_id: int):
    return relay(await call_backend("GET", f"/rooms/{room_id}"))


@app.delete("/rooms/{room_id}")
async def delete_room(room_id: int):
    return relay(await call_backend("DELETE", f"/rooms/{room_id}"))


# ---------------------------------------------------------------- reservas
@app.get("/bookings")
async def list_bookings():
    return relay(await call_backend("GET", "/bookings"))


@app.get("/bookings/{booking_id}")
async def get_booking(booking_id: int):
    return relay(await call_backend("GET", f"/bookings/{booking_id}"))


@app.delete("/bookings/{booking_id}")
async def delete_booking(booking_id: int):
    return relay(await call_backend("DELETE", f"/bookings/{booking_id}"))


@app.post("/bookings")
async def create_booking(request: Request):
    """Comprueba primero que el aula existe y luego crea la reserva: dos llamadas al backend
    dentro de un span manual, que en Jaeger se ven como una cascada."""
    body = await request.json()
    with tracer.start_as_current_span(
        "gateway.create_booking", record_exception=False, set_status_on_exception=False
    ) as span:
        aula_id = body.get("aula_id")
        span.set_attribute("booking.aula_id", aula_id if isinstance(aula_id, int) else -1)

        room = await call_backend("GET", f"/rooms/{aula_id}")
        if room.status_code != 200:
            span.set_attribute("booking.result", "room_not_found")
            return relay(room)

        span.set_attribute("booking.room_capacity", room.json().get("capacidad", 0))
        resp = await call_backend("POST", "/bookings", json=body)
        span.set_attribute("booking.result", "created" if resp.status_code == 201 else "rejected")
        return relay(resp)
