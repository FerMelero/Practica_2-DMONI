import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from smartobs import instrument, mark_error, setup_logging

from app import faults
from app.db import check_connection
from app.routers import bookings, rooms

log = setup_logging()

app = FastAPI(title="SmartCampus backend")
instrument(app, log)

# Las rutas de negocio pasan por la inyección de fallos; /health y /admin no.
app.include_router(rooms.router, dependencies=[Depends(faults.inject_fault)])
app.include_router(bookings.router, dependencies=[Depends(faults.inject_fault)])
app.include_router(faults.router)


@app.exception_handler(faults.InjectedFaultError)
async def injected_fault_handler(request: Request, exc: faults.InjectedFaultError):
    mark_error(exc)
    log.error("Fallo en la petición: %s", exc, extra={"fault": True})
    return JSONResponse({"detail": "Error interno"}, status_code=500)


@app.exception_handler(psycopg.OperationalError)
async def db_error_handler(request: Request, exc: psycopg.OperationalError):
    mark_error(exc)
    log.error("Base de datos no disponible: %s", exc)
    return JSONResponse({"detail": "Base de datos no disponible"}, status_code=503)


@app.get("/health")
def health():
    """Liveness: el proceso responde. No toca la base de datos."""
    return {"status": "ok"}


@app.get("/health/db")
def health_db():
    """Readiness: comprueba la comunicación backend -> base de datos."""
    try:
        check_connection()
    except psycopg.Error:
        raise HTTPException(status_code=503, detail="Base de datos no disponible")
    return {"status": "ok", "database": "ok"}
