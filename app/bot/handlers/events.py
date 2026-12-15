"""Gestion de eventos: /nuevo, /pendientes, botones y respuestas pendientes."""

import re
from datetime import datetime

import structlog
from telegram import Update
from telegram.ext import ContextTypes

from app.bot.deps import Deps, get_deps
from app.bot.formatting import choice_labels, event_card
from app.bot.keyboards import (
    MAX_LABEL,
    confirm_delete_keyboard,
    event_card_keyboard,
    event_list_keyboard,
    creation_keyboard,
)
from app.bot.handlers.recipient import today_text
from app.bot.permissions import EVENT_ROLES, acting_user_id, restricted
from app.database.models import Role
from app.database.session import session_scope
from app.gcal.errors import CalendarError, EventNotFound
from app.database.models import CalendarEvent, User, UserStatus, utcnow
from app.nlp.dates import FORMAT_HELP, DateParseError, parse_explicit_when
from app.reminders import rules
from app.reminders.rules import OffsetParseError, format_offset
from app.services import assistant, conversation
from app.services import events as event_service
from app.services.events import EventInputError

log = structlog.get_logger(__name__)

CALLBACK_RE = re.compile(r"^(ev|mv|rn|del|delok|delser):(\d{1,12})$")
CALLBACK_PATTERN = r"^(ev|mv|rn|del|delok|delser):"
PICK_PATTERN = r"^pk:"
# Estados que vienen de un boton y esperan un dato puntual.
BUTTON_STATES = (
    conversation.AWAIT_DATETIME,
    conversation.AWAIT_TITLE,
    conversation.AWAIT_OFFSET,
    conversation.AWAIT_WIPE,
)
PENDING_DAYS = 30
PENDING_MAX = 20
GONE = "Ese evento ya no existe en el calendario."

USAGE_NEW = (
    "Usá: /nuevo DD/MM HH:MM Título\n\n"
    "Ejemplos:\n"
    "/nuevo 25/11 15:00 Renovar certificado SSL\n"
    "/nuevo mañana 10:00 Reunión con el cliente\n"
    "/nuevo 25/11 Vence la licencia (día completo)"
)





def _today(deps: Deps):
    return datetime.now(deps.settings.tz).date()


@restricted(*EVENT_ROLES)
async def new_command(update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role) -> None:
    deps = get_deps(context)
    message = update.effective_message
    text = " ".join(context.args or [])
    if not text:
        await message.reply_text(USAGE_NEW)
        return
    try:
        when, title = parse_explicit_when(text, _today(deps))
        event_id, view = await event_service.create_event(
            deps,
            update.effective_user.id,
            title,
            when.day,
            when.at,
            owner_user_id=acting_user_id(deps, update),
        )
    except (DateParseError, EventInputError) as exc:
        await message.reply_text(f"{exc}\n\n{USAGE_NEW}")
        return
    except CalendarError as exc:
        log.warning("event_create_failed", error=type(exc).__name__)
        await message.reply_text(f"No pude crear el recordatorio.\n{exc}")
        return
    actor = acting_user_id(deps, update)
    with session_scope(deps.sessions) as session:
        notices = rules.describe_rules(
            session, session.get(CalendarEvent, event_id), actor, deps.settings
        )
        people = rules.participant_choices(session, event_id, actor)
    question = "¿A quién más le aviso?" if people else "¿Querés agregar otro?"
    await message.reply_text(
        "✅ Recordatorio creado\n"
        + event_card(view, deps.settings.tz, deps.settings.google_calendar_name)
        + f"\nAvisos: {notices}.\n\n{question}",
        reply_markup=creation_keyboard(event_id, people),
    )


@restricted(*EVENT_ROLES)
async def pending_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role
) -> None:
    await _send_list(
        update, get_deps(context), "ev", "Tocá uno para verlo, cambiarlo o eliminarlo."
    )


@restricted(*EVENT_ROLES)
async def delete_command(update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role) -> None:
    """Lista los proximos eventos para elegir cual eliminar (siempre se confirma)."""
    await _send_list(update, get_deps(context), "del", "¿Cuál querés eliminar?")


async def _send_list(update: Update, deps: Deps, action: str, prompt: str) -> None:
    try:
        unique = await event_service.upcoming(deps, PENDING_DAYS)
    except CalendarError as exc:
        await update.effective_message.reply_text(f"No pude consultar el calendario.\n{exc}")
        return
    if not unique:
        await update.effective_message.reply_text(
            f"No hay recordatorios en los próximos {PENDING_DAYS} días."
        )
        return
    labels = choice_labels(unique[:PENDING_MAX], deps.settings.tz, MAX_LABEL)
    header = f"Pendientes ({PENDING_DAYS} días). {prompt}"
    if any(view.recurring_event_id for _, view in unique):
        header += "\nLos marcados (serie) se repiten: se muestra la próxima fecha."
    if len(unique) > PENDING_MAX:
        header += f"\nMuestro los primeros {PENDING_MAX} de {len(unique)}."
    await update.effective_message.reply_text(
        header, reply_markup=event_list_keyboard(labels, action)
    )


