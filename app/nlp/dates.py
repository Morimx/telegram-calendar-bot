"""Fechas en formato explicito: 'DD/MM [HH:MM]', 'hoy', 'mañana'.

Es el formato estricto de los comandos. El lenguaje natural libre
('el viernes que viene', 'en dos horas') llega en el Checkpoint 7.
"""

import re
from dataclasses import dataclass
from datetime import date, time, timedelta

DATE_RE = re.compile(r"^(\d{1,2})[/-](\d{1,2})(?:[/-](\d{4}))?$")
TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
RELATIVE = {"hoy": 0, "mañana": 1, "manana": 1}

FORMAT_HELP = (
    "Formato: DD/MM HH:MM (ej.: 25/11 15:00). "
    "Sin hora es un evento de día completo. También sirve «hoy» y «mañana»."
)


class DateParseError(ValueError):
    """El mensaje se le muestra al usuario."""


@dataclass(frozen=True)
class ParsedWhen:
    day: date
    at: time | None  # None = dia completo


def parse_explicit_when(text: str, today: date) -> tuple[ParsedWhen, str]:
    """Lee fecha y hora opcional del comienzo del texto. Devuelve el resto."""
    tokens = text.split()
    if not tokens:
        raise DateParseError(f"Falta la fecha. {FORMAT_HELP}")

    first = tokens[0].lower()
    if first in RELATIVE:
        day = today + timedelta(days=RELATIVE[first])
    else:
        match = DATE_RE.match(first)
        if not match:
            raise DateParseError(f"No entendí la fecha «{tokens[0]}». {FORMAT_HELP}")
        d, m, y = int(match[1]), int(match[2]), match[3]
        try:
            if y:
                day = date(int(y), m, d)
            else:
                day = date(today.year, m, d)
                if day < today:  # sin año y ya pasó: es del año que viene
                    day = date(today.year + 1, m, d)
        except ValueError:
            raise DateParseError(f"La fecha «{tokens[0]}» no existe.") from None

    at: time | None = None
    rest = tokens[1:]
    if rest:
        match = TIME_RE.match(rest[0])
        if match:
            hour, minute = int(match[1]), int(match[2])
            if hour > 23 or minute > 59:
                raise DateParseError(f"La hora «{rest[0]}» no existe.")
            at = time(hour, minute)
            rest = rest[1:]
    return ParsedWhen(day=day, at=at), " ".join(rest)
