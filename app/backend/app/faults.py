"""Inyección de fallos a demanda, para simular incidentes.

Valores iniciales por variables de entorno (ERROR_RATE 0..1, LATENCY_MS) y cambio en
caliente, sin reiniciar, con PUT /admin/fault (cabecera X-Admin-Token = FAULT_ADMIN_TOKEN).
Si FAULT_ADMIN_TOKEN está vacío, el endpoint de administración queda desactivado.
"""

import os
import random
import secrets
import time

from fastapi import APIRouter, Header, HTTPException
from opentelemetry import trace
from pydantic import BaseModel, Field

tracer = trace.get_tracer("smartcampus.backend")


class FaultConfig(BaseModel):
    error_rate: float = Field(ge=0, le=1, description="Probabilidad de devolver 500 (0..1)")
    latency_ms: int = Field(ge=0, le=30000, description="Latencia añadida a cada petición")


state = FaultConfig(
    error_rate=float(os.getenv("ERROR_RATE", "0")),
    latency_ms=int(os.getenv("LATENCY_MS", "0")),
)


class InjectedFaultError(Exception):
    """Fallo simulado: se comporta como un timeout de la base de datos."""


def inject_fault() -> None:
    """Dependencia de las rutas de negocio. Sin fallo configurado no crea ningún span."""
    if state.latency_ms == 0 and state.error_rate == 0:
        return
    # Span propio para que en Jaeger se vea exactamente dónde se va el tiempo o falla.
    # Al salir con excepción, el span queda en ERROR y con la excepción registrada.
    with tracer.start_as_current_span("fault_injection") as span:
        span.set_attribute("fault.latency_ms", state.latency_ms)
        span.set_attribute("fault.error_rate", state.error_rate)
        if state.latency_ms:
            time.sleep(state.latency_ms / 1000)
        if random.random() < state.error_rate:
            raise InjectedFaultError("Timeout consultando la base de datos (fallo inyectado)")


# ---------------------------------------------------------------- admin
router = APIRouter(prefix="/admin", tags=["admin"])


def _check_token(token: str | None) -> None:
    expected = os.getenv("FAULT_ADMIN_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=404)
    if not token or not secrets.compare_digest(token, expected):
        raise HTTPException(status_code=401, detail="Token incorrecto")


@router.get("/fault", response_model=FaultConfig)
def get_fault(x_admin_token: str | None = Header(default=None)):
    _check_token(x_admin_token)
    return state


@router.put("/fault", response_model=FaultConfig)
def set_fault(cfg: FaultConfig, x_admin_token: str | None = Header(default=None)):
    _check_token(x_admin_token)
    state.error_rate, state.latency_ms = cfg.error_rate, cfg.latency_ms
    return state
