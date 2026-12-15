"""Vigilante de la recepcion de Telegram.

El bot recibe mensajes con getUpdates (long polling, una consulta cada ~10 s).
Si esa consulta deja de responder, o si los mensajes recibidos quedan
trabados sin procesarse, el proceso sigue vivo (los avisos y la
sincronizacion andan) pero el bot no contesta. El control de salud de
systemd no lo ve, asi que el bot se cierra solo y systemd lo levanta de
nuevo (Restart=always).
"""

import asyncio
import os
import time

import structlog
from app.bot.network import TelegramRequest

log = structlog.get_logger(__name__)

CHECK_EVERY = 30  # segundos
STALL_LIMIT = 300  # sin consulta exitosa / sin procesar durante 5 min: reinicio
HARD_EXIT_AFTER = 30  # si el cierre ordenado se cuelga


class Pulse:
    """Marcas de tiempo (monotonic) de la ultima consulta y el ultimo mensaje procesado."""

    def __init__(self, now: float | None = None) -> None:
        start = time.monotonic() if now is None else now
        self.last_poll = start
        self.last_processed = start

    def poll_ok(self) -> None:
        self.last_poll = time.monotonic()

    def processed(self) -> None:
        self.last_processed = time.monotonic()

    def stalled(self, pending: int, now: float | None = None) -> str | None:
        """Motivo si hay que reiniciar, o None si todo anda."""
        now = time.monotonic() if now is None else now
        if now - self.last_poll > STALL_LIMIT:
            return "polling"
        # Hay mensajes en cola y hace rato que no se procesa ninguno.
        if pending > 0 and now - self.last_processed > STALL_LIMIT:
            return "processing"
        return None


class PulseRequest(TelegramRequest):
    """Request de getUpdates que avisa cada respuesta recibida."""

    def __init__(self, pulse: Pulse, **kwargs) -> None:
        super().__init__(**kwargs)
        self._pulse = pulse

    async def do_request(self, *args, **kwargs):
        result = await super().do_request(*args, **kwargs)
        self._pulse.poll_ok()  # cualquier respuesta de Telegram cuenta
        return result


async def run_watchdog(pulse: Pulse, queue: asyncio.Queue, stop) -> None:
    """Revisa cada CHECK_EVERY segundos; si algo se trabo, cierra el bot."""
    while True:
        await asyncio.sleep(CHECK_EVERY)
        reason = pulse.stalled(queue.qsize())
        if reason is None:
            continue
        log.error("telegram_stalled", reason=reason, pending=queue.qsize())
        loop = asyncio.get_running_loop()
        # Si el cierre ordenado tambien se cuelga, salida forzada.
        loop.call_later(HARD_EXIT_AFTER, os._exit, 1)
        stop()
        return
