"""Operaciones sobre usuarios."""

import unicodedata

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database.models import Role, User, UserStatus


def normalize_alias(alias: str) -> str:
    """'  León ' -> 'leon'. Sirve para buscar sin importar tildes ni mayusculas."""
    text = unicodedata.normalize("NFKD", alias.strip().casefold())
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def get_by_tg_id(session: Session, tg_user_id: int) -> User | None:
    return session.scalar(select(User).where(User.tg_user_id == tg_user_id))


def count_users(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(User)) or 0


def ensure_admin(
    session: Session, tg_user_id: int, chat_id: int, name: str, alias: str
) -> User:
    """Crea o actualiza la fila del administrador. Se puede llamar muchas veces."""
    user = get_by_tg_id(session, tg_user_id)
    if user is None:
        user = User(
            tg_user_id=tg_user_id,
            tg_chat_id=chat_id,
            name=name,
            alias=alias,
            alias_norm=normalize_alias(alias),
            role=Role.ADMIN.value,
            status=UserStatus.ACTIVE.value,
            prefs={},
        )
        session.add(user)
    else:
        user.tg_chat_id = chat_id
        user.name = name
        user.role = Role.ADMIN.value
        user.status = UserStatus.ACTIVE.value
    session.flush()
    return user


def find_by_alias(session: Session, alias: str) -> User | None:
    """Busca un usuario ACTIVO por alias (sin importar tildes ni mayusculas)."""
    return session.scalar(
        select(User).where(
            User.alias_norm == normalize_alias(alias),
            User.status == UserStatus.ACTIVE.value,
        )
    )


def list_recipients(session: Session) -> list[User]:
    return list(
        session.scalars(
            select(User)
            .where(User.role.in_((Role.RECIPIENT.value, Role.EDITOR.value)))
            .order_by(User.alias_norm)
        )
    )


def active_users(session: Session) -> list[User]:
    """Todos los que pueden recibir avisos: administrador y destinatarios activos."""
    return list(
        session.scalars(
            select(User).where(User.status == UserStatus.ACTIVE.value).order_by(User.id)
        )
    )


def set_status(session: Session, user: User, status: UserStatus) -> None:
    """Cambia el estado. Si deja de estar activo, se apagan sus reglas y avisos."""
    from app.reminders.rules import disable_all_for_user

    user.status = status.value
    if status is not UserStatus.ACTIVE:
        disable_all_for_user(session, user.id)
