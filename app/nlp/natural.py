"""Fechas, horas y recurrencias en español rioplatense, por reglas.

Todo es determinista: una frase se entiende siempre igual. Lo que no encaja
en estas reglas NO se adivina; quien llama debe pedir aclaracion.

Cada buscador devuelve el dato y el tramo (span) del texto que ocupo, para
poder quitarlo y quedarse con el titulo.
"""

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

Span = tuple[int, int]

WEEKDAYS = {
    "lunes": 0, "martes": 1, "miercoles": 2, "miércoles": 2, "jueves": 3,
    "viernes": 4, "sabado": 5, "sábado": 5, "domingo": 6,
}  # fmt: skip
WD = r"lunes|martes|mi[eé]rcoles|jueves|viernes|s[aá]bados?|domingos?"
WD_NAMES = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábados", "domingos"]
WD_SINGULAR = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
WD_CODES = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
MONTHS = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7,
    "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11,
    "diciembre": 12,
}  # fmt: skip
MONTH_RE = "|".join(MONTHS)
NUM_WORDS = {
    "un": 1, "una": 1, "uno": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6,
    "siete": 7, "ocho": 8, "nueve": 9, "diez": 10, "quince": 15, "veinte": 20,
    "treinta": 30, "media": 0.5,
}  # fmt: skip
NUM = r"\d{1,4}|" + "|".join(NUM_WORDS)
UNIT_SECONDS = {"min": 60, "hora": 3600, "hs": 3600, "h": 3600, "dia": 86400, "semana": 604800}
UNIT = r"minutos?|mins?|horas?|hs|h|d[ií]as?|semanas?"
ORDINALS = {
    "primer": 1, "primero": 1, "segundo": 2, "tercer": 3, "tercero": 3, "cuarto": 4,
    "ultimo": -1, "último": -1,
}  # fmt: skip
PREFIX = r"(?P<pre>\b(?:del|de|al|para\s+el|el|este|esta)\s+)?"
I = re.IGNORECASE


def number(text: str) -> float:
    text = text.lower()
    return NUM_WORDS[text] if text in NUM_WORDS else float(text)


def unit_seconds(unit: str) -> int:
    unit = unit.lower().replace("í", "i")
    for key, seconds in UNIT_SECONDS.items():
        if unit.startswith(key):
            return seconds
    raise ValueError(unit)


def weekday_index(word: str) -> int:
    word = word.lower()
    if word not in WEEKDAYS:  # plurales: sabados, domingos
        word = word.rstrip("s")
    return WEEKDAYS[word]


def blank(text: str, span: Span) -> str:
    """Tapa un tramo con espacios (conserva las posiciones del resto)."""
    return text[: span[0]] + " " * (span[1] - span[0]) + text[span[1] :]


# ----------------------------- fechas -----------------------------


@dataclass(frozen=True)
class DateHit:
    day: date
    span: Span
    prefix: str  # "del"/"de" = fecha actual de un evento; "al"/"para el" = fecha nueva


def _prefix(match: re.Match) -> str:
    return " ".join((match.group("pre") or "").lower().split())


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _next_weekday(today: date, target: int, allow_today: bool) -> date:
    delta = (target - today.weekday()) % 7
    if delta == 0 and not allow_today:
        delta = 7
    return today + timedelta(days=delta)


DATE_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("after_tomorrow", re.compile(PREFIX + r"\bpasado\s+ma[ñn]ana\b", I)),
    # "mañana" como dia, no "a la mañana" ni "de la mañana".
    ("tomorrow", re.compile(PREFIX + r"(?<!la\s)(?<!esta\s)\bma[ñn]ana\b", I)),
    ("today", re.compile(PREFIX + r"\bhoy\b", I)),
    (
        "day_month",
        re.compile(
            PREFIX + rf"\b(?:d[ií]a\s+)?(\d{{1,2}})\s+de\s+({MONTH_RE})(?:\s+del?\s+(\d{{4}}))?\b", I
        ),
    ),
    ("slash", re.compile(PREFIX + r"\b(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\b", I)),
    (
        "weekday",
        re.compile(
            PREFIX + rf"\b(?P<next>pr[oó]ximo\s+)?(?P<wd>{WD})\b(?P<after>\s+(?:que\s+viene|pr[oó]ximo))?",
            I,
        ),
    ),
    (
        "day_only",
        re.compile(
            r"(?P<pre>\b(?:del|al|para\s+el|el)\s+)(?:d[ií]a\s+)?(\d{1,2})\b"
            r"(?!\s*(?:[:.,]\d|hs\b|h\b|horas?\b|de\s+la\b|min|d[ií]as?\b|semanas?\b|a[ñn]os?\b"
            rf"|de\s+(?:{MONTH_RE})\b))",
            I,
        ),
    ),
]


