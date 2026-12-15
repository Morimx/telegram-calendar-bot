"""Herramientas de configuracion de Google Calendar.

    python -m scripts.gcal email   Muestra el correo de la cuenta de servicio
                                   (con el que hay que compartir el calendario).
    python -m scripts.gcal check   Prueba de solo lectura sobre el calendario.

Ningun comando crea, modifica ni borra calendarios o eventos.
"""

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from google.auth.exceptions import GoogleAuthError
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from app.auth.google_service_account import load_credentials, service_account_email
from app.config import Settings, get_settings
from app.gcal.client import CalendarGateway
from app.gcal.errors import CalendarError


def cmd_email(settings: Settings) -> int:
    email = service_account_email(Path(settings.google_service_account_file))
    print("Compartí el calendario «Recordatorios» con este correo,")
    print("con permiso «Hacer cambios en eventos»:")
    print(f"  {email}")
    return 0


def cmd_check(settings: Settings) -> int:
    key_file = Path(settings.google_service_account_file)
    email = service_account_email(key_file)
    print(f"Cuenta de servicio: {email}")
    # Se valida el ID antes de tocar la red.
    CalendarGateway(None, settings.google_calendar_id, settings.tz)
    service = build(
        "calendar", "v3", credentials=load_credentials(key_file), cache_discovery=False
    )
    gateway = CalendarGateway(service, settings.google_calendar_id, settings.tz)
    try:
        info = gateway.verify()
    except HttpError as exc:
        status = exc.resp.status if exc.resp is not None else 0
        if status == 404:
            print("Error: Google no encuentra el calendario. Revisá que:")
            print("  1. GOOGLE_CALENDAR_ID esté bien copiado.")
            print(f"  2. El calendario esté compartido con {email}")
        elif status == 403:
            print("Error 403: falta habilitar Google Calendar API en el proyecto,")
            print("o el calendario no está compartido con la cuenta de servicio.")
        else:
            print(f"Error de Google (HTTP {status}). Probá de nuevo en un rato.")
        return 2
    print(f'Calendario: "{info.name}" (acceso {info.access_role})')
    if info.name != settings.google_calendar_name:
        print(f'AVISO: el nombre no es "{settings.google_calendar_name}".')
    now = datetime.now(timezone.utc)
    events = gateway.list_events(now, now + timedelta(days=7))
    print(f"Eventos en los próximos 7 días: {len(events)}")
    for event in events:
        local = event.start_utc.astimezone(settings.tz)
        when = f"{local:%d/%m}" if event.all_day else f"{local:%d/%m %H:%M}"
        print(f"  {when}  {event.title}")
    print("Solo lectura: no se escribió nada.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["email", "check"])
    args = parser.parse_args()
    settings = get_settings()
    try:
        return {"email": cmd_email, "check": cmd_check}[args.command](settings)
    except CalendarError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except GoogleAuthError as exc:
        print(f"Error de autenticación con Google ({type(exc).__name__}).", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
