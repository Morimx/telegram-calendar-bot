"""Punto de entrada: python -m app.main"""

import asyncio
import sys

import structlog
from pydantic import ValidationError
from sqlalchemy.orm import Session, sessionmaker
from telegram import BotCommandScopeChat, Update
from telegram.error import InvalidToken, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    TypeHandler,
    filters,
)

from app import __version__
from app.bot.commands import (
    ADMIN_COMMANDS,
    EDITOR_COMMANDS,
    PUBLIC_COMMANDS,
    RECIPIENT_COMMANDS,
)
from app.bot.deps import DEPS_KEY, Deps
from app.bot.handlers import agenda, common, events, recipient, reminders, users
from app.bot.ratelimit import RateLimiter
from app.bot.network import TelegramRequest
from app.bot.watchdog import Pulse, PulseRequest, run_watchdog
from app.config import Settings, get_settings
from app.database.migrate import run_migrations
from app.gcal.provider import CalendarProvider
from app.gcal.sync import run_sync_loop
from app.database.models import Role
from app.database.session import (
    ensure_sqlite_dir,
    make_engine,
    make_session_factory,
    session_scope,
)
from app.users.service import active_users
from app.logging_config import configure_logging
from app.reminders.scheduler import run_scheduler

log = structlog.get_logger(__name__)

SCHEDULER_KEY = "scheduler_task"
SYNC_KEY = "sync_task"
WATCHDOG_KEY = "watchdog_task"
PULSE_KEY = "pulse"
TASK_KEYS = (SCHEDULER_KEY, SYNC_KEY, WATCHDOG_KEY)



async def _post_init(application: Application) -> None:
    """Menu de comandos: el admin ve los suyos; el resto, solo los publicos.
    Es comodidad visual: la seguridad esta en permissions.py."""
    settings: Settings = application.bot_data[DEPS_KEY].settings
    await application.bot.set_my_commands(PUBLIC_COMMANDS)
    if not settings.setup_mode:
        try:
            await application.bot.set_my_commands(
                ADMIN_COMMANDS, scope=BotCommandScopeChat(settings.admin_telegram_id)
            )
        except TelegramError as exc:
            # Pasa si el admin todavia no le escribio al bot.
            log.warning("admin_menu_not_set", reason=str(exc))
    await _refresh_user_menus(application)
    # Motor de avisos: tarea propia, vive mientras viva el bot.
    application.bot_data[SCHEDULER_KEY] = asyncio.create_task(
        run_scheduler(application.bot_data[DEPS_KEY], application.bot)
    )
    # Sincronizacion periodica con Google Calendar.
    application.bot_data[SYNC_KEY] = asyncio.create_task(
        run_sync_loop(application.bot_data[DEPS_KEY], application.bot)
    )
    # Vigilante: si Telegram deja de entregar mensajes, reinicia el bot.
    application.bot_data[WATCHDOG_KEY] = asyncio.create_task(
        run_watchdog(
            application.bot_data[PULSE_KEY], application.update_queue, application.stop_running
        )
    )
    for key in TASK_KEYS:
        application.bot_data[key].add_done_callback(_stop_if_crashed(application, key))
    me = await application.bot.get_me()
    log.info("bot_ready", username=me.username, setup_mode=settings.setup_mode)


async def _refresh_user_menus(application: Application) -> None:
    """Menu de comandos de cada participante segun su rol (asi un cambio de
    menu llega sin tener que volver a aprobar a nadie)."""
    deps: Deps = application.bot_data[DEPS_KEY]
    with session_scope(deps.sessions) as session:
        people = [
            (u.tg_chat_id, u.role)
            for u in active_users(session)
            if u.tg_user_id != deps.settings.admin_telegram_id
        ]
    for chat_id, role in people:
        commands = EDITOR_COMMANDS if role == Role.EDITOR.value else RECIPIENT_COMMANDS
        try:
            await application.bot.set_my_commands(commands, scope=BotCommandScopeChat(chat_id))
        except TelegramError:
            log.warning("user_menu_not_set")


def _stop_if_crashed(application: Application, name: str):
    """Si una tarea de fondo muere sola, se cierra el bot entero: systemd lo
    vuelve a levantar limpio. Mejor reiniciar que quedar sin avisos."""

    def callback(task: asyncio.Task) -> None:
        if task.cancelled():
            return  # cierre normal
        log.error("background_task_died", task=name, error=repr(task.exception()))
        application.stop_running()

    return callback


async def _post_stop(application: Application) -> None:
    for key in TASK_KEYS:
        task = application.bot_data.pop(key, None)
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    log.info("background_tasks_stopped")