def find_date(text: str, today: date) -> DateHit | None:
    """Primera fecha que aparece en el texto (por posicion)."""
    best: DateHit | None = None
    for kind, pattern in DATE_PATTERNS:
        for match in pattern.finditer(text):
            day = _resolve_date(kind, match, today)
            if day is None:
                continue
            hit = DateHit(day=day, span=match.span(), prefix=_prefix(match))
            if best is None or hit.span[0] < best.span[0]:
                best = hit
            break
    return best


def _resolve_date(kind: str, match: re.Match, today: date) -> date | None:
    if kind == "after_tomorrow":
        return today + timedelta(days=2)
    if kind == "tomorrow":
        return today + timedelta(days=1)
    if kind == "today":
        return today
    if kind == "weekday":
        target = weekday_index(match.group("wd"))
        return _next_weekday(today, target, allow_today=_prefix(match) in ("este", "esta"))
    if kind == "day_month":
        day, month, year = int(match[2]), MONTHS[match[3].lower()], match[4]
    elif kind == "slash":
        day, month, year = int(match[2]), int(match[3]), match[4]
    else:  # day_only: "el 25" -> este mes, o el que viene si ya paso
        day = int(match[2])
        candidate = _safe_date(today.year, today.month, day)
        if candidate is not None and candidate >= today:
            return candidate
        year, month = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
        return _safe_date(year, month, day)
    if year:
        return _safe_date(int(year), month, day)
    candidate = _safe_date(today.year, month, day)
    if candidate is not None and candidate < today:  # sin año y ya paso: el año que viene
        candidate = _safe_date(today.year + 1, month, day)
    return candidate


def find_dates(text: str, today: date, limit: int = 2) -> tuple[list[DateHit], str]:
    """Hasta `limit` fechas. Devuelve tambien el texto con esas fechas tapadas."""
    hits: list[DateHit] = []
    for _ in range(limit):
        hit = find_date(text, today)
        if hit is None:
            break
        hits.append(hit)
        text = blank(text, hit.span)
    return hits, text


# ----------------------------- horas -----------------------------


@dataclass(frozen=True)
class TimeHit:
    at: time | None
    span: Span
    # Hora 1-6 sin "de la mañana/tarde": puede ser AM o PM. Hay que preguntar.
    ambiguous_hour: int | None = None
    minute: int = 0


# "pm", "p.m.", "p m" (y am). Solo si no sigue otra letra: "amasar" no es "am".
AMPM = r"(?:\s*(?P<ampm>[ap])\.?\s?m(?![^\W\d_])\.?)?"
TIME_PATTERNS = [
    re.compile(
        r"\b(?:a\s+las?|para\s+las?|tipo|las)\s+(?P<h>\d{1,2})(?:[:.](?P<m>\d{2}))?"
        r"(?:\s+(?:y\s+(?P<plus>media|cuarto|[0-5]?\d)|menos\s+(?P<less>cuarto|[0-5]?\d))"
        r"(?!\s*(?:min|hora|hs\b|d[ií]a|semana)))?"
        r"(?:\s*(?:hs?\b\.?|horas\b))?"
        + AMPM
        + r"(?:\s+de\s+la\s+(?P<part>ma[ñn]ana|tarde|noche|madrugada))?",
        I,
    ),
    re.compile(
        r"\b(?P<h>\d{1,2})[:.](?P<m>\d{2})(?:\s*hs?\b\.?)?"
        + AMPM
        + r"(?:\s+de\s+la\s+(?P<part>ma[ñn]ana|tarde|noche|madrugada))?",
        I,
    ),
    re.compile(r"\b(?P<h>\d{1,2})\s*hs\b\.?", I),
    # "11pm", "11 p.m." sin "a las"
    re.compile(r"\b(?P<h>\d{1,2})" + AMPM.replace(")?", ")", 1), I),
]
NOON = re.compile(r"\b(?:al\s+|a\s+)?mediod[ií]a\b", I)
ALL_DAY = re.compile(r"\b(?:todo\s+el\s+d[ií]a|d[ií]a\s+completo)\b", I)


