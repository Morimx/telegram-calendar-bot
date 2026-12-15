"""Permisos. Se validan aca, en el backend, en cada handler y callback."""

import functools
from collections.abc import Awaitable, Callable

import structlog
from sqlalchemy.orm import Session
from telegram import Update
from telegram.ext import ContextTypes

from app.bot.deps import get_deps
from app.config import Settings
from app.database.models import Role, UserStatus
from app.database.session import session_scope
from app.services.audit import audit
from app.users.service import ensure_admin, get_by_tg_id

log = structlog.get_logger(__name__)

Handler = Callable[[Update, ContextTypes.DEFAULT_TYPE, Role], Awaitable[None]]


def resolve_role(session: Session, settings: Settings, tg_user_id: int) -> Role | None:
    """Admin: solo el ID del entorno, nunca una fila de la base.
    Destinatario o editor: fila activa con ese rol. Resto: None."""
    if not settings.setup_mode and tg_user_id == settings.admin_telegram_id:
        return Role.ADMIN
    user = get_by_tg_id(session, tg_user_id)
    if (
        user is not None
        and user.status == UserStatus.ACTIVE.value
        and user.role in (Role.RECIPIENT.value, Role.EDITOR.value)
    ):
        return Role(user.role)
    return None


# Quienes pueden crear, cambiar y eliminar eventos.
EVENT_ROLES = (Role.ADMIN, Role.EDITOR)


def acting_user_id(deps, update: Update) -> int:
    """ID interno de quien opera. Solo el ID del entorno crea o ajusta la fila
    de administrador; cualquier otro debe existir ya (lo valido el decorador)."""
    tg_user = update.effective_user
    with session_scope(deps.sessions) as session:
        if not deps.settings.setup_mode and tg_user.id == deps.settings.admin_telegram_id:
            return ensure_admin(
                session,
                tg_user_id=tg_user.id,
                chat_id=update.effective_chat.id,
                name=tg_user.full_name,
                alias=tg_user.first_name or "Admin",
            ).id
        return get_by_tg_id(session, tg_user.id).id


def is_private(update: Update) -> bool:
    chat = update.effective_chat
    return chat is not None and chat.type == "private"


def restricted(*roles: Role) -> Callable[[Handler], Callable]:
    """El handler solo corre si el usuario tiene uno de los roles.
    Los no autorizados no reciben respuesta (no se revela nada)."""

    def decorator(handler: Handler) -> Callable:
        @functools.wraps(handler)
        async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            tg_user = update.effective_user
            if tg_user is None or not is_private(update):
                return
            deps = get_deps(context)
            if not deps.limiter.allow(tg_user.id):
                log.warning("rate_limited", tg_user_id=tg_user.id)
                return
            with session_scope(deps.sessions) as session:
                role = resolve_role(session, deps.settings, tg_user.id)
                if role not in roles:
                    audit(
                        session,
                        action=handler.__name__,
                        result="denied",
                        tg_user_id=tg_user.id,
                    )
            if role not in roles:
                log.warning(
                    "access_denied", tg_user_id=tg_user.id, handler=handler.__name__
                )
                if update.callback_query is not None:
                    await update.callback_query.answer("No autorizado.", show_alert=True)
                return
            await handler(update, context, role)

        return wrapper

    return decorator
