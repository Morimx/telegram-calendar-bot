"""Doble de prueba del cliente de Google: guarda eventos en memoria y
registra cada llamada."""

from datetime import datetime
from typing import Any

import httplib2
from googleapiclient.errors import HttpError

CAL_ID = "recordatorios123@group.calendar.google.com"


def calendar_meta(**overrides: Any) -> dict[str, Any]:
    """Datos del calendario que Google incluye en cada respuesta de events.list."""
    meta = {
        "summary": "Recordatorios",
        "accessRole": "writer",
        "timeZone": "America/Argentina/Buenos_Aires",
    }
    meta.update(overrides)
    return meta


def http_error(status: int) -> HttpError:
    return HttpError(httplib2.Response({"status": str(status)}), b"{}")


class FakeRequest:
    def __init__(self, result: Any) -> None:
        self._result = result

    def execute(self, num_retries: int = 0) -> Any:
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


class FakeService:
    def __init__(self, meta: Any = None, pages: dict | None = None) -> None:
        # meta puede ser una excepcion para simular fallos de red.
        self.meta = meta if meta is not None else calendar_meta()
        # pageToken -> respuesta fija de events.list. Sin esto, lista el store.
        self.pages = pages
        self.store: dict[str, dict[str, Any]] = {}
        # Cambios pendientes de informar en la proxima sincronizacion incremental.
        self.changes: list[dict[str, Any]] = []
        self.token = "t0"
        # id de serie -> fechas concretas que devuelve events.instances
        self.series: dict[str, list[dict[str, Any]]] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def events(self) -> "FakeService":
        return self

    def writes(self) -> list[str]:
        return [name for name, _ in self.calls if name != "events.list" and name != "events.get"]

    # --- simulacion de cambios hechos desde Google Calendar ---

    def google_add(self, raw: dict[str, Any]) -> None:
        event = {"status": "confirmed", "etag": '"1"', **raw}
        self.store[event["id"]] = event
        self.changes.append(dict(event))

    def google_edit(self, event_id: str, **fields: Any) -> None:
        self.store[event_id].update(fields)
        self.changes.append(dict(self.store[event_id]))

    def google_delete(self, event_id: str) -> None:
        self.store.pop(event_id, None)
        self.changes.append({"id": event_id, "status": "cancelled"})

    def _sync(self, kwargs: dict[str, Any]) -> FakeRequest:
        """events.list en modo sincronizacion (singleEvents=False)."""
        token = kwargs.get("syncToken")
        if token is not None and token != self.token:
            return FakeRequest(http_error(410))  # token vencido o desconocido
        if token is None:
            items = [dict(e) for e in self.store.values()]  # completa: todo lo vigente
        else:
            items = list(self.changes)
        self.changes.clear()
        self.token = f"t{int(self.token[1:]) + 1}"
        return FakeRequest({**self.meta, "items": items, "nextSyncToken": self.token})

    def instances(self, **kwargs: Any) -> FakeRequest:
        self.calls.append(("events.instances", kwargs))
        if kwargs["eventId"] not in self.store:
            return FakeRequest(http_error(404))
        return FakeRequest({"items": [dict(i) for i in self.series.get(kwargs["eventId"], [])]})

    def list(self, **kwargs: Any) -> FakeRequest:
        self.calls.append(("events.list", kwargs))
        if isinstance(self.meta, Exception):
            return FakeRequest(self.meta)
        if kwargs.get("singleEvents") is False:
            return self._sync(kwargs)
        if self.pages is not None:
            page = self.pages[kwargs.get("pageToken")]
        else:
            page = {"items": [e for e in self.store.values() if self._in_range(e, kwargs)]}
        return FakeRequest({**self.meta, **page})

    @staticmethod
    def _in_range(event: dict[str, Any], kwargs: dict[str, Any]) -> bool:
        """Como Google: timeMin/timeMax filtran por el inicio del evento."""
        if "timeMin" not in kwargs:
            return True
        start = event["start"]
        moment = datetime.fromisoformat(start.get("dateTime") or start["date"] + "T00:00:00-03:00")
        low = datetime.fromisoformat(kwargs["timeMin"])
        high = datetime.fromisoformat(kwargs["timeMax"])
        return low <= moment < high

    def get(self, **kwargs: Any) -> FakeRequest:
        self.calls.append(("events.get", kwargs))
        event = self.store.get(kwargs["eventId"])
        return FakeRequest(dict(event) if event else http_error(404))

    def insert(self, **kwargs: Any) -> FakeRequest:
        self.calls.append(("events.insert", kwargs))
        body = kwargs["body"]
        if body["id"] in self.store:
            return FakeRequest(http_error(409))
        event = {
            **body,
            "status": "confirmed",
            "etag": '"1"',
            "htmlLink": f"https://calendar.google.com/event?eid={body['id']}",
        }
        self.store[body["id"]] = event
        return FakeRequest(dict(event))

    def patch(self, **kwargs: Any) -> FakeRequest:
        self.calls.append(("events.patch", kwargs))
        event = self.store.get(kwargs["eventId"])
        if event is None:
            return FakeRequest(http_error(404))
        for key, value in kwargs["body"].items():
            if isinstance(value, dict):  # start/end: None borra el campo
                value = {k: v for k, v in value.items() if v is not None}
            event[key] = value
        return FakeRequest(dict(event))

    def delete(self, **kwargs: Any) -> FakeRequest:
        self.calls.append(("events.delete", kwargs))
        if self.store.pop(kwargs["eventId"], None) is None:
            return FakeRequest(http_error(410))
        return FakeRequest("")
