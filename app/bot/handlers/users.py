"""Gestion de usuarios (solo administrador): /invitar, /usuarios y sus botones."""

import structlog
from telegram import BotCommandScopeChat, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest, TelegramError
from telegram.ext import ContextTypes

from app.bot.callbacks import parse_callback
from app.bot.commands import EDITOR_COMMANDS, RECIPIENT_COMMANDS
from app.bot.deps import Deps, get_deps
from app.bot.permissions import restricted
from app.database.models import Role, User, UserStatus, utcnow
from app.database.session import session_scope
from app.services.audit import audit
from app.users import invitations
from app.users.invitations import InvitationError
from app.users.service import list_recipients, set_status

log = structlog.get_logger(__name__)

USER_PATTERN = r"^(ua|ur|ux|uxok|uy|ix|um|ue|ueok|un):"
STATUS_TEXT = {
    UserStatus.ACTIVE.value: "activo",
    UserStatus.PENDING.value: "pendiente de aprobación",
    UserStatus.DISABLED.value: "revocado",
    UserStatus.LEFT.value: "se fue",
}
USAGE_INVITE = "Usá: /invitar Nombre\nEjemplo: /invitar Juan"


@restricted(Role.ADMIN)
async def invite_command(update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role) -> None:
    deps = get_deps(context)
    alias = " ".join(context.args or [])
    if not alias:
        await update.effective_message.reply_text(USAGE_INVITE)
        return
    try:
        with session_scope(deps.sessions) as session:
            invitation, token = invitations.create_invitation(session, alias, utcnow())
            audit(
                session,
                action="invite_create",
                result="ok",
                tg_user_id=update.effective_user.id,
                detail={"alias": invitation.alias},
            )
            alias = invitation.alias
    except InvitationError as exc:
        await update.effective_message.reply_text(f"{exc}\n\n{USAGE_INVITE}")
        return
    link = f"https://t.me/{context.bot.username}?start={token}"
    await update.effective_message.reply_text(
        f"Invitación para {alias}:\n{link}\n\n"
        "Vence en 24 horas y sirve una sola vez.\n"
        "Mandásela solo a esa persona: quien la abra primero pide el registro. "
        "Igual vas a tener que aprobarlo."
    )


def users_panel(deps: Deps) -> tuple[str, InlineKeyboardMarkup | None]:
    rows: list[list[InlineKeyboardButton]] = []
    lines = ["Usuarios"]
    with session_scope(deps.sessions) as session:
        users = list_recipients(session)
        pending = invitations.pending_invitations(session, utcnow())
        if not users:
            lines.append("Todavía no hay destinatarios. Sumá uno con /invitar Nombre.")
        for user in users:
            extra = " · puede editar" if user.role == Role.EDITOR.value else ""
            lines.append(f"• {user.alias} — {STATUS_TEXT.get(user.status, user.status)}{extra}")
            if user.status == UserStatus.PENDING.value:
                rows.append(
                    [
                        InlineKeyboardButton(f"Aprobar a {user.alias}"[:40], callback_data=f"ua:{user.id}"),
                        InlineKeyboardButton("Rechazar", callback_data=f"ur:{user.id}"),
                    ]
                )
            elif user.status == UserStatus.ACTIVE.value:
                if user.role == Role.EDITOR.value:
                    edit = InlineKeyboardButton("Quitar edición", callback_data=f"un:{user.id}")
                else:
                    edit = InlineKeyboardButton("Permitir editar", callback_data=f"ue:{user.id}")
                rows.append(
                    [
                        InlineKeyboardButton(f"Revocar a {user.alias}"[:40], callback_data=f"ux:{user.id}"),
                        edit,
                    ]
                )
            elif user.status == UserStatus.DISABLED.value:
                rows.append(
                    [InlineKeyboardButton(f"Reactivar a {user.alias}"[:40], callback_data=f"uy:{user.id}")]
                )
        if pending:
            lines.append("\nInvitaciones sin usar")
        tz = deps.settings.tz
        for inv in pending:
            lines.append(f"• {inv.alias} — vence {inv.expires_at.astimezone(tz):%d/%m %H:%M}")
            rows.append(
                [InlineKeyboardButton(f"Anular invitación de {inv.alias}"[:40], callback_data=f"ix:{inv.id}")]
            )
    return "\n".join(lines), InlineKeyboardMarkup(rows) if rows else None


@restricted(Role.ADMIN)
async def users_command(update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role) -> None:
    text, markup = users_panel(get_deps(context))
    await update.effective_message.reply_text(text, reply_markup=markup)


async def _tell(context: ContextTypes.DEFAULT_TYPE, chat_id: int, text: str) -> None:
    """Mensaje a un destinatario. Si falla (bloqueo el bot), no corta la operacion."""
    try:
        await context.bot.send_message(chat_id=chat_id, text=text)
    except (TelegramError, OSError):
        log.warning("user_notice_failed")


async def _set_menu(context: ContextTypes.DEFAULT_TYPE, chat_id: int, role: str) -> None:
    commands = EDITOR_COMMANDS if role == Role.EDITOR.value else RECIPIENT_COMMANDS
    try:
        await context.bot.set_my_commands(commands, scope=BotCommandScopeChat(chat_id))
    except (TelegramError, OSError):
        log.warning("recipient_menu_not_set")


