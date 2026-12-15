"""Reglas de aviso y calculo de los avisos programados.

Una regla dice "avisar N antes". De cada regla sale un aviso (fila en
scheduled_notifications) con clave de idempotencia fija: si el evento se
mueve, el mismo aviso cambia de hora; nunca se crea otro.
"""

import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import Settings
from app.database.models import (
    CalendarEvent,
    EventRecipient,
    NotificationStatus as St,
    ReminderRule,
    ScheduledNotification,
)

MAX_OFFSET = 366 * 24 * 3600
UNITS = {
    "m": 60, "min": 60, "mins": 60, "minuto": 60, "minutos": 60,
    "h": 3600, "hs": 3600, "hora": 3600, "horas": 3600,
    "d": 86400, "dia": 86400, "dias": 86400, "día": 86400, "días": 86400,
    "sem": 604800, "semana": 604800, "semanas": 604800,
}  # fmt: skip
WORDS = {"un": 1, "una": 1, "dos": 2, "tres": 3, "media": 0.5}
OFFSET_RE = re.compile(r"^(\d{1,4}|un|una|dos|tres|media)\s*([a-záéíóú]+)(?:\s+antes)?$")
NOW_WORDS = {"0", "ahora", "en el momento", "el mismo dia", "el mismo día", "a la hora"}

OFFSET_HELP = "Ejemplos: 10 min, 2 horas, 1 día, 1 semana."


class OffsetParseError(ValueError):
    """El mensaje se le muestra al usuario."""


