from datetime import datetime, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.bot.permissions import resolve_role
from app.bot.ratelimit import RateLimiter
from app.config import Settings
from app.database.models import AuditLog, Role, User, UserStatus
from app.database.session import session_scope
from app.users.service import count_users, ensure_admin, normalize_alias
from tests.conftest import ADMIN_ID, make_settings


def add_user(session, tg_id: int, role: Role, status: UserStatus, alias: str) -> User:
    user = User(
        tg_user_id=tg_id,
        tg_chat_id=tg_id,
        name=alias,
        alias=alias,
        alias_norm=normalize_alias(alias),
        role=role.value,
        status=status.value,
        prefs={},
    )
    session.add(user)
    session.flush()
    return user


def test_normalize_alias():
    assert normalize_alias("  León ") == "leon"
    assert normalize_alias("PEDRO") == "pedro"


def test_ensure_admin_is_idempotent(sessions):
    with session_scope(sessions) as s:
        ensure_admin(s, ADMIN_ID, 500, "Ana Test", "Ana")
    with session_scope(sessions) as s:
        user = ensure_admin(s, ADMIN_ID, 501, "Ana Nueva", "Ana")
        assert count_users(s) == 1
        assert user.tg_chat_id == 501
        assert user.role == Role.ADMIN.value


def test_dates_come_back_as_utc(sessions):
    with session_scope(sessions) as s:
        ensure_admin(s, ADMIN_ID, 500, "Ana", "Ana")
    with session_scope(sessions) as s:
        user = s.scalar(select(User))
        assert user.created_at.tzinfo is not None
        assert user.created_at.utcoffset().total_seconds() == 0


def test_naive_dates_are_rejected(sessions):
    with pytest.raises(Exception):
        with session_scope(sessions) as s:
            s.add(AuditLog(action="x", result="ok", created_at=datetime(2026, 1, 1)))


def test_resolve_role(sessions, settings):
    with session_scope(sessions) as s:
        add_user(s, 222, Role.RECIPIENT, UserStatus.ACTIVE, "Juan")
        add_user(s, 333, Role.RECIPIENT, UserStatus.DISABLED, "Pedro")
        add_user(s, 444, Role.RECIPIENT, UserStatus.PENDING, "Marta")
        # Fila con rol admin pero ID distinto al del entorno: no debe dar permisos.
        add_user(s, 555, Role.ADMIN, UserStatus.ACTIVE, "Impostor")

        assert resolve_role(s, settings, ADMIN_ID) is Role.ADMIN
        assert resolve_role(s, settings, 222) is Role.RECIPIENT
        assert resolve_role(s, settings, 333) is None
        assert resolve_role(s, settings, 444) is None
        assert resolve_role(s, settings, 555) is None
        assert resolve_role(s, settings, 999) is None


def test_setup_mode_has_no_admin(sessions, db_url):
    settings = make_settings(db_url, admin_id=0)
    assert settings.setup_mode
    with session_scope(sessions) as s:
        assert resolve_role(s, settings, 0) is None
        assert resolve_role(s, settings, ADMIN_ID) is None


def test_settings_validation():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, telegram_bot_token="  ")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, telegram_bot_token="1:x", timezone="Marte/Olimpo")


def test_token_is_not_printed(settings):
    assert "123456:TEST" not in repr(settings)
    assert "123456:TEST" not in str(settings.telegram_bot_token)


def test_rate_limiter_window():
    now = [0.0]
    limiter = RateLimiter(2, window_seconds=60, clock=lambda: now[0])
    assert limiter.allow(1) and limiter.allow(1)
    assert not limiter.allow(1)
    assert limiter.allow(2)  # otro usuario no se ve afectado
    now[0] = 61.0
    assert limiter.allow(1)


def test_utc_helper_is_aware():
    from app.database.models import utcnow

    assert utcnow().tzinfo is timezone.utc