@restricted(*EVENT_ROLES)
async def on_event_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role
) -> None:
    query = update.callback_query
    await query.answer()
    match = CALLBACK_RE.match(query.data or "")
    if not match:
        return
    action, event_id = match[1], int(match[2])
    deps = get_deps(context)
    tz, cal_name = deps.settings.tz, deps.settings.google_calendar_name
    tg_user_id = update.effective_user.id

    try:
        if action == "delok":
            title = await event_service.delete_event(deps, tg_user_id, event_id)
            await query.edit_message_text(f"🗑 Eliminado: {title}")
            return
        if action == "delser":
            title = await event_service.delete_series(deps, tg_user_id, event_id)
            await query.edit_message_text(f"🗑 Serie eliminada: {title} (todas las fechas)")
            return

        # El resto parte del estado actual en Google, no del espejo.
        view = await event_service.fetch_event(deps, event_id)
        card = event_card(view, tz, cal_name)
        if action == "ev":
            await query.edit_message_text(card, reply_markup=event_card_keyboard(event_id, view))
        elif action == "del":
            recurring = bool(view.recurring_event_id or view.rrule)
            question = (
                "Este recordatorio se repite. ¿Qué elimino?"
                if recurring
                else "¿Eliminar este recordatorio?"
            )
            await query.edit_message_text(
                f"{question}\n\n{card}\n\nNo se puede deshacer.",
                reply_markup=confirm_delete_keyboard(event_id, recurring),
            )
        else:
            kind = conversation.AWAIT_DATETIME if action == "mv" else conversation.AWAIT_TITLE
            user_id = acting_user_id(deps, update)
            with session_scope(deps.sessions) as session:
                conversation.set_state(session, user_id, kind, event_id)
            ask = (
                f"Enviá la nueva fecha para «{view.title}».\n{FORMAT_HELP}"
                if action == "mv"
                else f"Enviá el nuevo título para «{view.title}»."
            )
            await update.effective_message.reply_text(f"{ask}\nPara dejarlo como está: cancelar")
    except EventNotFound:
        await query.edit_message_text(GONE)
    except EventInputError as exc:
        await query.edit_message_text(str(exc))
    except CalendarError as exc:
        log.warning("event_action_failed", action=action, error=type(exc).__name__)
        await update.effective_message.reply_text(f"No pude completar la operación.\n{exc}")


@restricted(Role.ADMIN, Role.EDITOR, Role.RECIPIENT)
async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role) -> None:
    """Texto libre. Si el bot esperaba una respuesta, la procesa."""
    deps = get_deps(context)
    message = update.effective_message
    if role is Role.RECIPIENT:
        # Los destinatarios no crean ni cambian eventos: se les explica, sin
        # interpretar el texto ni tocar el calendario.
        # Un destinatario solo lee y confirma: le mostramos lo de hoy.
        await message.reply_text(today_text(deps, update.effective_user.id))
        return
    text = (message.text or "").strip()
    user_id = acting_user_id(deps, update)

    with session_scope(deps.sessions) as session:
        state = conversation.get_state(session, user_id)
        pending = (state.kind, state.event_id, state.payload or {}) if state else None
    kind, event_id, payload = pending or (None, None, {})
    if kind == conversation.AWAIT_WIPE:
        await _confirm_wipe(update, deps, role, user_id, text)
        return
    if kind not in BUTTON_STATES:
        # Lenguaje natural: el asistente interpreta, valida y ejecuta.
        reply = await assistant.handle_message(
            deps, assistant.Who(update.effective_user.id, user_id), text
        )
        await message.reply_text(reply.text, reply_markup=reply.markup)
        return

    if text.lower() in ("cancelar", "cancelá", "cancela"):
        with session_scope(deps.sessions) as session:
            conversation.clear_state(session, user_id)
        await message.reply_text("Listo, no cambié nada.")
        return

    tg_user_id = update.effective_user.id
    try:
        if kind == conversation.AWAIT_DATETIME:
            when, rest = parse_explicit_when(text, _today(deps))
            if rest:
                raise DateParseError(f"Sobra texto después de la fecha: «{rest}». {FORMAT_HELP}")
            view = await event_service.reschedule_event(
                deps, tg_user_id, event_id, when.day, when.at
            )
        elif kind == conversation.AWAIT_OFFSET:
            target = payload.get("target_user_id", user_id)
            await _add_offset(update, deps, user_id, target, event_id, text)
            return
        else:
            view = await event_service.rename_event(deps, tg_user_id, event_id, text)
    except (DateParseError, EventInputError, OffsetParseError) as exc:
        # El estado sigue vigente: puede reintentar.
        await message.reply_text(f"{exc}\nProbá de nuevo o escribí: cancelar")
        return
    except EventNotFound:
        with session_scope(deps.sessions) as session:
            conversation.clear_state(session, user_id)
        await message.reply_text(GONE)
        return
    except CalendarError as exc:
        await message.reply_text(f"No pude guardar el cambio.\n{exc}")
        return

    with session_scope(deps.sessions) as session:
        conversation.clear_state(session, user_id)
    await message.reply_text(
        "✅ Recordatorio actualizado\n"
        + event_card(view, deps.settings.tz, deps.settings.google_calendar_name)
    )


