"""Vigilante: si Telegram deja de entregar mensajes, el bot se cierra solo."""

import asyncio

from app.bot import watchdog
from app.bot.watchdog import STALL_LIMIT, Pulse


def test_healthy_when_polls_keep_arriving():
    pulse = Pulse(now=0)
    pulse.last_poll = STALL_LIMIT - 1
    assert pulse.stalled(pending=0, now=STALL_LIMIT) is None


def test_no_poll_for_too_long_is_stalled():
    pulse = Pulse(now=0)
    assert pulse.stalled(pending=0, now=STALL_LIMIT + 1) == "polling"


def test_queue_stuck_is_stalled_but_idle_is_fine():
    pulse = Pulse(now=0)
    pulse.last_poll = STALL_LIMIT + 1  # la consulta anda
    assert pulse.stalled(pending=0, now=STALL_LIMIT + 1) is None  # nadie escribio: normal
    assert pulse.stalled(pending=2, now=STALL_LIMIT + 1) == "processing"


async def test_watchdog_stops_the_bot(monkeypatch):
    monkeypatch.setattr(watchdog, "CHECK_EVERY", 0)
    monkeypatch.setattr(watchdog, "HARD_EXIT_AFTER", 3600)
    pulse = Pulse(now=-STALL_LIMIT * 2)  # vieja: ya trabado
    stopped = []
    await asyncio.wait_for(watchdog.run_watchdog(pulse, asyncio.Queue(), lambda: stopped.append(1)), 2)
    assert stopped == [1]