def find_time(text: str) -> TimeHit | None:
    noon = NOON.search(text)
    if noon:
        return TimeHit(at=time(12, 0), span=noon.span())
    for pattern in TIME_PATTERNS:
        for match in pattern.finditer(text):
            groups = match.groupdict()
            hour, minute = int(groups["h"]), int(groups.get("m") or 0)
            extra = {"media": 30, "cuarto": 15}
            if groups.get("plus"):
                minute = extra.get(groups["plus"].lower()) or int(groups["plus"])
            elif groups.get("less"):  # "9 menos cuarto" = 8:45
                back = extra.get(groups["less"].lower()) or int(groups["less"])
                if not 0 < back < 60:
                    continue
                hour, minute = (hour - 1) % 24, 60 - back
            part = (groups.get("part") or "").lower().replace("ñ", "n")
            if hour > 23 or minute > 59:
                continue
            ampm = (groups.get("ampm") or "").lower()
            if ampm:  # "11 pm" = 23, "12 am" = 0, "12 pm" = 12. No es ambigua.
                if hour == 0:
                    continue
                if hour <= 12:  # "15 pm" ya viene en 24 h: se deja como esta
                    hour = hour % 12 + (12 if ampm == "p" else 0)
                return TimeHit(at=time(hour, minute), span=match.span())
            if part in ("tarde", "noche"):
                if hour == 12 and part == "noche":
                    hour = 0
                elif hour < 12:
                    hour += 12
            elif not part and 1 <= hour <= 6 and not groups["h"].startswith("0"):
                return TimeHit(at=None, span=match.span(), ambiguous_hour=hour, minute=minute)
            return TimeHit(at=time(hour, minute), span=match.span())
    return None


# ----------------------------- relativas -----------------------------


@dataclass(frozen=True)
class RelativeHit:
    span: Span
    moment: datetime | None = None  # "en 30 minutos", "dentro de dos horas"
    day: date | None = None  # "en 3 dias", "dentro de una semana"


RELATIVE = re.compile(rf"\b(?:dentro\s+de|en)\s+({NUM})\s+({UNIT})\b", I)
HALF_HOUR = re.compile(r"\b(?:dentro\s+de|en)\s+media\s+hora\b", I)


def find_relative(text: str, now: datetime) -> RelativeHit | None:
    match = HALF_HOUR.search(text)
    if match:
        return RelativeHit(span=match.span(), moment=_round(now + timedelta(minutes=30)))
    match = RELATIVE.search(text)
    if not match:
        return None
    seconds = number(match[1]) * unit_seconds(match[2])
    if seconds < 86400:
        return RelativeHit(span=match.span(), moment=_round(now + timedelta(seconds=seconds)))
    return RelativeHit(span=match.span(), day=(now + timedelta(seconds=seconds)).date())


def _round(moment: datetime) -> datetime:
    return moment.replace(second=0, microsecond=0)


# ----------------------------- recurrencias -----------------------------


@dataclass(frozen=True)
class RecurrenceHit:
    rrule: str
    label: str
    span: Span
    kind: str  # daily | weekly | monthly_nth | monthly_day | yearly
    weekdays: tuple[int, ...] = field(default=())
    nth: int = 0
    monthday: int = 0


RE_MONTHLY_NTH = re.compile(
    rf"\b(?:cada|el|todos\s+los)\s+(primer|primero|segundo|tercer|tercero|cuarto|[uú]ltimo)\s+"
    rf"({WD})\s+(?:de\s+cada\s+mes|del\s+mes)\b",
    I,
)
RE_MONTHLY_DAY = re.compile(
    r"\b(?:el\s+)?(?:d[ií]a\s+)?(\d{1,2})\s+de\s+cada\s+mes\b"
    r"|\b(?:todos\s+los\s+meses|cada\s+mes)\s+el\s+(?:d[ií]a\s+)?(\d{1,2})\b",
    I,
)
RE_DAILY = re.compile(r"\b(?:todos\s+los\s+d[ií]as|cada\s+d[ií]a|diariamente|a\s+diario)\b", I)
RE_WEEKLY = re.compile(
    rf"\b(?:todos\s+los|cada|los)\s+((?:{WD})(?:(?:\s*,\s*|\s+y\s+|\s+e\s+)(?:los\s+)?(?:{WD}))*)\b", I
)
RE_YEARLY = re.compile(r"\b(?:todos\s+los\s+a[ñn]os|cada\s+a[ñn]o|anualmente)\b", I)
ORD_LABEL = {1: "primer", 2: "segundo", 3: "tercer", 4: "cuarto", -1: "último"}


