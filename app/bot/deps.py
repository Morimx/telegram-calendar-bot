"""Dependencias compartidas por los handlers (viven en application.bot_data)."""

from dataclasses import dataclass

from sqlalchemy.orm import Session, sessionmaker
from telegram.ext import ContextTypes

from app.bot.ratelimit import RateLimiter
from app.config import Settings
from app.gcal.provider import CalendarProvider

DEPS_KEY = "deps"


@dataclass
class Deps:
    settings: Settings
    sessions: sessionmaker[Session]
    limiter: RateLimiter
    calendar: CalendarProvider


def get_deps(context: ContextTypes.DEFAULT_TYPE) -> Deps:
    return context.bot_data[DEPS_KEY]