@restricted(Role.ADMIN)
async def on_user_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role) -> None:
    query = update.callback_query
    parsed = parse_callback(
        query.data,
        {"ua": 1, "ur": 1, "ux": 1, "uxok": 1, "uy": 1, "ix": 1, "um": 1, "ue": 1, "ueok": 1, "un": 1},
    )
    if parsed is None:
        await query.answer()
        return
    action, (target_id,) = parsed
    deps = get_deps(context)
    admin_tg = update.effective_user.id
    toast = None
    notify: tuple[int, str] | None = None
    menu: tuple[int, str] | None = None

    with session_scope(deps.sessions) as session:
        if action == "ix":
            inv = invitations.revoke_invitation(session, target_id)
            toast = "Invitación anulada." if inv else "Esa invitación ya no estaba vigente."
            if inv:
                audit(session, action="invite_revoke", result="ok", tg_user_id=admin_tg)
        elif action != "um":
            user = session.get(User, target_id)
            # Solo destinatarios y editores: la fila del administrador nunca se toca desde aca.
            if user is None or user.role not in (Role.RECIPIENT.value, Role.EDITOR.value):
                toast = "Ese usuario ya no existe."
            elif action == "ue":
                if user.status == UserStatus.ACTIVE.value and user.role == Role.RECIPIENT.value:
                    await query.answer()
                    await query.edit_message_text(
                        f"¿Permitir que {user.alias} edite?\n"
                        "Va a poder ver todo el calendario Recordatorios y crear, cambiar "
                        "y eliminar eventos. No puede gestionar usuarios.",
                        reply_markup=InlineKeyboardMarkup(
                            [
                                [
                                    InlineKeyboardButton("Sí, permitir", callback_data=f"ueok:{user.id}"),
                                    InlineKeyboardButton("No", callback_data="um:0"),
                                ]
                            ]
                        ),
                    )
                    return
                toast = "Ese usuario no puede recibir ese permiso ahora."
            elif action in ("ueok", "un"):
                grant = action == "ueok"
                was, now_role = (
                    (Role.RECIPIENT, Role.EDITOR) if grant else (Role.EDITOR, Role.RECIPIENT)
                )
                if user.status != UserStatus.ACTIVE.value or user.role != was.value:
                    toast = "El estado de ese usuario ya cambió."
                else:
                    user.role = now_role.value
                    audit(
                        session,
                        action="editor_grant" if grant else "editor_revoke",
                        result="ok",
                        tg_user_id=admin_tg,
                        user_id=user.id,
                    )
                    toast = "Ahora puede editar." if grant else "Ya no puede editar."
                    notify = (
                        user.tg_chat_id,
                        "✏️ Ahora podés crear y cambiar recordatorios. Usá /help para ver cómo."
                        if grant
                        else "Ya no podés crear ni cambiar recordatorios. Seguís recibiendo tus avisos.",
                    )
                    menu = (user.tg_chat_id, user.role)
            elif action == "ux":
                if user.status == UserStatus.ACTIVE.value:
                    await query.answer()
                    await query.edit_message_text(
                        f"¿Revocar a {user.alias}?\n"
                        "Deja de recibir avisos y se apagan sus reglas. "
                        "Se puede reactivar después.",
                        reply_markup=InlineKeyboardMarkup(
                            [
                                [
                                    InlineKeyboardButton("Sí, revocar", callback_data=f"uxok:{user.id}"),
                                    InlineKeyboardButton("No", callback_data="um:0"),
                                ]
                            ]
                        ),
                    )
                    return
                toast = "Ese usuario ya no está activo."
            else:
                expected, new_status, done, message = {
                    "ua": (UserStatus.PENDING, UserStatus.ACTIVE, "Aprobado.",
                           "✅ Ya estás autorizado. Vas a recibir acá los avisos que te asignen.\n"
                           "Usá /help para ver los comandos."),
                    "ur": (UserStatus.PENDING, UserStatus.DISABLED, "Rechazado.",
                           "El administrador no aprobó tu registro."),
                    "uxok": (UserStatus.ACTIVE, UserStatus.DISABLED, "Revocado.",
                             "El administrador desactivó tu acceso. Ya no vas a recibir avisos."),
                    "uy": (UserStatus.DISABLED, UserStatus.ACTIVE, "Reactivado.",
                           "✅ El administrador reactivó tu acceso."),
                }[action]  # fmt: skip
                if user.status != expected.value:
                    toast = "El estado de ese usuario ya cambió."
                else:
                    set_status(session, user, new_status)
                    audit(
                        session,
                        action=f"user_{new_status.value}",
                        result="ok",
                        tg_user_id=admin_tg,
                        user_id=user.id,
                    )
                    toast = done
                    notify = (user.tg_chat_id, message)
                    if new_status is UserStatus.ACTIVE:
                        menu = (user.tg_chat_id, user.role)

    await query.answer(toast)
    if notify:
        await _tell(context, *notify)
    if menu is not None:
        await _set_menu(context, *menu)
    text, markup = users_panel(deps)
    try:
        await query.edit_message_text(text, reply_markup=markup)
    except BadRequest:
        pass