def find_recurrence(text: str) -> RecurrenceHit | None:
    match = RE_MONTHLY_NTH.search(text)
    if match:
        nth = ORDINALS[match[1].lower()]
        wd = weekday_index(match[2])
        return RecurrenceHit(
            rrule=f"RRULE:FREQ=MONTHLY;BYDAY={nth}{WD_CODES[wd]}",
            label=f"el {ORD_LABEL[nth]} {WD_SINGULAR[wd]} de cada mes",
            span=match.span(),
            kind="monthly_nth",
            weekdays=(wd,),
            nth=nth,
        )
    match = RE_MONTHLY_DAY.search(text)
    if match:
        monthday = int(match[1] or match[2])
        if 1 <= monthday <= 31:
            return RecurrenceHit(
                rrule=f"RRULE:FREQ=MONTHLY;BYMONTHDAY={monthday}",
                label=f"el {monthday} de cada mes",
                span=match.span(),
                kind="monthly_day",
                monthday=monthday,
            )
    match = RE_DAILY.search(text)
    if match:
        return RecurrenceHit("RRULE:FREQ=DAILY", "todos los días", match.span(), "daily")
    match = RE_WEEKLY.search(text)
    if match:
        days = tuple(sorted({weekday_index(w) for w in re.findall(WD, match[1], I)}))
        names = [WD_NAMES[d] for d in days]
        listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " y " + names[-1]
        return RecurrenceHit(
            rrule="RRULE:FREQ=WEEKLY;BYDAY=" + ",".join(WD_CODES[d] for d in days),
            label=f"todos los {listed}",
            span=match.span(),
            kind="weekly",
            weekdays=days,
        )
    match = RE_YEARLY.search(text)
    if match:
        return RecurrenceHit("RRULE:FREQ=YEARLY", "todos los años", match.span(), "yearly")
    return None


def _nth_weekday(year: int, month: int, weekday: int, nth: int) -> date | None:
    days = [
        d for d in calendar.Calendar().itermonthdates(year, month)
        if d.month == month and d.weekday() == weekday
    ]  # fmt: skip
    try:
        return days[nth - 1] if nth > 0 else days[nth]
    except IndexError:
        return None


def first_occurrence(hit: RecurrenceHit, now: datetime, at: time | None) -> date:
    """Primera fecha de la serie. Hoy cuenta solo si la hora todavia no paso."""
    today = now.date()
    today_ok = at is None or at > now.time()

    def usable(day: date) -> bool:
        return day > today or (day == today and today_ok)

    if hit.kind == "daily":
        return today if today_ok else today + timedelta(days=1)
    if hit.kind == "weekly":
        for offset in range(8):
            day = today + timedelta(days=offset)
            if day.weekday() in hit.weekdays and usable(day):
                return day
    year, month = today.year, today.month
    for _ in range(14):
        if hit.kind == "monthly_nth":
            day = _nth_weekday(year, month, hit.weekdays[0], hit.nth)
        else:
            day = _safe_date(year, month, hit.monthday)
        if day is not None and usable(day):
            return day
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return today


# ----------------------------- anticipaciones -----------------------------

OFFSET_ITEM = re.compile(
    rf"\b(?P<n>{NUM})\s+(?P<u>{UNIT})\s+antes\b"
    r"|\bmedia\s+hora\s+antes\b"
    r"|\b(?P<zero>el\s+mismo\s+d[ií]a|en\s+el\s+momento|a\s+la\s+hora(?:\s+del\s+evento)?)\b",
    I,
)


def find_offsets(text: str) -> tuple[list[int], list[Span]]:
    """'7 días antes, 1 día antes y el mismo día' -> [604800, 86400, 0]."""
    offsets: list[int] = []
    spans: list[Span] = []
    for match in OFFSET_ITEM.finditer(text):
        if match.group("zero"):
            seconds = 0
        elif match.group("n"):
            seconds = int(number(match.group("n")) * unit_seconds(match.group("u")))
        else:
            seconds = 1800
        if seconds not in offsets:
            offsets.append(seconds)
        spans.append(match.span())
    return offsets, spans
