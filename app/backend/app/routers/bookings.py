import logging
from datetime import date, datetime

from fastapi import APIRouter, HTTPException, Response, status
from opentelemetry import trace
from prometheus_client import Counter
from smartobs import mask

from app import services
from app.models import Booking, BookingCreate

router = APIRouter(prefix="/bookings", tags=["bookings"])
log = logging.getLogger("smartcampus.bookings")
tracer = trace.get_tracer("smartcampus.backend")

# Métricas de negocio (<namespace>_<nombre>_<unidad>). `reason` tiene solo 2 valores.
BOOKINGS_CREATED = Counter(
    "smartcampus_bookings_created_total", "Reservas de aula creadas"
)
BOOKINGS_REJECTED = Counter(
    "smartcampus_bookings_rejected_total", "Reservas rechazadas", ["reason"]
)
for _reason in ("room_not_found", "overlap"):
    BOOKINGS_REJECTED.labels(_reason)  # las series existen a 0 desde el arranque


@router.get("", response_model=list[Booking])
def list_bookings():
    return services.list_bookings()


@router.get("/{booking_id}", response_model=Booking)
def get_booking(booking_id: int):
    try:
        return services.get_booking(booking_id)
    except services.BookingNotFoundError:
        raise HTTPException(status_code=404, detail="Reserva no encontrada")


@router.post("", response_model=Booking, status_code=status.HTTP_201_CREATED)
def create_booking(data: BookingCreate):
    # Span manual con atributos de negocio (nunca el usuario: es dato personal).
    # 404/409 son rechazos de negocio, no fallos: no marcan el span en ERROR.
    with tracer.start_as_current_span(
        "booking.create", record_exception=False, set_status_on_exception=False
    ) as span:
        span.set_attribute("booking.aula_id", data.aula_id)
        span.set_attribute("booking.weekday", date.fromisoformat(data.fecha).strftime("%A").lower())
        span.set_attribute("booking.duration_minutes", _minutes(data.hora_fin) - _minutes(data.hora_inicio))
        try:
            booking = services.create_booking(data)
        except services.RoomNotFoundError:
            span.set_attribute("booking.result", "room_not_found")
            BOOKINGS_REJECTED.labels("room_not_found").inc()
            raise HTTPException(status_code=404, detail="Aula no encontrada")
        except services.BookingOverlapError:
            span.set_attribute("booking.result", "overlap")
            BOOKINGS_REJECTED.labels("overlap").inc()
            log.warning("Reserva rechazada por solape",
                        extra={"aula_id": data.aula_id, "usuario": mask(data.usuario)})
            raise HTTPException(status_code=409, detail="Ya existe una reserva solapada para esa aula")
        span.set_attribute("booking.result", "created")
        span.set_attribute("booking.id", booking.id)
        BOOKINGS_CREATED.inc()
        log.info("Reserva creada", extra={"booking_id": booking.id, "aula_id": data.aula_id,
                                           "usuario": mask(data.usuario)})
        return booking


def _minutes(hhmm: str) -> int:
    t = datetime.strptime(hhmm, "%H:%M")
    return t.hour * 60 + t.minute


@router.delete("/{booking_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_booking(booking_id: int):
    try:
        services.delete_booking(booking_id)
    except services.BookingNotFoundError:
        raise HTTPException(status_code=404, detail="Reserva no encontrada")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
