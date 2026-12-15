"""Botones de reglas de aviso (administrador) y de los avisos recibidos.

Reglas: el administrador configura avisos propios o de cualquier usuario
activo. El ultimo numero del callback es el usuario destino; si falta, es
el propio administrador.
"""

from datetime import timedelta

import structlog
from sqlalchemy import select
from telegram import InlineKeyboardMarkup, Update
from telegram.error import BadRequest, TelegramError
from telegram.ext import ContextTypes

from app.bot.callbacks import parse_callback
from app.bot.deps import Deps, get_deps
from app.bot.keyboards import creation_keyboard, rules_keyboard
from app.bot.permissions import EVENT_ROLES, acting_user_id, restricted
from app.database.models import (
    CalendarEvent,
    NotificationStatus as St,
    ReminderRule,
    Role,
    ScheduledNotification,
    User,
    UserStatus,
    utcnow,
)
from app.database.session import session_scope
from app.gcal.errors import EventNotFound
from app.reminders import confirm, rules
from app.reminders.notifications import SNOOZE_OPTIONS
from app.reminders.rules import OFFSET_HELP, format_offset
from app.services import conversation
from app.services.audit import audit
from app.services.events import load_row
from app.users.service import active_users, get_by_tg_id

log = structlog.get_logger(__name__)

RULE_PATTERN = r"^(rl|rs|ro|rx|rd):"
NOTIFICATION_PATTERN = r"^(ack|sz|off):"
GONE = "Ese evento ya no existe en el calendario."
ALLOWED_SNOOZE = {minutes for minutes, _ in SNOOZE_OPTIONS}
DETAIL_TEXT = {
    "basic": "título, fecha y hora",
    "full": "título, fecha, hora y descripción",
}





def rules_panel(
    deps: Deps, event_id: int, target_id: int, admin_id: int
) -> tuple[str, InlineKeyboardMarkup]:
    """Avisos de un evento para un usuario, con botones para cambiarlos."""
    event = load_row(deps, event_id)
    tz = deps.settings.tz
    with session_scope(deps.sessions) as session:
        target = session.get(User, target_id)
        if target is None or target.status != UserStatus.ACTIVE.value:
            target_id, target = admin_id, session.get(User, admin_id)
        is_self = target_id == admin_id
        items = [(r.id, r.offset_seconds) for r in rules.list_rules(session, event_id, target_id)]
        people = [
            (u.id, "Mis avisos" if u.id == admin_id else f"Avisos de {u.alias}")
            for u in active_users(session)
            if u.id != target_id
        ]
        detail = None
        if not is_self:
            detail = rules.ensure_recipient(session, event_id, target_id).detail_level
        alias = target.alias

    lines = [f"Avisos de «{event.title}»" + ("" if is_self else f" para {alias}")]
    if not items:
        lines.append("No hay avisos configurados.")
    for _rule_id, offset in sorted(items, key=lambda item: -item[1]):
        when = rules.fire_time(event, offset, deps.settings).astimezone(tz)
        lines.append(f"• {format_offset(offset).capitalize()} — {when:%d/%m %H:%M}")
    detail_button = None
    if detail is not None:
        lines.append(f"\n{alias} ve: {DETAIL_TEXT[detail]}.")
        detail_button = (
            "Mostrarle también la descripción" if detail == "basic" else "Ocultarle la descripción"
        )
    lines.append("\nTocá para agregar o quitar.")
    buttons = [(rule_id, f"Quitar: {format_offset(offset)}") for rule_id, offset in items]
    return "\n".join(lines), rules_keyboard(
        event_id, buttons, None if is_self else target_id, detail_button, people
    )


