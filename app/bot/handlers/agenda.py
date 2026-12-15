"""Consultas de agenda (solo lectura): /hoy, /manana, /semana."""

from datetime import datetime, time, timedelta

import structlog
from telegram import Update
from telegram.ext import ContextTypes

from app.bot.deps import get_deps
from app.bot.formatting import format_agenda
from app.bot.permissions import EVENT_ROLES, restricted
from app.database.models import Role
from app.gcal.errors import CalendarError

log = structlog.get_logger(__name__)

TELEGRAM_LIMIT = 4000


async def _send_agenda(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    title: str,
    first_day_offset: int,
    days: int,
) -> None:
    deps = get_deps(context)
    tz = deps.settings.tz
    today = datetime.now(tz).date()
    start = datetime.combine(today + timedelta(days=first_day_offset), time.min, tzinfo=tz)
    end = start + timedelta(days=days)
    try:
        events = await deps.calendar.run(lambda gw: gw.list_events(start, end))
    except CalendarError as exc:
        log.warning("agenda_failed", error=type(exc).__name__)
        await update.effective_message.reply_text(f"No pude consultar el calendario.\n{exc}")
        return
    text = format_agenda(title, events, tz)
    if len(text) > TELEGRAM_LIMIT:
        text = text[:TELEGRAM_LIMIT] + "\n… (hay más eventos)"
    await update.effective_message.reply_text(text)


@restricted(*EVENT_ROLES)
async def today(update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role) -> None:
    await _send_agenda(update, context, "Hoy", 0, 1)


@restricted(*EVENT_ROLES)
async def tomorrow(update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role) -> None:
    await _send_agenda(update, context, "Mañana", 1, 1)


@restricted(*EVENT_ROLES)
async def week(update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role) -> None:
    await _send_agenda(update, context, "Próximos 7 días", 0, 7)