def parse_offset(text: str) -> int:
    """'30 min' -> 1800, '1 día' -> 86400, 'en el momento' -> 0."""
    text = " ".join(text.lower().split())
    if text in NOW_WORDS:
        return 0
    match = OFFSET_RE.match(text)
    if not match or match[2] not in UNITS:
        raise OffsetParseError(f"No entendí la anticipación «{text}». {OFFSET_HELP}")
    amount = WORDS.get(match[1]) or float(match[1])
    seconds = int(amount * UNITS[match[2]])
    if seconds > MAX_OFFSET:
        raise OffsetParseError("La anticipación máxima es de un año.")
    return seconds


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def humanize(seconds: int) -> str:
    """Duracion legible con hasta dos unidades: '1 hora 30 minutos'."""
    seconds = max(0, int(seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    parts = []
    if days:
        parts.append(_plural(days, "día", "días"))
    if hours:
        parts.append(_plural(hours, "hora", "horas"))
    if minutes and not days:
        parts.append(_plural(minutes, "minuto", "minutos"))
    return " ".join(parts[:2]) or "menos de un minuto"


def format_offset(seconds: int) -> str:
    return "en el momento del evento" if seconds == 0 else f"{humanize(seconds)} antes"


def reminder_base(event: CalendarEvent, settings: Settings) -> datetime:
    """Instante que cuenta como 'momento del evento'. En los de dia completo
    es la hora configurada de ese dia (por defecto 09:00)."""
    if not event.all_day:
        return event.start_utc
    day = event.start_utc.astimezone(settings.tz).date()
    local = datetime.combine(day, settings.all_day_reminder_time, tzinfo=settings.tz)
    return local.astimezone(timezone.utc)


def fire_time(event: CalendarEvent, offset_seconds: int, settings: Settings) -> datetime:
    return reminder_base(event, settings) - timedelta(seconds=offset_seconds)


def _rule_key(rule: ReminderRule, event: CalendarEvent) -> str:
    """Una regla propia del evento tiene un solo aviso. Una regla de la serie
    tiene un aviso por cada fecha."""
    if rule.event_id == event.id:
        return f"r:{rule.id}"
    return f"r:{rule.id}:{event.id}"


def owner_id(event: CalendarEvent) -> int:
    """Evento donde viven las reglas: la serie, si el evento es una de sus fechas."""
    return event.series_id or event.id


def _instances(session: Session, series_id: int) -> list[CalendarEvent]:
    return list(
        session.scalars(select(CalendarEvent).where(CalendarEvent.series_id == series_id))
    )


def cancel_event_notifications(session: Session, event_id: int, user_id: int | None = None) -> int:
    """Cancela los avisos pendientes de un evento (de un usuario o de todos)."""
    stmt = (
        update(ScheduledNotification)
        .where(
            ScheduledNotification.event_id == event_id,
            ScheduledNotification.status == St.PENDING,
        )
        .values(status=St.CANCELLED)
    )
    if user_id is not None:
        stmt = stmt.where(ScheduledNotification.user_id == user_id)
    return session.execute(stmt).rowcount


def sync_event_notifications(
    session: Session, event: CalendarEvent, settings: Settings, now: datetime
) -> None:
    """Deja los avisos del evento de acuerdo con sus reglas y su fecha actual.
    Se llama al crear o quitar una regla y cada vez que el evento cambia.

    Serie (evento que se repite): no tiene avisos propios; se recalculan los
    de cada una de sus fechas."""
    if event.kind == "series":
        cancel_event_notifications(session, event.id)
        for instance in _instances(session, event.id):
            if event.status == "cancelled":
                cancel_event_notifications(session, instance.id)
            else:
                _sync_one(session, instance, settings, now)
        session.flush()
        return
    _sync_one(session, event, settings, now)
    session.flush()


def _sync_one(session: Session, event: CalendarEvent, settings: Settings, now: datetime) -> None:
    if event.status == "cancelled":
        cancel_event_notifications(session, event.id)
        return

    rules = session.scalars(
        select(ReminderRule).where(
            ReminderRule.event_id.in_({event.id, owner_id(event)}),
            ReminderRule.status == "active",
        )
    ).all()
    for rule in rules:
        when = fire_time(event, rule.offset_seconds, settings)
        key = _rule_key(rule, event)
        notif = session.scalar(
            select(ScheduledNotification).where(ScheduledNotification.idem_key == key)
        )
        if notif is None:
            if when > now:  # un aviso que ya quedo en el pasado no se crea
                session.add(
                    ScheduledNotification(
                        event_id=event.id,
                        user_id=rule.user_id,
                        rule_id=rule.id,
                        scheduled_utc=when,
                        due_utc=when,
                        status=St.PENDING,
                        attempts=0,
                        late=False,
                        idem_key=key,
                    )
                )
            continue
        if notif.status == St.PROCESSING:
            continue
        if notif.scheduled_utc == when and notif.status != St.CANCELLED:
            continue  # nada cambio (una regla reactivada si se rearma)
        if when > now:
            # El evento se movio: el mismo aviso se reprograma (y se rearma
            # si ya habia salido para la fecha vieja).
            notif.scheduled_utc = when
            notif.due_utc = when
            notif.status = St.PENDING
            notif.attempts = 0
            notif.late = False
            notif.sent_utc = None
            notif.acked_utc = None
            notif.last_error = None
        elif notif.status == St.PENDING:
            notif.status = St.CANCELLED


def list_rules(session: Session, event_id: int, user_id: int) -> list[ReminderRule]:
    """Reglas vigentes. Para una fecha de una serie, son las de la serie."""
    event = session.get(CalendarEvent, event_id)
    owner = owner_id(event) if event is not None else event_id
    return list(
        session.scalars(
            select(ReminderRule)
            .where(
                ReminderRule.event_id.in_({event_id, owner}),
                ReminderRule.user_id == user_id,
                ReminderRule.status == "active",
            )
            .order_by(ReminderRule.offset_seconds)
        )
    )


def add_rule(
    session: Session,
    event: CalendarEvent,
    user_id: int,
    offset_seconds: int,
    settings: Settings,
    now: datetime,
) -> ReminderRule | None:
    """Agrega la regla y programa su aviso. Devuelve None si ese aviso ya
    quedaria en el pasado (no se guarda nada).

    En un evento que se repite la regla se guarda en la serie: vale para
    todas las fechas, tambien las futuras."""
    if offset_seconds < 0 or offset_seconds > MAX_OFFSET:
        raise OffsetParseError("Anticipación fuera de rango.")
    if event.series_id is not None:
        event = session.get(CalendarEvent, event.series_id)
    if event.kind != "series" and fire_time(event, offset_seconds, settings) <= now:
        return None
    rule = session.scalar(
        select(ReminderRule).where(
            ReminderRule.event_id == event.id,
            ReminderRule.user_id == user_id,
            ReminderRule.offset_seconds == offset_seconds,
        )
    )
    if rule is None:
        rule = ReminderRule(
            event_id=event.id, user_id=user_id, offset_seconds=offset_seconds, status="active"
        )
        session.add(rule)
    else:
        rule.status = "active"
    session.flush()
    sync_event_notifications(session, event, settings, now)
    return rule


def remove_rule(session: Session, rule: ReminderRule) -> None:
    """Desactiva la regla y cancela su aviso pendiente."""
    rule.status = "disabled"
    session.execute(
        update(ScheduledNotification)
        .where(
            ScheduledNotification.rule_id == rule.id,
            ScheduledNotification.status == St.PENDING,
        )
        .values(status=St.CANCELLED)
    )


def disable_user_rules(session: Session, event_id: int, user_id: int) -> None:
    """'Desactivar mis avisos' de un evento: reglas y avisos pendientes.
    En una serie apaga los avisos de todas sus fechas."""
    event = session.get(CalendarEvent, event_id)
    owners = {event_id, owner_id(event)} if event is not None else {event_id}
    rule_ids = list(
        session.scalars(
            select(ReminderRule.id).where(
                ReminderRule.event_id.in_(owners), ReminderRule.user_id == user_id
            )
        )
    )
    if rule_ids:
        session.execute(
            update(ReminderRule).where(ReminderRule.id.in_(rule_ids)).values(status="disabled")
        )
        session.execute(
            update(ScheduledNotification)
            .where(
                ScheduledNotification.rule_id.in_(rule_ids),
                ScheduledNotification.status == St.PENDING,
            )
            .values(status=St.CANCELLED)
        )
    cancel_event_notifications(session, event_id, user_id)


def disable_all_for_user(session: Session, user_id: int) -> None:
    """Usuario revocado o que se fue: sin reglas ni avisos pendientes."""
    session.execute(
        update(ReminderRule).where(ReminderRule.user_id == user_id).values(status="disabled")
    )
    session.execute(
        update(ScheduledNotification)
        .where(
            ScheduledNotification.user_id == user_id,
            ScheduledNotification.status == St.PENDING,
        )
        .values(status=St.CANCELLED)
    )


def ensure_recipient(session: Session, event_id: int, user_id: int) -> EventRecipient:
    """Registra al destinatario en el evento (en la serie, si se repite).
    Por defecto ve solo titulo y hora."""
    event = session.get(CalendarEvent, event_id)
    if event is not None:
        event_id = owner_id(event)
    link = session.scalar(
        select(EventRecipient).where(
            EventRecipient.event_id == event_id, EventRecipient.user_id == user_id
        )
    )
    if link is None:
        link = EventRecipient(
            event_id=event_id, user_id=user_id, detail_level="basic", status="active"
        )
        session.add(link)
        session.flush()
    return link


def defaults_for(session: Session, event: CalendarEvent, settings: Settings) -> list[int]:
    """Avisos por defecto para este evento. En uno que se repite todos los
    dias se saltean los de 1 dia o mas: el de "1 dia antes" de mañana sale
    junto con el de hoy y solo duplica."""
    offsets = settings.default_offsets
    master = session.get(CalendarEvent, event.series_id) if event.series_id else event
    rrule = (master.rrule if master is not None else None) or ""
    if "FREQ=DAILY" in rrule.upper():
        offsets = [o for o in offsets if o < 86400]
    return offsets


def apply_defaults(
    session: Session, event: CalendarEvent, user_id: int, settings: Settings, now: datetime
) -> list[ReminderRule]:
    """Avisos por defecto (DEFAULT_REMINDERS). Los que ya quedarian en el
    pasado se saltean: un evento para dentro de 2 horas no recibe el de 1 dia."""
    created = []
    for offset in defaults_for(session, event, settings):
        rule = add_rule(session, event, user_id, offset, settings, now)
        if rule is not None:
            created.append(rule)
    return created


def describe_offset(offset: int, all_day: bool, settings: Settings) -> str:
    """Texto para el usuario. En dia completo, 'en el momento' es una hora fija."""
    if all_day and offset == 0:
        return f"ese día a las {settings.all_day_reminder_time:%H:%M}"
    return format_offset(offset)


def describe_rules(session: Session, event: CalendarEvent, user_id: int, settings: Settings) -> str:
    """'1 día antes, en el momento del evento' o 'ninguno'."""
    offsets = sorted(
        (r.offset_seconds for r in list_rules(session, event.id, user_id)), reverse=True
    )
    return ", ".join(describe_offset(o, event.all_day, settings) for o in offsets) or "ninguno"


def participant_choices(
    session: Session, event_id: int, actor_id: int
) -> list[tuple[int, str, bool]]:
    """Otros participantes activos: (id, nombre, ya tiene avisos en este evento)."""
    from app.database.models import User, UserStatus

    users = session.scalars(
        select(User)
        .where(User.status == UserStatus.ACTIVE.value, User.id != actor_id)
        .order_by(User.alias_norm)
    )
    return [(u.id, u.alias, bool(list_rules(session, event_id, u.id))) for u in users]


def copy_notices(
    session: Session,
    event: CalendarEvent,
    target_id: int,
    actor_id: int,
    settings: Settings,
    now: datetime,
) -> list[int]:
    """Le da a otro usuario las mismas anticipaciones que tiene quien creo el
    evento (o las de DEFAULT_REMINDERS). Devuelve las que quedaron."""
    offsets = [r.offset_seconds for r in list_rules(session, event.id, actor_id)]
    offsets = offsets or defaults_for(session, event, settings) or [0]
    added = []
    for offset in offsets:
        if add_rule(session, event, target_id, offset, settings, now) is not None:
            added.append(offset)
    if added:
        ensure_recipient(session, event.id, target_id)
    return added
