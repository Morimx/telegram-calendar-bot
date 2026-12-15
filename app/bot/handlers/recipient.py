"""Comandos de los destinatarios. Cada uno ve y toca solo lo suyo."""

from datetime import datetime, time, timedelta

import structlog
from sqlalchemy import select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest, TelegramError
from telegram.ext import ContextTypes

from app.bot.callbacks import parse_callback
from app.bot.deps import get_deps
from app.bot.formatting import WEEKDAYS
from app.bot.permissions import restricted
from app.database.models import (
    CalendarEvent,
    NotificationStatus,
    ReminderRule,
    Role,
    ScheduledNotification,
    UserStatus,
)
from app.database.session import session_scope
from app.reminders.rules import format_offset
from app.services.audit import audit
from app.users.service import get_by_tg_id, set_status

log = structlog.get_logger(__name__)

def today_text(deps, tg_user_id: int) -> str:
    """Lo que esta persona tiene hoy. Es lo que contesta el bot si un
    destinatario le escribe cualquier cosa."""
    tz = deps.settings.tz
    start = datetime.combine(datetime.now(tz).date(), time.min, tzinfo=tz)
    end = start + timedelta(days=1)
    lines: list[str] = []
    with session_scope(deps.sessions) as session:
        user = get_by_tg_id(session, tg_user_id)
        mine = select(ReminderRule.event_id).where(
            ReminderRule.user_id == (user.id if user else -1), ReminderRule.status == "active"
        )
        for event in session.scalars(
            select(CalendarEvent)
            .where(
                CalendarEvent.status != "cancelled",
                CalendarEvent.kind != "series",
                CalendarEvent.start_utc >= start,
                CalendarEvent.start_utc < end,
                (CalendarEvent.id.in_(mine)) | (CalendarEvent.series_id.in_(mine)),
            )
            .order_by(CalendarEvent.start_utc)
        ):
            local = event.start_utc.astimezone(tz)
            when = "Todo el día" if event.all_day else f"{local:%H:%M}"
            lines.append(f"• {when} — {event.title}")
    if not lines:
        return "Hoy no tenés nada agendado 😊"
    return "Hoy tenés:\n" + "\n".join(lines) + "\n\nCuando te llegue el aviso, tocá ✅ Confirmar."


RECIPIENT_PATTERN = r"^(nm|bye):"
MAX_LISTED = 20


@restricted(Role.RECIPIENT, Role.EDITOR, Role.ADMIN)
async def my_reminders(update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role) -> None:
    """Eventos futuros en los que este usuario tiene avisos. Sale del espejo
    local: los destinatarios nunca consultan el calendario."""
    deps = get_deps(context)
    tz = deps.settings.tz
    lines: list[str] = []
    with session_scope(deps.sessions) as session:
        user = get_by_tg_id(session, update.effective_user.id)
        rows = session.execute(
            select(CalendarEvent, ReminderRule.offset_seconds)
            .join(ScheduledNotification, ScheduledNotification.event_id == CalendarEvent.id)
            .join(ReminderRule, ReminderRule.id == ScheduledNotification.rule_id)
            .where(
                ScheduledNotification.user_id == (user.id if user else -1),
                ScheduledNotification.status == NotificationStatus.PENDING,
                ScheduledNotification.parent_id.is_(None),
                CalendarEvent.status != "cancelled",
            )
            .order_by(CalendarEvent.start_utc, ReminderRule.offset_seconds.desc())
        ).all()
        grouped: dict[int, tuple[CalendarEvent, list[int]]] = {}
        for event, offset in rows:
            grouped.setdefault(event.id, (event, []))[1].append(offset)
        for event, offsets in list(grouped.values())[:MAX_LISTED]:
            local: datetime = event.start_utc.astimezone(tz)
            when = f"{WEEKDAYS[local.weekday()]} {local:%d/%m}"
            when += " (todo el día)" if event.all_day else f" {local:%H:%M}"
            notices = ", ".join(format_offset(o) for o in offsets)
            lines.append(f"• {when} — {event.title}\n   Avisos: {notices}")
    if not lines:
        await update.effective_message.reply_text("No tenés recordatorios asignados.")
        return
    await update.effective_message.reply_text("Tus recordatorios\n\n" + "\n".join(lines))


def _mute_view(muted: bool) -> tuple[str, InlineKeyboardMarkup]:
    if muted:
        return (
            "Tus avisos están PAUSADOS. No vas a recibir nada hasta que los reanudes.",
            InlineKeyboardMarkup([[InlineKeyboardButton("Reanudar mis avisos", callback_data="nm:0")]]),
        )
    return (
        "Tus avisos están ACTIVOS.",
        InlineKeyboardMarkup([[InlineKeyboardButton("Pausar mis avisos", callback_data="nm:1")]]),
    )


@restricted(Role.RECIPIENT, Role.EDITOR)
async def notifications_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role
) -> None:
    deps = get_deps(context)
    with session_scope(deps.sessions) as session:
        user = get_by_tg_id(session, update.effective_user.id)
        muted = bool((user.prefs or {}).get("muted"))
    text, markup = _mute_view(muted)
    await update.effective_message.reply_text(text, reply_markup=markup)


@restricted(Role.RECIPIENT, Role.EDITOR)
async def leave_command(update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role) -> None:
    await update.effective_message.reply_text(
        "¿Querés dejar de participar?\n"
        "Se borran tus avisos y no vas a recibir más mensajes. "
        "Para volver vas a necesitar una invitación nueva.",
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("Sí, salir", callback_data="bye:1"),
                    InlineKeyboardButton("No, me quedo", callback_data="bye:0"),
                ]
            ]
        ),
    )


@restricted(Role.RECIPIENT, Role.EDITOR)
async def on_recipient_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role
) -> None:
    query = update.callback_query
    parsed = parse_callback(query.data, {"nm": 1, "bye": 1})
    if parsed is None or parsed[1][0] not in (0, 1):
        await query.answer()
        return
    action, (flag,) = parsed
    deps = get_deps(context)
    tg_id = update.effective_user.id
    await query.answer()

    if action == "nm":
        with session_scope(deps.sessions) as session:
            user = get_by_tg_id(session, tg_id)
            user.prefs = {**(user.prefs or {}), "muted": bool(flag)}
            audit(
                session, action="mute_on" if flag else "mute_off", result="ok",
                tg_user_id=tg_id, user_id=user.id,
            )
        text, markup = _mute_view(bool(flag))
    elif not flag:
        text, markup = "Listo, seguís participando.", None
    else:
        with session_scope(deps.sessions) as session:
            user = get_by_tg_id(session, tg_id)
            alias = user.alias
            set_status(session, user, UserStatus.LEFT)
            audit(session, action="user_left", result="ok", tg_user_id=tg_id, user_id=user.id)
        text, markup = "Saliste del sistema. No vas a recibir más avisos.", None
        try:
            await context.bot.send_message(
                chat_id=deps.settings.admin_telegram_id, text=f"{alias} dejó de participar."
            )
        except (TelegramError, OSError):
            log.warning("admin_notice_failed")
    try:
        await query.edit_message_text(text, reply_markup=markup)
    except BadRequest:
        pass
