"""Resultado del interprete. Es solo una descripcion de lo pedido: el
interprete nunca ejecuta nada. Quien ejecuta valida todo de nuevo."""

import enum
from datetime import date, datetime, time

from pydantic import BaseModel, Field


class Intent(str, enum.Enum):
    CREATE = "create"
    QUERY = "query"
    RESCHEDULE = "reschedule"
    DELETE = "delete"
    ADD_REMINDER = "add_reminder"
    AFFIRM = "affirm"  # "si", "dale" sin mas datos
    DECLINE = "decline"  # "no", "no gracias"
    UNKNOWN = "unknown"


class NotifyClause(BaseModel):
    """'avisame 30 minutos antes', 'avisale a Juan y Pedro una hora antes'."""

    include_self: bool = False
    names: list[str] = Field(default_factory=list)
    everyone: bool = False  # "a todos"
    both: bool = False  # "a los dos"
    offsets: list[int] = Field(default_factory=list)  # segundos; vacio = no dicho


class ParsedCommand(BaseModel):
    intent: Intent
    title: str | None = None
    day: date | None = None
    at: time | None = None
    all_day: bool = False
    # "a las 3" sin mañana/tarde: hay que preguntar.
    ambiguous_hour: int | None = None
    ambiguous_minute: int = 0
    # "en 30 minutos": instante exacto, ya resuelto.
    moment: datetime | None = None
    rrule: str | None = None
    recurrence_label: str | None = None
    notify: list[NotifyClause] = Field(default_factory=list)
    # Para buscar un evento existente (cambiar / cancelar).
    keywords: list[str] = Field(default_factory=list)
    # "eliminalo", "borrala": se refiere al evento del que se venia hablando.
    pronoun: bool = False
    # "Recordale a mama ...": el evento es para otra persona; quien lo carga
    # no recibe los avisos por defecto.
    for_others: bool = False
    # "a las 11 am y 11 pm": mas horarios. Se crea un evento por cada uno
    # (Google no admite dos horas en un mismo evento). extra_days va alineado.
    extra_times: list[time] = Field(default_factory=list)
    extra_days: list[date | None] = Field(default_factory=list)
    filter_day: date | None = None
    # Consultas.
    range_start: date | None = None
    range_end: date | None = None  # exclusivo
    range_label: str | None = None
