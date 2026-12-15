"""Handlers basicos: /start, /help, /estado y texto libre."""

from datetime import datetime

import structlog
from sqlalchemy import func, select, text
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from app import __version__
from app.bot.deps import get_deps
from app.bot.permissions import is_private, resolve_role, restricted
from app.database.models import Role, ScheduledNotification, SyncState, UserStatus, utcnow
from app.database.session import session_scope
from app.gcal.errors import CalendarError, CalendarNotConfigured
from app.services.audit import audit
from app.users.invitations import InvitationError, redeem_invitation
from app.users.service import count_users, ensure_admin, get_by_tg_id

log = structlog.get_logger(__name__)

HELP_ADMIN = (
    "Comandos disponibles:\n"
    "/start - Inicializar el bot\n"
    "/help - Mostrar esta ayuda\n"
    "/nuevo - Crear recordatorio\n"
    "/pendientes - Ver, cambiar o eliminar recordatorios\n"
    "/eliminar - Eliminar un recordatorio\n"
    "/hoy - Recordatorios de hoy\n"
    "/manana - Recordatorios de mañana\n"
    "/semana - Agenda de los próximos 7 días\n"
    "/invitar - Invitar a un destinatario\n"
    "/usuarios - Gestionar usuarios e invitaciones\n"
    "/sincronizar - Traer ya los cambios de Google Calendar\n"
    "/borrartodo - Borrar todo el calendario (pide confirmación)\n"
    "/estado - Estado general de servicios"
)
HELP_EDITOR = (
    "Comandos disponibles:\n"
    "/nuevo - Crear recordatorio\n"
    "/pendientes - Ver, cambiar o eliminar recordatorios\n"
    "/eliminar - Eliminar un recordatorio\n"
    "/hoy - Recordatorios de hoy\n"
    "/manana - Recordatorios de mañana\n"
    "/semana - Agenda de los próximos 7 días\n"
    "/misrecordatorios - Ver tus avisos\n"
    "/notificaciones - Pausar o reanudar tus avisos\n"
    "/salir - Dejar de participar\n"
    "/help - Mostrar esta ayuda\n\n"
    "También podés escribirme, por ejemplo: «Recordame mañana a las 15 llamar al banco»."
)
HELP_RECIPIENT = (
    "Cuando te llegue un recordatorio, tocá ✅ Confirmar.\n"
    "Si no lo tocás, te lo vuelvo a recordar cada 5 minutos.\n\n"
    "Comandos:\n"
    "/misrecordatorios - Ver tus recordatorios asignados\n"
    "/notificaciones - Pausar o reanudar tus avisos\n"
    "/salir - Dejar de participar\n"
    "/help - Mostrar esta ayuda"
)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Abierto a cualquiera, pero solo en chat privado."""
    tg_user = update.effective_user
    message = update.effective_message
    if tg_user is None or message is None or not is_private(update):
        return
    deps = get_deps(context)
    if not deps.limiter.allow(tg_user.id):
        return

    if deps.settings.setup_mode:
        log.warning("start_in_setup_mode", tg_user_id=tg_user.id)
        await message.reply_text(
            "Modo configuración: todavía no hay administrador.\n"
            f"Tu Telegram User ID es: {tg_user.id}\n"
            "Cargalo en ADMIN_TELEGRAM_ID del archivo .env y reiniciá el bot."
        )
        return

    with session_scope(deps.sessions) as session:
        role = resolve_role(session, deps.settings, tg_user.id)
        if role is Role.ADMIN:
            user = ensure_admin(
                session,
                tg_user_id=tg_user.id,
                chat_id=update.effective_chat.id,
                name=tg_user.full_name,
                alias=tg_user.first_name or "Admin",
            )
            audit(session, action="start", result="ok", tg_user_id=tg_user.id, user_id=user.id)
        else:
            audit(
                session,
                action="start",
                result="ok" if role else "denied",
                tg_user_id=tg_user.id,
            )

    if role is Role.ADMIN:
        await message.reply_text(
            f"Hola, {tg_user.first_name}. Bot en línea y te reconozco como administrador.\n"
            "Usá /help para ver los comandos."
        )
    elif role in (Role.RECIPIENT, Role.EDITOR):
        await message.reply_text("Hola. Ya estás registrado para recibir avisos.")
    else:
        token = (context.args or [None])[0]
        if token:
            await _register(update, context, token)
            return
        with session_scope(deps.sessions) as session:
            known = get_by_tg_id(session, tg_user.id)
            waiting = known is not None and known.status == UserStatus.PENDING.value
        if waiting:
            await message.reply_text("Tu registro espera la aprobación del administrador.")
            return
        log.warning("start_unknown_user", tg_user_id=tg_user.id)
        await message.reply_text(
            "Este bot es privado. Necesitás una invitación del administrador."
        )


async def _register(update: Update, context: ContextTypes.DEFAULT_TYPE, token: str) -> None:
    """Canjea una invitacion. El usuario queda pendiente hasta que el admin apruebe."""
    deps = get_deps(context)
    tg_user = update.effective_user
    message = update.effective_message
    try:
        with session_scope(deps.sessions) as session:
            user = redeem_invitation(
                session, token, tg_user.id, update.effective_chat.id, tg_user.full_name, utcnow()
            )
            audit(session, action="invite_redeem", result="ok", tg_user_id=tg_user.id, user_id=user.id)
            user_id, alias = user.id, user.alias
    except InvitationError as exc:
        with session_scope(deps.sessions) as session:
            audit(session, action="invite_redeem", result="denied", tg_user_id=tg_user.id)
        log.warning("invite_rejected", tg_user_id=tg_user.id)
        await message.reply_text(str(exc))
        return
    await message.reply_text(
        f"Hola, {alias}. Tu registro quedó pendiente: el administrador tiene que aprobarlo.\n"
        "Te aviso por acá cuando esté listo."
    )
    # El nombre de Telegram es informativo: la identidad es el ID numerico.
    try:
        await context.bot.send_message(
            chat_id=deps.settings.admin_telegram_id,
            text=(
                "Nueva solicitud de registro\n"
                f"Invitación: {alias}\n"
                f"Nombre en Telegram: {tg_user.full_name}\n"
                f"ID de Telegram: {tg_user.id}\n\n"
                "¿Es la persona que invitaste?"
            ),
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("Aprobar", callback_data=f"ua:{user_id}"),
                        InlineKeyboardButton("Rechazar", callback_data=f"ur:{user_id}"),
                    ]
                ]
            ),
        )
    except (TelegramError, OSError):
        log.exception("admin_notice_failed")


@restricted(Role.ADMIN, Role.EDITOR, Role.RECIPIENT)
async def help_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role
) -> None:
    await update.effective_message.reply_text(
        {Role.ADMIN: HELP_ADMIN, Role.EDITOR: HELP_EDITOR}.get(role, HELP_RECIPIENT)
    )


@restricted(Role.ADMIN)
async def status_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role
) -> None:
    deps = get_deps(context)
    try:
        with session_scope(deps.sessions) as session:
            session.execute(text("SELECT 1"))
            users = count_users(session)
        db_line = f"Base de datos: OK ({users} usuario/s)"
    except Exception:
        log.exception("status_db_error")
        db_line = "Base de datos: ERROR (ver logs)"

    try:
        info = await deps.calendar.run(lambda gw: gw.verify())
        cal_line = f"Google Calendar: OK (calendario «{info.name}»)"
    except CalendarNotConfigured as exc:
        cal_line = f"Google Calendar: sin configurar. {exc}"
    except CalendarError as exc:
        cal_line = f"Google Calendar: ERROR. {exc}"

    try:
        with session_scope(deps.sessions) as session:
            counts = dict(
                session.execute(
                    select(ScheduledNotification.status, func.count()).group_by(
                        ScheduledNotification.status
                    )
                ).all()
            )
        notif_line = (
            f"Avisos: {counts.get('pending', 0)} pendientes, "
            f"{counts.get('failed', 0)} fallidos, {counts.get('expired', 0)} vencidos"
        )
    except Exception:
        log.exception("status_notifications_error")
        notif_line = "Avisos: ERROR (ver logs)"

    sync_line = _sync_line(deps)

    now = datetime.now(deps.settings.tz)
    await update.effective_message.reply_text(
        "Estado\n"
        f"Bot: en línea (v{__version__})\n"
        f"{db_line}\n"
        f"Hora: {now:%d/%m/%Y %H:%M} ({deps.settings.timezone})\n"
        f"{cal_line}\n"
        f"{sync_line}\n"
        f"{notif_line}"
    )


def _sync_line(deps) -> str:
    with session_scope(deps.sessions) as session:
        state = session.get(SyncState, deps.settings.google_calendar_id)
        if state is None or state.status == "never":
            return "Sincronización: todavía no corrió"
        last = (
            f"{state.last_ok_utc.astimezone(deps.settings.tz):%d/%m %H:%M}"
            if state.last_ok_utc
            else "nunca"
        )
        if state.status == "ok":
            return f"Sincronización: OK (última: {last})"
        return (
            f"Sincronización: ERROR, {state.fail_count} intento(s) seguidos "
            f"(última buena: {last}). {state.last_error or ''}"
        )


@restricted(Role.ADMIN)
async def sync_command(update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role) -> None:
    """Fuerza una sincronizacion con Google Calendar."""
    from app.gcal.sync import run_sync

    deps = get_deps(context)
    try:
        result = await run_sync(deps)
    except CalendarError as exc:
        await update.effective_message.reply_text(f"No pude sincronizar.\n{exc}")
        return
    kind = "completa" if result.full else "de cambios"
    await update.effective_message.reply_text(
        f"Sincronización {kind} lista.\n"
        f"Actualizados: {result.updated}\n"
        f"Eliminados: {result.cancelled}\n"
        f"Series recalculadas: {result.series}"
    )


async def echo_reply(update: Update) -> None:
    """Respuesta provisoria al texto libre. El interprete llega en el Checkpoint 7."""
    received = (update.effective_message.text or "")[:200]
    await update.effective_message.reply_text(
        f"Recibí tu mensaje: «{received}»\n"
        "Todavía no interpreto lenguaje natural. Usá /help para ver los comandos."
    )


@restricted(Role.ADMIN)
async def free_text(
    update: Update, context: ContextTypes.DEFAULT_TYPE, role: Role
) -> None:
    await echo_reply(update)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Registra el error. Al usuario no se le muestran detalles internos."""
    log.error("handler_error", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message and is_private(update):
        try:
            await update.effective_message.reply_text(
                "Ocurrió un error. Ya quedó registrado."
            )
        except Exception:
            log.exception("error_reply_failed")