def _on_any_update(pulse: Pulse):
    async def callback(update: Update, context) -> None:
        pulse.processed()
        kind = "callback" if update.callback_query else "message"
        log.info("update_received", kind=kind, tg_user_id=update.effective_user and update.effective_user.id)

    return callback


def build_application(
    settings: Settings, sessions: sessionmaker[Session]
) -> Application:
    pulse = Pulse()
    ipv4 = settings.telegram_force_ipv4
    application = (
        Application.builder()
        .token(settings.telegram_bot_token.get_secret_value())
        .request(TelegramRequest(force_ipv4=ipv4, connection_pool_size=256))
        .get_updates_request(PulseRequest(pulse, force_ipv4=ipv4, connection_pool_size=1))
        .post_init(_post_init)
        .post_stop(_post_stop)
        .build()
    )
    application.bot_data[PULSE_KEY] = pulse
    # Antes que todo: marca que se proceso algo y deja rastro en el log
    # (sin el texto del mensaje).
    application.add_handler(TypeHandler(Update, _on_any_update(pulse)), group=-1)
    application.bot_data[DEPS_KEY] = Deps(
        settings=settings,
        sessions=sessions,
        limiter=RateLimiter(settings.rate_limit_per_minute),
        calendar=CalendarProvider(settings),
    )
    application.add_handler(CommandHandler("hoy", agenda.today))
    application.add_handler(CommandHandler("manana", agenda.tomorrow))
    application.add_handler(CommandHandler("semana", agenda.week))
    application.add_handler(CommandHandler("start", common.start))
    application.add_handler(CommandHandler("help", common.help_command))
    application.add_handler(CommandHandler("estado", common.status_command))
    application.add_handler(CommandHandler("sincronizar", common.sync_command))
    application.add_handler(CommandHandler("invitar", users.invite_command))
    application.add_handler(CommandHandler("usuarios", users.users_command))
    application.add_handler(CommandHandler("misrecordatorios", recipient.my_reminders))
    application.add_handler(CommandHandler("notificaciones", recipient.notifications_command))
    application.add_handler(CommandHandler("salir", recipient.leave_command))
    application.add_handler(
        CallbackQueryHandler(users.on_user_callback, pattern=users.USER_PATTERN)
    )
    application.add_handler(
        CallbackQueryHandler(recipient.on_recipient_callback, pattern=recipient.RECIPIENT_PATTERN)
    )
    application.add_handler(CommandHandler("nuevo", events.new_command))
    application.add_handler(CommandHandler("pendientes", events.pending_command))
    application.add_handler(CommandHandler("eliminar", events.delete_command))
    application.add_handler(CommandHandler("borrartodo", events.wipe_command))
    application.add_handler(
        CallbackQueryHandler(reminders.on_who_callback, pattern=reminders.WHO_PATTERN)
    )
    application.add_handler(
        CallbackQueryHandler(events.on_event_callback, pattern=events.CALLBACK_PATTERN)
    )
    application.add_handler(
        CallbackQueryHandler(events.on_pick_callback, pattern=events.PICK_PATTERN)
    )
    application.add_handler(
        CallbackQueryHandler(reminders.on_rule_callback, pattern=reminders.RULE_PATTERN)
    )
    application.add_handler(
        CallbackQueryHandler(
            reminders.on_notification_callback, pattern=reminders.NOTIFICATION_PATTERN
        )
    )
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, events.on_text))
    application.add_error_handler(common.on_error)
    return application


def main() -> None:
    try:
        settings = get_settings()
    except ValidationError as exc:
        # No se imprime el valor de ninguna variable, solo cual falla.
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}"
            for err in exc.errors()
        )
        print(f"Configuracion invalida: {problems}", file=sys.stderr)
        raise SystemExit(2) from None

    configure_logging(
        settings.log_level,
        settings.log_json,
        secrets=[settings.telegram_bot_token.get_secret_value()],
    )
    log.info("starting", version=__version__)
    if settings.setup_mode:
        log.warning("setup_mode", hint="ADMIN_TELEGRAM_ID=0: enviar /start para ver el ID")

    ensure_sqlite_dir(settings.database_url)
    run_migrations(settings.database_url)
    engine = make_engine(settings.database_url)
    sessions = make_session_factory(engine)

    application = build_application(settings, sessions)
    # run_polling maneja SIGINT/SIGTERM y cierra ordenado.
    try:
        application.run_polling(
            allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY]
        )
    except InvalidToken:
        # El mensaje original de la libreria incluye el token: no se propaga.
        log.error("invalid_token", hint="Telegram rechazo TELEGRAM_BOT_TOKEN")
        raise SystemExit(2) from None
    finally:
        engine.dispose()
    log.info("stopped")


if __name__ == "__main__":
    main()
