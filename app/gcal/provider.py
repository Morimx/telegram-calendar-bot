"""Puente entre el bot (asyncio) y el cliente de Google (bloqueante).

- Crea el gateway la primera vez que se usa: el bot arranca aunque Google no
  este configurado.
- Corre cada llamada en un hilo y de a una (el cliente no es seguro entre hilos).
- Traduce los errores de Google a CalendarError.
"""

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

import structlog
from google.auth.exceptions import RefreshError, TransportError
from googleapiclient.errors import HttpError

from app.config import Settings
from app.gcal.client import CalendarGateway
from app.gcal.errors import (
    CalendarAuthError,
    CalendarError,
    CalendarNotAllowed,
    CalendarUnavailable,
    EventNotFound,
    SyncTokenInvalid,
)

log = structlog.get_logger(__name__)
T = TypeVar("T")


def build_gateway(settings: Settings) -> CalendarGateway:
    from googleapiclient.discovery import build

    from app.auth.google_service_account import load_credentials

    # Se valida el ID antes de tocar la clave o la red.
    probe = CalendarGateway(None, settings.google_calendar_id, settings.tz)
    creds = load_credentials(Path(settings.google_service_account_file))
    service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    return CalendarGateway(service, probe.calendar_id, settings.tz)


class CalendarProvider:
    def __init__(
        self,
        settings: Settings,
        factory: Callable[[Settings], CalendarGateway] = build_gateway,
    ) -> None:
        self._settings = settings
        self._factory = factory
        self._gateway: CalendarGateway | None = None
        self._lock = asyncio.Lock()

    async def run(self, fn: Callable[[CalendarGateway], T]) -> T:
        async with self._lock:
            return await asyncio.to_thread(self._call, fn)

    def _call(self, fn: Callable[[CalendarGateway], T]) -> T:
        try:
            if self._gateway is None:
                gateway = self._factory(self._settings)
                gateway.verify()
                self._gateway = gateway
            return fn(self._gateway)
        except (EventNotFound, SyncTokenInvalid):
            raise  # el calendario esta bien: no hay que rearmar el cliente
        except CalendarError:
            self._gateway = None
            raise
        except RefreshError as exc:
            self._gateway = None  # permite reautorizar sin reiniciar el bot
            log.error("google_auth_error", error=type(exc).__name__)
            raise CalendarAuthError(
                "Google rechazó la clave de la cuenta de servicio. "
                "Puede estar borrada o deshabilitada."
            ) from exc
        except HttpError as exc:
            status = exc.resp.status if exc.resp is not None else 0
            log.error("google_http_error", status=status)
            if status == 401:
                self._gateway = None
                raise CalendarAuthError("Google rechazó las credenciales.") from exc
            if status in (403, 404):
                self._gateway = None
                raise CalendarNotAllowed(
                    "El calendario no existe o no está compartido con la cuenta "
                    "de servicio (o falta habilitar Calendar API)."
                ) from exc
            raise CalendarUnavailable(
                "Google Calendar no responde. Probá de nuevo en un rato."
            ) from exc
        except (TransportError, OSError) as exc:
            log.error("google_network_error", error=type(exc).__name__)
            raise CalendarUnavailable(
                "No hay conexión con Google Calendar."
            ) from exc