async def _edit(query, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    try:
        await query.edit_message_text(text, reply_markup=markup)
    except BadRequest:
        pass  # "message is not modified": el panel ya mostraba eso


def _valid_target(deps: Deps, target_id: int) -> bool:
    with session_scope(deps.sessions) as session:
        user = session.get(User, target_id)
        return user is not None and user.status == UserStatus.ACTIVE.value


@restricted(*EVENT_ROLES)
async def on_rule_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role) -> None:
    query = update.callback_query
    parsed = parse_callback(
        query.data, {"rl": (2, 3), "rs": (1, 2), "ro": (1, 2), "rx": 1, "rd": 2}
    )
    if parsed is None:
        await query.answer()
        return
    action, args = parsed
    deps = get_deps(context)
    admin_id = acting_user_id(deps, update)
    toast: str | None = None

    try:
        if action == "rx":
            with session_scope(deps.sessions) as session:
                rule = session.get(ReminderRule, args[0])
                if rule is None:
                    raise EventNotFound(GONE)
                event_id, target_id = rule.event_id, rule.user_id
                rules.remove_rule(session, rule)
            toast = "Aviso quitado."
        else:
            event_id = args[0]
            expected = {"rl": 3, "rs": 2, "ro": 2, "rd": 2}[action]
            target_id = args[-1] if len(args) == expected else admin_id
            if not _valid_target(deps, target_id):
                await query.answer("Ese usuario ya no está activo.", show_alert=True)
                return
        load_row(deps, event_id)  # valida calendario y que no este cancelado

        if action == "rl":
            with session_scope(deps.sessions) as session:
                event = session.get(CalendarEvent, event_id)
                rule = rules.add_rule(session, event, target_id, args[1], deps.settings, utcnow())
                if rule is not None and target_id != admin_id:
                    rules.ensure_recipient(session, event_id, target_id)
                    audit(
                        session, action="rule_add_recipient", result="ok",
                        tg_user_id=update.effective_user.id, user_id=target_id, event_id=event_id,
                    )
            toast = (
                f"Listo: {format_offset(args[1])}."
                if rule
                else "Ese aviso ya quedaría en el pasado."
            )
        elif action == "rd":
            # Autorizacion expresa para compartir la descripcion (o quitarla).
            with session_scope(deps.sessions) as session:
                link = rules.ensure_recipient(session, event_id, target_id)
                link.detail_level = "full" if link.detail_level == "basic" else "basic"
                audit(
                    session, action=f"detail_{link.detail_level}", result="ok",
                    tg_user_id=update.effective_user.id, user_id=target_id, event_id=event_id,
                )
        elif action == "ro":
            with session_scope(deps.sessions) as session:
                conversation.set_state(
                    session, admin_id, conversation.AWAIT_OFFSET, event_id,
                    payload={"target_user_id": target_id},
                )
            await query.answer()
            await update.effective_message.reply_text(
                f"¿Con cuánta anticipación? {OFFSET_HELP}\nPara dejarlo como está: cancelar"
            )
            return
        text, markup = rules_panel(deps, event_id, target_id, admin_id)
    except EventNotFound:
        await query.answer()
        await _edit(query, GONE)
        return
    await query.answer(toast)
    await _edit(query, text, markup)


@restricted(Role.ADMIN, Role.EDITOR, Role.RECIPIENT)
async def on_notification_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role
) -> None:
    """Confirmar, posponer o desactivar. Nada de esto toca Google Calendar."""
    query = update.callback_query
    parsed = parse_callback(query.data, {"ack": 1, "sz": 2, "off": 1})
    if parsed is None:
        await query.answer()
        return
    action, args = parsed
    deps = get_deps(context)
    now = utcnow()
    confirmed = None
    done_text = None  # destinatario que confirma: el aviso pasa a "CONFIRMADO"
    old_messages: list[int] = []

    with session_scope(deps.sessions) as session:
        notif = session.get(ScheduledNotification, args[0])
        user = get_by_tg_id(session, update.effective_user.id)
        # Cada uno opera solo sobre sus propios avisos.
        if notif is None or user is None or notif.user_id != user.id:
            log.warning("notification_callback_denied", tg_user_id=update.effective_user.id)
            await query.answer("No autorizado.", show_alert=True)
            return
        event = session.get(CalendarEvent, notif.event_id)

        if action == "ack":
            confirmed = confirm.acknowledge(session, notif, now, deps.settings.admin_telegram_id)
            log.info("notification_acked", notification_id=notif.id, notify_admin=confirmed is not None)
            if user.role == Role.RECIPIENT.value:
                toast = "¡Confirmado! ✔"
                done_text = confirm.confirmed_text(
                    event.title, event.start_utc, event.all_day, now, deps.settings.tz
                )
                # Limpia el chat: borra los avisos anteriores (este queda como CONFIRMADO).
                old_messages = confirm.take_old_messages(session, user.id, notif.id, now)
            else:
                toast = "Recibido ✔"
        elif action == "off":
            rules.disable_user_rules(session, notif.event_id, user.id)
            toast = "Listo: no vas a recibir más avisos de este evento."
        elif args[1] not in ALLOWED_SNOOZE:
            await query.answer()
            return
        elif event.status == "cancelled":
            toast = "El evento fue cancelado: no hay nada que posponer."
        else:
            root = confirm.root_id(notif)
            key = f"s:{notif.id}:{args[1]}"
            exists = session.scalar(
                select(ScheduledNotification.id).where(ScheduledNotification.idem_key == key)
            )
            if exists:
                toast = "Ya estaba pospuesto."
            else:
                when = now + timedelta(minutes=args[1])
                confirm.cancel_follow_ups(session, root)  # el pospuesto reemplaza la insistencia
                session.add(
                    ScheduledNotification(
                        event_id=notif.event_id,
                        user_id=user.id,
                        rule_id=notif.rule_id,
                        parent_id=root,
                        scheduled_utc=when,
                        due_utc=when,
                        status=St.PENDING,
                        attempts=0,
                        late=False,
                        kind="snooze",
                        idem_key=key,
                    )
                )
                if notif.status == St.SENT:
                    notif.status = St.SNOOZED
                local = when.astimezone(deps.settings.tz)
                toast = f"Te aviso de nuevo a las {local:%H:%M}."

    await query.answer(toast)
    try:
        if done_text is not None:
            await query.edit_message_text(done_text, reply_markup=None)
        else:
            await query.edit_message_reply_markup(reply_markup=None)
    except BadRequest:
        pass
    await delete_messages(context.bot, update.effective_chat.id, old_messages)
    if confirmed is not None and not deps.settings.setup_mode:
        try:
            await context.bot.send_message(
                chat_id=deps.settings.admin_telegram_id,
                text=confirm.confirmation_text(confirmed, now, deps.settings.tz),
            )
        except (TelegramError, OSError) as exc:
            log.warning("confirmation_notice_failed", error=type(exc).__name__)


