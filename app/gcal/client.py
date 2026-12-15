"""Unico punto de acceso a Google Calendar.

Regla de aislamiento: ningun metodo recibe un calendarId. Todos usan el que se
fijo al construir el gateway, asi que el resto de la aplicacion no puede
apuntar a otro calendario ni por error.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from googleapiclient.errors import HttpError

from app.gcal.errors import (
    CalendarNotAllowed,
    CalendarNotConfigured,
    EventNotFound,
    SyncTokenInvalid,
)
from app.gcal.events import EventView, parse_event

WRITE_ROLES = {"owner", "writer"}
SECONDARY_SUFFIX = "@group.calendar.google.com"
RETRIES = 3  # reintentos con backoff de la libreria ante 429 y 5xx


@dataclass(frozen=True)
class CalendarInfo:
    calendar_id: str
    name: str
    access_role: str
    timezone: str | None


class CalendarGateway:
    def __init__(self, service: Any, calendar_id: str, tz: ZoneInfo) -> None:
        calendar_id = (calendar_id or "").strip()
        if not calendar_id:
            raise CalendarNotConfigured("Falta GOOGLE_CALENDAR_ID en la configuración.")
        # Los calendarios secundarios siempre tienen este sufijo. El principal
        # usa "primary" o el correo de la cuenta: ambos quedan afuera.
        if not calendar_id.lower().endswith(SECONDARY_SUFFIX):
            raise CalendarNotAllowed(
                "GOOGLE_CALENDAR_ID no es un calendario secundario. "
                f"El ID correcto termina en {SECONDARY_SUFFIX}"
            )
        self._service = service
        self._calendar_id = calendar_id
        self._tz = tz

    @property
    def calendar_id(self) -> str:
        return self._calendar_id

    def verify(self) -> CalendarInfo:
        """Comprueba que el calendario esta compartido y que se puede escribir.
        Usa events.list porque su respuesta trae nombre y nivel de acceso,
        sin pedir permisos extra."""
        response = (
            self._service.events()
            .list(calendarId=self._calendar_id, maxResults=1)
            .execute(num_retries=RETRIES)
        )
        role = response.get("accessRole", "")
        if role not in WRITE_ROLES:
            raise CalendarNotAllowed(
                "El calendario está compartido solo para lectura. "
                "Compartilo con permiso «Hacer cambios en eventos»."
            )
        return CalendarInfo(
            calendar_id=self._calendar_id,
            name=response.get("summary") or "",
            access_role=role,
            timezone=response.get("timeZone"),
        )

    def list_events(self, start: datetime, end: datetime) -> list[EventView]:
        """Eventos entre dos instantes, con las recurrencias ya expandidas."""
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("list_events necesita fechas con zona horaria")
        events: list[EventView] = []
        page_token: str | None = None
        while True:
            response = (
                self._service.events()
                .list(
                    calendarId=self._calendar_id,
                    timeMin=start.isoformat(),
                    timeMax=end.isoformat(),
                    singleEvents=True,
                    orderBy="startTime",
                    maxResults=250,
                    pageToken=page_token,
                )
                .execute(num_retries=RETRIES)
            )
            for raw in response.get("items", []):
                if raw.get("status") == "cancelled":
                    continue
                events.append(parse_event(raw, self._tz))
            page_token = response.get("nextPageToken")
            if not page_token:
                return events

    # --- escritura ---

    def _when(self, moment: datetime, all_day: bool) -> dict[str, Any]:
        """Formato de fecha de Google. Los None borran el campo opuesto en un patch
        (pasar de dia completo a con hora, o al reves)."""
        if moment.tzinfo is None:
            raise ValueError("Se necesitan fechas con zona horaria")
        local = moment.astimezone(self._tz)
        if all_day:
            return {"date": local.date().isoformat(), "dateTime": None, "timeZone": None}
        return {"dateTime": local.isoformat(), "timeZone": self._tz.key, "date": None}

    def _execute_event(self, request: Any) -> Any:
        try:
            return request.execute(num_retries=RETRIES)
        except HttpError as exc:
            status = exc.resp.status if exc.resp is not None else 0
            if status in (404, 410):
                raise EventNotFound("Ese evento ya no existe en el calendario.") from exc
            raise

    def get_event(self, event_id: str) -> EventView:
        raw = self._execute_event(
            self._service.events().get(calendarId=self._calendar_id, eventId=event_id)
        )
        if raw.get("status") == "cancelled":
            raise EventNotFound("Ese evento fue eliminado.")
        return parse_event(raw, self._tz)

    def insert_event(
        self,
        event_id: str,
        title: str,
        start: datetime,
        end: datetime,
        all_day: bool,
        description: str | None = None,
        rrule: str | None = None,
    ) -> EventView:
        """Crea un evento. El ID lo genera el bot: si la llamada se repite por un
        reintento, Google responde 409 y no se duplica."""
        body: dict[str, Any] = {
            "id": event_id,
            "summary": title,
            "start": {k: v for k, v in self._when(start, all_day).items() if v is not None},
            "end": {k: v for k, v in self._when(end, all_day).items() if v is not None},
        }
        if description:
            body["description"] = description
        if rrule:
            body["recurrence"] = [rrule]  # Google expande las repeticiones
        try:
            raw = (
                self._service.events()
                .insert(calendarId=self._calendar_id, body=body)
                .execute(num_retries=RETRIES)
            )
        except HttpError as exc:
            if exc.resp is not None and exc.resp.status == 409:
                return self.get_event(event_id)
            raise
        return parse_event(raw, self._tz)

    def patch_event(
        self,
        event_id: str,
        *,
        title: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        all_day: bool = False,
    ) -> EventView:
        body: dict[str, Any] = {}
        if title is not None:
            body["summary"] = title
        if start is not None and end is not None:
            body["start"] = self._when(start, all_day)
            body["end"] = self._when(end, all_day)
        if not body:
            raise ValueError("patch_event sin cambios")
        raw = self._execute_event(
            self._service.events().patch(
                calendarId=self._calendar_id, eventId=event_id, body=body
            )
        )
        return parse_event(raw, self._tz)

    def delete_event(self, event_id: str) -> None:
        self._execute_event(
            self._service.events().delete(calendarId=self._calendar_id, eventId=event_id)
        )

    # --- sincronizacion ---

    def parse(self, raw: dict[str, Any]) -> EventView:
        return parse_event(raw, self._tz)

    def sync_events(self, sync_token: str | None) -> tuple[list[dict[str, Any]], str | None]:
        """Cambios desde la ultima sincronizacion (o todo, si no hay token).

        Devuelve los eventos en crudo, incluidos los eliminados (status
        'cancelled', que pueden venir sin fechas), y el token para la proxima.
        Trae series y excepciones, no cada repeticion.
        """
        items: list[dict[str, Any]] = []
        page_token: str | None = None
        while True:
            params: dict[str, Any] = {
                "calendarId": self._calendar_id,
                "singleEvents": False,
                "showDeleted": True,
                "maxResults": 250,
                "pageToken": page_token,
            }
            if sync_token:
                params["syncToken"] = sync_token
            try:
                response = self._service.events().list(**params).execute(num_retries=RETRIES)
            except HttpError as exc:
                if exc.resp is not None and exc.resp.status == 410:
                    raise SyncTokenInvalid("El token de sincronización venció.") from exc
                raise
            items.extend(response.get("items", []))
            page_token = response.get("nextPageToken")
            if not page_token:
                return items, response.get("nextSyncToken")

    def list_instances(self, event_id: str, start: datetime, end: datetime) -> list[EventView]:
        """Fechas concretas de un evento que se repite, dentro de una ventana.
        Ya refleja las excepciones (fechas movidas o borradas)."""
        views: list[EventView] = []
        page_token: str | None = None
        while True:
            response = self._execute_event(
                self._service.events().instances(
                    calendarId=self._calendar_id,
                    eventId=event_id,
                    timeMin=start.isoformat(),
                    timeMax=end.isoformat(),
                    showDeleted=False,
                    maxResults=250,
                    pageToken=page_token,
                )
            )
            for raw in response.get("items", []):
                if raw.get("status") != "cancelled":
                    views.append(parse_event(raw, self._tz))
            page_token = response.get("nextPageToken")
            if not page_token:
                return views

    def list_all_raw(self) -> list[dict[str, Any]]:
        """Todos los eventos vigentes del calendario: sueltos y series (no cada
        repeticion). En crudo, para poder guardar una copia antes de borrar."""
        items: list[dict[str, Any]] = []
        page_token: str | None = None
        while True:
            response = (
                self._service.events()
                .list(
                    calendarId=self._calendar_id,
                    singleEvents=False,
                    showDeleted=False,
                    maxResults=250,
                    pageToken=page_token,
                )
                .execute(num_retries=RETRIES)
            )
            items.extend(
                raw
                for raw in response.get("items", [])
                if raw.get("status") != "cancelled" and not raw.get("recurringEventId")
            )
            page_token = response.get("nextPageToken")
            if not page_token:
                return items
