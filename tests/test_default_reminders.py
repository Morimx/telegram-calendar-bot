"""Avisos por defecto (DEFAULT_REMINDERS): 1 dia antes y en el momento."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.bot.handlers import events as handlers
from app.config import Settings
from app.database.models import ReminderRule, ScheduledNotification, NotificationStatus as St
from app.database.session import session_scope
from app.gcal.sync import run_sync
from app.users.service import ensure_admin
from tests.conftest import ADMIN_ID, make_context, make_provider, make_update, reply_of
from tests.fakes import FakeService

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
H, D = 3600, 86400


@pytest.fixture
def service():
    return FakeService()


@pytest.fixture
def ctx(settings, sessions, service):
    real = settings.model_copy(update={"default_reminders": "1 día, en el momento"})
    context = make_context(real, sessions, calendar=make_provider(real, service))
    with session_scope(sessions) as s:
        ensure_admin(s, ADMIN_ID, ADMIN_ID, "Ana Test", "Ana")
    return context


def offsets(sessions) -> list[int]:
    with session_scope(sessions) as s:
        return sorted(r.offset_seconds for r in s.scalars(select(ReminderRule)))


def pending(sessions) -> int:
    with session_scope(sessions) as s:
        return len(list(s.scalars(
            select(ScheduledNotification).where(ScheduledNotification.status == St.PENDING)
        )))


def test_default_value_and_parsing():
    s = Settings(_env_file=None, telegram_bot_token="1:x")
    assert s.default_reminders == "1 día, en el momento" and s.default_offsets == [D, 0]
    custom = Settings(_env_file=None, telegram_bot_token="1:x", default_reminders="2 días, 1 hora, 1 hora")
    assert custom.default_offsets == [2 * D, H]
    assert Settings(_env_file=None, telegram_bot_token="1:x", default_reminders="").default_offsets == []
    with pytest.raises(ValidationError):
        Settings(_env_file=None, telegram_bot_token="1:x", default_reminders="un rato")


async def test_natural_language_gets_one_day_before(ctx, sessions):
    update = make_update(ADMIN_ID, text="Recordame el 25/11/2099 a las 15 renovar el certificado")
    await handlers.on_text(update, ctx)
    assert "• Vos: 1 día antes, en el momento del evento" in reply_of(update)
    assert offsets(sessions) == [0, D] and pending(sessions) == 2


async def test_command_gets_one_day_before(ctx, sessions):
    ctx.args = "25/11/2099 15:00 Renovar SSL".split()
    update = make_update(ADMIN_ID)
    await handlers.new_command(update, ctx)
    assert "Avisos: 1 día antes, en el momento del evento." in reply_of(update)
    assert offsets(sessions) == [0, D]


async def test_all_day_event_reminds_the_day_before_at_nine(ctx, sessions):
    update = make_update(ADMIN_ID, text="El 25/11/2099 vence la licencia")
    await handlers.on_text(update, ctx)
    assert "1 día antes, ese día a las 09:00" in reply_of(update)
    with session_scope(sessions) as s:
        times = sorted(n.scheduled_utc.astimezone(TZ) for n in s.scalars(select(ScheduledNotification)))
    assert [t.strftime("%d/%m %H:%M") for t in times] == ["24/11 09:00", "25/11 09:00"]


async def test_soon_event_skips_the_day_before(ctx, sessions):
    update = make_update(ADMIN_ID, text="Recordame en 2 horas sacar la ropa")
    await handlers.on_text(update, ctx)
    assert "• Vos: en el momento del evento" in reply_of(update)
    assert offsets(sessions) == [0]  # el de 1 dia ya quedaria en el pasado


async def test_explicit_notices_add_to_the_defaults(ctx, sessions):
    update = make_update(ADMIN_ID, text="Recordame el 25/11/2099 a las 15 pagar, avisame 1 hora antes")
    await handlers.on_text(update, ctx)
    assert offsets(sessions) == [0, H, D]


async def test_event_created_in_google_gets_the_defaults(ctx, sessions, service):
    service.google_add({
        "id": "g1", "summary": "Hecho en Google",
        "start": {"dateTime": "2099-11-25T15:00:00-03:00"},
        "end": {"dateTime": "2099-11-25T16:00:00-03:00"},
    })
    await run_sync(ctx.bot_data["deps"], datetime.now(TZ))
    assert offsets(sessions) == [0, D]
