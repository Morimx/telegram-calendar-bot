from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.bot.deps import DEPS_KEY, Deps
from app.bot.ratelimit import RateLimiter
from app.config import Settings
from app.database.migrate import run_migrations
from app.database.session import make_engine, make_session_factory
from app.gcal.client import CalendarGateway
from app.gcal.provider import CalendarProvider
from tests.fakes import CAL_ID, FakeService

ADMIN_ID = 111


def make_settings(db_url: str, admin_id: int = ADMIN_ID) -> Settings:
    return Settings(
        _env_file=None,
        telegram_bot_token="123456:TEST",
        admin_telegram_id=admin_id,
        database_url=db_url,
        google_calendar_id=CAL_ID,
        default_reminders="en el momento",
        log_json=False,
    )


@pytest.fixture
def db_url(tmp_path) -> str:
    return f"sqlite:///{(tmp_path / 'test.db').as_posix()}"


@pytest.fixture
def sessions(db_url):
    # Usa las migraciones reales: asi tambien se prueban.
    run_migrations(db_url)
    engine = make_engine(db_url)
    yield make_session_factory(engine)
    engine.dispose()


@pytest.fixture
def settings(db_url) -> Settings:
    return make_settings(db_url)


def make_provider(settings: Settings, service=None, factory=None) -> CalendarProvider:
    service = service or FakeService()
    factory = factory or (
        lambda s: CalendarGateway(service, s.google_calendar_id, s.tz)
    )
    return CalendarProvider(settings, factory=factory)


def make_context(
    settings: Settings, sessions, limit: int = 100, calendar=None
) -> SimpleNamespace:
    deps = Deps(
        settings=settings,
        sessions=sessions,
        limiter=RateLimiter(limit),
        calendar=calendar or make_provider(settings),
    )
    bot = SimpleNamespace(
        username="testbot", send_message=AsyncMock(), set_my_commands=AsyncMock(),
        delete_message=AsyncMock(),
    )
    return SimpleNamespace(bot_data={DEPS_KEY: deps}, args=[], bot=bot)


@pytest.fixture
def context(settings, sessions) -> SimpleNamespace:
    return make_context(settings, sessions)


def make_update(
    user_id: int, text: str = "", chat_type: str = "private", first_name: str = "Ana"
) -> SimpleNamespace:
    return SimpleNamespace(
        effective_user=SimpleNamespace(
            id=user_id, first_name=first_name, full_name=f"{first_name} Test"
        ),
        effective_chat=SimpleNamespace(id=user_id, type=chat_type),
        effective_message=SimpleNamespace(text=text, reply_text=AsyncMock()),
        callback_query=None,
    )


def make_callback(user_id: int, data: str) -> SimpleNamespace:
    update = make_update(user_id)
    update.callback_query = SimpleNamespace(
        data=data,
        answer=AsyncMock(),
        edit_message_text=AsyncMock(),
        edit_message_reply_markup=AsyncMock(),
    )
    return update


def edited_text(update: SimpleNamespace) -> str:
    update.callback_query.edit_message_text.assert_awaited_once()
    return update.callback_query.edit_message_text.await_args.args[0]


def reply_of(update: SimpleNamespace) -> str:
    update.effective_message.reply_text.assert_awaited_once()
    return update.effective_message.reply_text.await_args.args[0]
