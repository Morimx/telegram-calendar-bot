"""Invitaciones: temporales, de un solo uso, identificadas por un token secreto.

El token viaja en el enlace https://t.me/<bot>?start=<token>. En la base solo
queda su hash SHA-256: quien lea la base no puede reconstruir enlaces validos.
"""

import hashlib
import re
import secrets
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import Invitation, Role, User, UserStatus
from app.users.service import normalize_alias

TTL = timedelta(hours=24)
# Telegram admite hasta 64 caracteres A-Z a-z 0-9 _ - en el parametro de /start.
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
ALIAS_RE = re.compile(r"^[^\W\d_][\w .'-]{0,31}$")
LIVE = (UserStatus.ACTIVE.value, UserStatus.PENDING.value)


class InvitationError(Exception):
    """El mensaje se le muestra a quien corresponda."""


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def clean_alias(alias: str) -> str:
    alias = " ".join(alias.split())
    if not ALIAS_RE.match(alias):
        raise InvitationError(
            "El nombre debe empezar con una letra y tener hasta 32 caracteres "
            "(letras, números, espacios)."
        )
    return alias


def _expire_old(session: Session, now: datetime) -> None:
    for inv in session.scalars(
        select(Invitation).where(Invitation.status == "pending", Invitation.expires_at <= now)
    ):
        inv.status = "expired"


def pending_invitations(session: Session, now: datetime) -> list[Invitation]:
    _expire_old(session, now)
    return list(
        session.scalars(
            select(Invitation).where(Invitation.status == "pending").order_by(Invitation.id)
        )
    )


def create_invitation(session: Session, alias: str, now: datetime) -> tuple[Invitation, str]:
    """Devuelve la invitacion y el token en claro (solo existe en este momento)."""
    alias = clean_alias(alias)
    norm = normalize_alias(alias)
    taken = session.scalar(
        select(User).where(User.alias_norm == norm, User.status.in_(LIVE))
    )
    if taken is not None:
        raise InvitationError(f"Ya hay un usuario llamado «{taken.alias}».")
    if any(inv.alias_norm == norm for inv in pending_invitations(session, now)):
        raise InvitationError(
            f"Ya hay una invitación pendiente para «{alias}». Anulala desde /usuarios."
        )
    token = secrets.token_urlsafe(24)  # 32 caracteres, 192 bits
    invitation = Invitation(
        token_hash=hash_token(token),
        alias=alias,
        alias_norm=norm,
        status="pending",
        expires_at=now + TTL,
    )
    session.add(invitation)
    session.flush()
    return invitation, token


def redeem_invitation(
    session: Session, token: str, tg_user_id: int, chat_id: int, name: str, now: datetime
) -> User:
    """Canjea el token. El usuario queda PENDIENTE hasta que el admin apruebe."""
    invalid = InvitationError(
        "La invitación no es válida o ya venció. Pedile una nueva al administrador."
    )
    if not TOKEN_RE.match(token or ""):
        raise invalid
    invitation = session.scalar(
        select(Invitation).where(Invitation.token_hash == hash_token(token))
    )
    if invitation is None or invitation.status != "pending":
        raise invalid
    if invitation.expires_at <= now:
        raise invalid  # queda marcada como vencida la proxima vez que se listen

    user = session.scalar(select(User).where(User.tg_user_id == tg_user_id))
    if user is not None and user.status in LIVE:
        raise InvitationError("Ya estás registrado.")  # no gasta la invitacion

    # Si alguien que ya no participa tenia ese nombre, se lo libera.
    holder = session.scalar(select(User).where(User.alias_norm == invitation.alias_norm))
    if holder is not None and holder is not user:
        if holder.status in LIVE:
            raise invalid
        holder.alias_norm = f"{holder.alias_norm}#{holder.id}"
        session.flush()

    if user is None:
        user = User(tg_user_id=tg_user_id, prefs={})
        session.add(user)
    user.tg_chat_id = chat_id
    user.name = name[:128]
    user.alias = invitation.alias
    user.alias_norm = invitation.alias_norm
    user.role = Role.RECIPIENT.value
    user.status = UserStatus.PENDING.value
    user.prefs = {}

    invitation.status = "used"
    invitation.used_at = now
    invitation.tg_user_id = tg_user_id
    session.flush()
    return user


def revoke_invitation(session: Session, invitation_id: int) -> Invitation | None:
    invitation = session.get(Invitation, invitation_id)
    if invitation is None or invitation.status != "pending":
        return None
    invitation.status = "revoked"
    return invitation