async def delete_messages(bot, chat_id: int, message_ids: list[int]) -> None:
    """Borra mensajes del bot; si alguno ya no existe o es muy viejo, sigue."""
    for message_id in message_ids:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=message_id)
        except (TelegramError, OSError):
            log.info("old_message_not_deleted")


WHO_PATTERN = r"^(nw|nd):"


@restricted(*EVENT_ROLES)
async def on_who_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role) -> None:
    """Al crear un evento: tocar a alguien le agrega (o le quita) los avisos."""
    query = update.callback_query
    parsed = parse_callback(query.data, {"nw": 2, "nd": 1})
    if parsed is None:
        await query.answer()
        return
    action, args = parsed
    if action == "nd":
        await query.answer("Listo.")
        try:
            await query.edit_message_reply_markup(reply_markup=None)
        except BadRequest:
            pass
        return

    deps = get_deps(context)
    actor = acting_user_id(deps, update)
    event_id, target_id = args
    if target_id == actor or not _valid_target(deps, target_id):
        await query.answer("Ese usuario ya no está activo.", show_alert=True)
        return
    try:
        load_row(deps, event_id)
    except EventNotFound:
        await query.answer()
        await _edit(query, GONE)
        return
    with session_scope(deps.sessions) as session:
        event = session.get(CalendarEvent, event_id)
        target = session.get(User, target_id)
        if rules.list_rules(session, event_id, target_id):
            rules.disable_user_rules(session, event_id, target_id)
            toast = f"{target.alias} no va a recibir avisos de este evento."
        else:
            added = rules.copy_notices(session, event, target_id, actor, deps.settings, utcnow())
            if added:
                labels = ", ".join(
                    rules.describe_offset(o, event.all_day, deps.settings)
                    for o in sorted(added, reverse=True)
                )
                toast = f"Le aviso a {target.alias}: {labels}."
                audit(
                    session, action="rule_add_recipient", result="ok",
                    tg_user_id=update.effective_user.id, user_id=target_id, event_id=event_id,
                )
            else:
                toast = "Esos avisos ya quedarían en el pasado."
        people = rules.participant_choices(session, event_id, actor)
    await query.answer(toast)
    # Se conservan los botones de avisos propios si el mensaje los tenia.
    had_presets = any(
        (b.callback_data or "").startswith("rl:")
        for row in (query.message.reply_markup.inline_keyboard if query.message and query.message.reply_markup else [])
        for b in row
    )
    try:
        await query.edit_message_reply_markup(
            reply_markup=creation_keyboard(event_id, people, had_presets)
        )
    except BadRequest:
        pass
