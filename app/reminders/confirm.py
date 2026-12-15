"""Avisos que piden confirmacion (destinatarios, como mama).

Para un destinatario, el aviso "en el momento" pide tocar Listo:
- Si no lo toca, se le repite cada 5 minutos, hasta 5 veces.
- Si igual no confirma, se le avisa al administrador.
- Cuando confirma, se le avisa al administrador y se cancela lo pendiente.

Todos los avisos de una misma vuelta (el original, las insistencias, los
pospuestos y la alerta) cuelgan del aviso original (parent_id = raiz).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.config import Settings
from app.database.models import (
    CalendarEvent,
    NotificationStatus as St,
    ReminderRule,
    Role,
    ScheduledNotification,
    User,
)

NAG_EVERY = timedelta(minutes=5)
NAG_MAX = 5
CONFIRM_KINDS = ("notice", "nag", "snooze")
FOLLOW_UP_KINDS = ("nag", "missed", "snooze")
# Telegram deja que el bot borre sus mensajes solo durante 48 h.
DELETE_WINDOW = timedelta(hours=47)


def root_id(notif: ScheduledNotification) -> int:
    return notif.parent_id or notif.id


def needs_confirmation(session: Session, notif: ScheduledNotification) -> bool:
    """Aviso 'en el momento' para un destinatario (no admin ni editor)."""
    if notif.kind not in CONFIRM_KINDS or notif.rule_id is None:
        return False
    user = session.get(User, notif.user_id)
    if user is None or user.role != Role.RECIPIENT.value:
        return False
    offset = session.scalar(
        select(ReminderRule.offset_seconds).where(ReminderRule.id == notif.rule_id)
    )
    return offset == 0


def cancel_follow_ups(session: Session, root: int) -> None:
    """Cancela insistencias, pospuestos y la alerta pendientes de una vuelta."""
    session.execute(
        update(ScheduledNotification)
        .where(
            ScheduledNotification.parent_id == root,
            ScheduledNotification.kind.in_(FOLLOW_UP_KINDS),
            ScheduledNotification.status == St.PENDING,
        )
        .values(status=St.CANCELLED)
    )


def _schedule(
    session: Session, key: str, root: ScheduledNotification, user_id: int, kind: str, when: datetime
) -> None:
    existing = session.scalar(select(ScheduledNotification).where(ScheduledNotification.idem_key == key))
    if existing is not None:
        if existing.status == St.CANCELLED:  # se habia cancelado por un pospuesto: se rearma
            existing.status = St.PENDING
            existing.scheduled_utc = existing.due_utc = when
            existing.attempts = 0
        return
    session.add(
        ScheduledNotification(
            event_id=root.event_id,
            user_id=user_id,
            rule_id=root.rule_id,
            parent_id=root.id,
            scheduled_utc=when,
            due_utc=when,
            status=St.PENDING,
            attempts=0,
            late=False,
            kind=kind,
            idem_key=key,
        )
    )


def after_sent(session: Session, notif_id: int, settings: Settings, now: datetime) -> None:
    """Despues de mandar un aviso que pide confirmacion: programa la proxima
    insistencia o, si ya se insistio NAG_MAX veces, la alerta al administrador."""
    notif = session.get(ScheduledNotification, notif_id)
    if notif is None or not needs_confirmation(session, notif):
        return
    root = session.get(ScheduledNotification, root_id(notif))
    if root.acked_utc is not None:
        return
    cancel_follow_ups(session, root.id)
    nags_sent = session.scalar(
        select(func.count())
        .select_from(ScheduledNotification)
        .where(
            ScheduledNotification.parent_id == root.id,
            ScheduledNotification.kind == "nag",
            ScheduledNotification.status.in_((St.SENT, St.SNOOZED)),
        )
    )
    when = now + NAG_EVERY
    if nags_sent < NAG_MAX:
        _schedule(session, f"n:{root.id}:{nags_sent + 1}", root, root.user_id, "nag", when)
        return
    admin = session.scalar(select(User).where(User.tg_user_id == settings.admin_telegram_id))
    if admin is not None:
        _schedule(session, f"m:{root.id}", root, admin.id, "missed", when)


@dataclass(frozen=True)
class Confirmation:
    """Datos para avisarle al administrador que alguien confirmo."""

    alias: str
    title: str
    start_utc: datetime
    all_day: bool


def acknowledge(
    session: Session, notif: ScheduledNotification, now: datetime, admin_tg_id: int
) -> Confirmation | None:
    """Marca recibido y cancela insistencias pendientes. Si quien confirma no
    es el administrador y es la primera vez que se confirma esa vuelta,
    devuelve los datos para avisarle al administrador (sea cual sea el aviso:
    en el momento o con anticipacion)."""
    root = session.get(ScheduledNotification, root_id(notif))
    first_time = root.acked_utc is None
    notif.acked_utc = notif.acked_utc or now
    root.acked_utc = root.acked_utc or now
    if not first_time:
        return None
    cancel_follow_ups(session, root.id)
    user = session.get(User, notif.user_id)
    if user is None or user.tg_user_id == admin_tg_id:
        return None
    event = session.get(CalendarEvent, notif.event_id)
    return Confirmation(user.alias, event.title, event.start_utc, event.all_day)


def confirmation_text(confirmation: Confirmation, now: datetime, tz) -> str:
    start = confirmation.start_utc.astimezone(tz)
    when = f"{start:%d/%m}" if confirmation.all_day else f"{start:%d/%m %H:%M}"
    return (
        f"✅ {confirmation.alias} confirmó: {confirmation.title} ({when}).\n"
        f"Tocó Confirmar a las {now.astimezone(tz):%H:%M}."
    )


def confirmed_text(title: str, start_utc: datetime, all_day: bool, now: datetime, tz) -> str:
    """Lo que queda en el chat del destinatario en lugar del aviso confirmado."""
    start = start_utc.astimezone(tz)
    when = f"{start:%d/%m}" if all_day else f"{start:%d/%m} a las {start:%H:%M}"
    return (
        f"✅ CONFIRMADO\n"
        f"{title} ({when})\n"
        f"Lo confirmaste a las {now.astimezone(tz):%H:%M}. ¡Gracias!"
    )


def take_old_messages(
    session: Session, user_id: int, keep_id: int, now: datetime, root: int | None = None
) -> list[int]:
    """Mensajes de aviso viejos de un usuario para borrar del chat (todos, o
    solo los de una vuelta si se da root). Se olvida su id para no intentar
    borrarlos dos veces."""
    query = select(ScheduledNotification).where(
        ScheduledNotification.user_id == user_id,
        ScheduledNotification.tg_message_id.is_not(None),
        ScheduledNotification.id != keep_id,
        ScheduledNotification.sent_utc >= now - DELETE_WINDOW,
    )
    if root is not None:
        query = query.where(
            or_(ScheduledNotification.id == root, ScheduledNotification.parent_id == root)
        )
    rows = session.scalars(query).all()
    if root is None:
        # No se borra un aviso que todavia espera confirmacion (otro evento
        # que llego al mismo tiempo): solo los confirmados o ya terminados.
        rows = [row for row in rows if not _waiting(session, root_id(row))]
    ids = [row.tg_message_id for row in rows]
    for row in rows:
        row.tg_message_id = None
    return ids


def _waiting(session: Session, root: int) -> bool:
    """La vuelta sigue abierta: sin confirmar y con insistencias pendientes."""
    original = session.get(ScheduledNotification, root)
    if original is None or original.acked_utc is not None:
        return False
    pending = session.scalar(
        select(func.count())
        .select_from(ScheduledNotification)
        .where(
            ScheduledNotification.parent_id == root,
            ScheduledNotification.kind.in_(("nag", "snooze")),
            ScheduledNotification.status.in_((St.PENDING, St.PROCESSING)),
        )
    )
    return bool(pending)
