"""Errores de calendario. El mensaje es apto para mostrar al administrador."""


class CalendarError(Exception):
    pass


class CalendarNotConfigured(CalendarError):
    """Falta el calendarId o el archivo de token."""


class CalendarAuthError(CalendarError):
    """Token invalido, vencido o con permisos distintos: hay que autorizar de nuevo."""


class CalendarNotAllowed(CalendarError):
    """Se intento usar un calendario que no es el autorizado."""


class CalendarUnavailable(CalendarError):
    """Error temporal de red o de Google."""


class EventNotFound(CalendarError):
    """El evento no existe o fue eliminado."""


class SyncTokenInvalid(CalendarError):
    """Google descarto el token de sincronizacion: hay que traer todo de nuevo."""
