"""Autenticacion con cuenta de servicio de Google.

La cuenta de servicio es una identidad propia del proyecto. Solo ve los
calendarios que se le comparten: el aislamiento lo impone Google, no solo el
codigo. La clave no vence y no hay pantalla de consentimiento.
"""

import json
from pathlib import Path
from typing import Any

from app.gcal.errors import CalendarAuthError, CalendarNotConfigured

# Unico permiso: leer y escribir eventos (de los calendarios compartidos).
SCOPES = ["https://www.googleapis.com/auth/calendar.events"]


def read_service_account_info(key_file: Path) -> dict[str, Any]:
    """Lee y valida el archivo de clave. Nunca incluye su contenido en errores."""
    if not key_file.is_file():
        raise CalendarNotConfigured(
            f"Falta la clave de la cuenta de servicio ({key_file})."
        )
    try:
        info = json.loads(key_file.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise CalendarAuthError("La clave de la cuenta de servicio está dañada.") from exc
    if not isinstance(info, dict) or info.get("type") != "service_account":
        raise CalendarAuthError(
            "El archivo no es una clave de cuenta de servicio. "
            "Si bajaste un cliente OAuth, no sirve: creá una cuenta de servicio."
        )
    if not info.get("client_email") or not info.get("private_key"):
        raise CalendarAuthError("A la clave de la cuenta de servicio le faltan datos.")
    return info


def service_account_email(key_file: Path) -> str:
    return read_service_account_info(key_file)["client_email"]


def load_credentials(key_file: Path):
    from google.oauth2 import service_account

    info = read_service_account_info(key_file)
    try:
        return service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
    except ValueError as exc:
        raise CalendarAuthError(
            "La clave de la cuenta de servicio no es válida."
        ) from exc
