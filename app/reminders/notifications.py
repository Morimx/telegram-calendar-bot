"""Texto y botones de un aviso."""

from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from app.reminders.rules import humanize

SNOOZE_OPTIONS = [(10, "10 min"), (30, "30 min"), (60, "1 hora")]
CONFIRM_LABEL = "👉 Confirmar"
MAX_DESCRIPTION = 500


@dataclass(frozen=True)
class Job:
    """Foto de un aviso lista para enviar (sin sesion de base abierta)."""

    notification_id: int
    event_id: int
    user_id: int
    chat_id: int
    can_edit: bool  # administrador o editor
    user_active: bool
    show_description: bool
    title: str
    description: str | None
    start_utc: datetime
    end_utc: datetime
    all_day: bool
    event_cancelled: bool
    html_link: str | None
    scheduled_utc: datetime
    attempts: int
    is_snooze: bool
    kind: str = "notice"  # notice | snooze | nag | missed
    # Destinatario (no admin ni editor): botones simples, sin "desactivar".
    simple: bool = False
    # En una alerta "missed": quien no confirmo.
    about_alias: str | None = None


def remaining_text(job: Job, now: datetime, tz: ZoneInfo) -> str:
    if job.all_day:
        days = (job.start_utc.astimezone(tz).date() - now.astimezone(tz).date()).days
        if days == 0:
            return "Es hoy"
        if days > 0:
            return f"Faltan: {humanize(days * 86400)}"
        return f"Fue hace {humanize(-days * 86400)}"
    seconds = (job.start_utc - now).total_seconds()
    if abs(seconds) < 60:
        return "Es ahora"
    if seconds > 0:
        return f"Faltan: {humanize(int(seconds) + 30)}"  # redondeo al minuto
    return f"Empezó hace {humanize(int(-seconds))}"


def build_text(job: Job, now: datetime, tz: ZoneInfo, late: bool) -> str:
    local = job.start_utc.astimezone(tz)
    if job.kind == "missed":
        when = f"{local:%d/%m}" if job.all_day else f"{local:%d/%m %H:%M}"
        return (
            f"⚠️ {job.about_alias} no confirmó: {job.title} ({when}).\n"
            "Se lo recordé varias veces y no tocó Confirmar."
        )
    lines = ["🔔 RECORDATORIO"]
    if job.kind == "nag":
        lines.append("🔁 Todavía no lo confirmaste.")
    if late:
        due = job.scheduled_utc.astimezone(tz)
        lines.append(f"⏰ Aviso atrasado: debía salir el {due:%d/%m} a las {due:%H:%M}.")
    lines += [
        f"Evento: {job.title}",
        f"Fecha: {local:%d/%m/%Y}",
        "Hora: todo el día" if job.all_day else f"Hora: {local:%H:%M}",
        remaining_text(job, now, tz),
    ]
    # Los destinatarios ven la descripcion solo si el administrador lo autorizo
    # para ese evento.
    if job.show_description and job.description:
        lines.append(f"Descripción: {job.description[:MAX_DESCRIPTION]}")
    return "\n".join(lines)


def build_keyboard(job: Job) -> InlineKeyboardMarkup | None:
    nid = job.notification_id
    if job.kind == "missed":
        return None
    if job.simple:
        # Para alguien que solo lee el aviso: un unico boton, sin tilde (el
        # tilde aparece recien al confirmar). Si no lo toca, el bot insiste
        # solo (ver app/reminders/confirm.py).
        return InlineKeyboardMarkup([[InlineKeyboardButton(CONFIRM_LABEL, callback_data=f"ack:{nid}")]])
    rows = [
        [InlineKeyboardButton("Confirmar recepción", callback_data=f"ack:{nid}")],
        [
            InlineKeyboardButton(f"Posponer {label}", callback_data=f"sz:{nid}:{minutes}")
            for minutes, label in SNOOZE_OPTIONS
        ],
        [InlineKeyboardButton("Desactivar mis avisos", callback_data=f"off:{nid}")],
    ]
    if job.can_edit:
        admin_row = [
            InlineKeyboardButton("Modificar evento", callback_data=f"ev:{job.event_id}"),
            InlineKeyboardButton("Cancelar evento", callback_data=f"del:{job.event_id}"),
        ]
        rows.append(admin_row)
        if job.html_link:
            rows.append([InlineKeyboardButton("Ver en Google Calendar", url=job.html_link)])
    return InlineKeyboardMarkup(rows)