async def _add_offset(
    update: Update, deps: Deps, user_id: int, target_id: int, event_id: int, text: str
) -> None:
    """Respuesta a 'Otra anticipación': agrega la regla de aviso para el
    usuario elegido (uno mismo o un destinatario)."""
    offset = rules.parse_offset(text)
    event_service.load_row(deps, event_id)
    with session_scope(deps.sessions) as session:
        event = session.get(CalendarEvent, event_id)
        target = session.get(User, target_id)
        if target is None or target.status != UserStatus.ACTIVE.value:
            conversation.clear_state(session, user_id)
            raise OffsetParseError("Ese usuario ya no está activo.")
        who = "Te aviso" if target_id == user_id else f"Le aviso a {target.alias}"
        rule = rules.add_rule(session, event, target_id, offset, deps.settings, utcnow())
        if rule is not None and target_id != user_id:
            rules.ensure_recipient(session, event_id, target_id)
        if rule is None:
            raise OffsetParseError("Ese aviso ya quedaría en el pasado.")
        when = rules.fire_time(event, offset, deps.settings).astimezone(deps.settings.tz)
        conversation.clear_state(session, user_id)
    await update.effective_message.reply_text(
        f"✅ {who} {format_offset(offset)} ({when:%d/%m %H:%M})."
    )


@restricted(*EVENT_ROLES)
async def on_pick_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role) -> None:
    """Eleccion de un evento entre varias coincidencias (lenguaje natural)."""
    query = update.callback_query
    await query.answer()
    match = re.fullmatch(r"pk:(\d{1,12})", query.data or "")
    if not match:
        return
    deps = get_deps(context)
    who = assistant.Who(update.effective_user.id, acting_user_id(deps, update))
    reply = await assistant.apply_pick(deps, who, int(match[1]))
    await query.edit_message_text(reply.text, reply_markup=reply.markup)


WIPE_PHRASE = "BORRAR TODO"


@restricted(Role.ADMIN)
async def wipe_command(update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role) -> None:
    """Borrar todo el calendario. Solo el administrador, con confirmacion escrita."""
    deps = get_deps(context)
    try:
        total = await event_service.count_all(deps)
    except CalendarError as exc:
        await update.effective_message.reply_text(f"No pude consultar el calendario.\n{exc}")
        return
    if total == 0:
        await update.effective_message.reply_text("El calendario ya está vacío.")
        return
    user_id = acting_user_id(deps, update)
    with session_scope(deps.sessions) as session:
        conversation.set_state(session, user_id, conversation.AWAIT_WIPE)
    await update.effective_message.reply_text(
        f"⚠️ Vas a borrar TODOS los eventos del calendario «{deps.settings.google_calendar_name}»: "
        f"{total} en total (cada serie cuenta como uno y se borra completa).\n"
        "También se cancelan todos los avisos. Antes guardo una copia de los eventos en el servidor.\n\n"
        f"Para confirmar escribí exactamente: {WIPE_PHRASE}\n"
        "Cualquier otra respuesta cancela. Vence en 10 minutos."
    )


async def _confirm_wipe(update: Update, deps: Deps, role: Role, user_id: int, text: str) -> None:
    with session_scope(deps.sessions) as session:
        conversation.clear_state(session, user_id)
    message = update.effective_message
    if role is not Role.ADMIN or text.strip() != WIPE_PHRASE:
        await message.reply_text("Cancelado. No borré nada.")
        return
    await message.reply_text("Borrando todo el calendario…")
    try:
        result = await event_service.wipe_calendar(deps, update.effective_user.id)
    except (CalendarError, OSError) as exc:
        log.error("wipe_failed", error=type(exc).__name__)
        await message.reply_text(f"No pude borrar el calendario. No se tocó nada.\n{exc}")
        return
    lines = [f"🗑 Listo. Eventos borrados: {result.deleted}."]
    if result.failed:
        lines.append(f"⚠️ No se pudieron borrar {result.failed}. Probá /borrartodo de nuevo.")
    lines.append(f"Copia guardada en el servidor: {result.backup_path}")
    await message.reply_text("\n".join(lines))
