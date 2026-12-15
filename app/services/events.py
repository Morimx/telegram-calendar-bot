"""Servicio de eventos: el unico lugar que ejecuta cambios.

Orden fijo: validar -> Google Calendar -> espejo en SQLite -> auditoria.
Si Google falla, no se guarda nada local.
"""

import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from datetime import date, datetime, time, timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bot.deps import Deps
from app.database.models import CalendarEvent, utcnow
from app.database.session import session_scope
from app.gcal.errors import CalendarError, EventNotFound
from app.gcal.events import EventView
from app.reminders import rules
from app.services.audit import audit

log = structlog.get_logger(__name__)

DEFAULT_DURATION = timedelta(minutes=30)
MAX_TITLE = 200


class EventInputError(ValueError):
    """Dato invalido. El mensaje se le muestra al usuario."""


def clean_title(title: str) -> str:
    title = " ".join(title.split())
    if not title:
        raise EventInputError("Falta el título del recordatorio.")
    if len(title) > MAX_TITLE:
        raise EventInputError(f"El título es muy largo (máximo {MAX_TITLE} caracteres).")
    return title


def _bounds(deps: Deps, day: date, at: time | None) -> tuple[datetime, datetime, bool]:
    """Inicio y fin con zona. Rechaza fechas pasadas."""
    tz = deps.settings.tz
    now = datetime.now(tz)
    if at is None:
        if day < now.date():
            raise EventInputError("Esa fecha ya pasó.")
        start = datetime.combine(day, time.min, tzinfo=tz)
        return start, start + timedelta(days=1), True
    start = datetime.combine(day, at, tzinfo=tz)
    if start <= now:
        raise EventInputError("Esa fecha y hora ya pasó.")
    return start, start + DEFAULT_DURATION, False


def upsert_mirror(session: Session, calendar_id: str, view: EventView) -> CalendarEvent:
    row = session.scalar(
        select(CalendarEvent).where(
            CalendarEvent.calendar_id == calendar_id,
            CalendarEvent.google_event_id == view.google_event_id,
        )
    )
    if row is None:
        row = CalendarEvent(calendar_id=calendar_id, google_event_id=view.google_event_id)
        session.add(row)
    if view.recurring_event_id:
        row.kind = "instance"
    else:
        row.kind = "series" if view.rrule else "single"
    row.rrule = view.rrule
    row.start_utc = view.start_utc
    row.end_utc = view.end_utc
    row.all_day = view.all_day
    row.title = view.title[:500]
    row.description = view.description
    row.status = view.status
    row.etag = view.etag
    row.html_link = view.html_link
    row.synced_at = utcnow()
    session.flush()
    return row


def mirror(session: Session, deps: Deps, view: EventView) -> CalendarEvent:
    """Refresca el espejo y reprograma los avisos si el evento cambio."""
    row = upsert_mirror(session, deps.settings.google_calendar_id, view)
    rules.sync_event_notifications(session, row, deps.settings, utcnow())
    return row


def load_row(deps: Deps, event_id: int) -> CalendarEvent:
    """Busca el evento por ID interno. Solo acepta los del calendario autorizado."""
    with session_scope(deps.sessions) as session:
        row = session.get(CalendarEvent, event_id)
        if (
            row is None
            or row.calendar_id != deps.settings.google_calendar_id
            or row.status == "cancelled"
        ):
            raise EventNotFound("Ese evento ya no existe en el calendario.")
        return row


def _mark_cancelled(deps: Deps, event_id: int) -> None:
    with session_scope(deps.sessions) as session:
        row = session.get(CalendarEvent, event_id)
        if row is not None:
            row.status = "cancelled"
            row.synced_at = utcnow()
            rules.cancel_event_notifications(session, event_id)


def _save(deps: Deps, view: EventView, action: str, tg_user_id: int) -> int:
    with session_scope(deps.sessions) as session:
        row = mirror(session, deps, view)
        audit(session, action=action, result="ok", tg_user_id=tg_user_id, event_id=row.id)
        return row.id


async def create_event(
    deps: Deps,
    tg_user_id: int,
    title: str,
    day: date,
    at: time | None,
    owner_user_id: int | None = None,
    rrule: str | None = None,
) -> tuple[int, EventView]:
    """Crea el evento. Si se indica el dueno, le deja los avisos por defecto
    (DEFAULT_REMINDERS: 1 dia antes y en el momento, salvo cambio)."""
    title = clean_title(title)
    start, end, all_day = _bounds(deps, day, at)
    google_id = uuid.uuid4().hex  # ID propio: reintentar no duplica
    view = await deps.calendar.run(
        lambda gw: gw.insert_event(google_id, title, start, end, all_day, rrule=rrule)
    )
    event_id = _save(deps, view, "event_create", tg_user_id)
    if owner_user_id is not None:
        with session_scope(deps.sessions) as session:
            row = session.get(CalendarEvent, event_id)
            rules.apply_defaults(session, row, owner_user_id, deps.settings, utcnow())
    if rrule:
        # Evento que se repite: se traen ya sus proximas fechas, cada una con su aviso.
        from app.gcal.sync import expand_series

        try:
            await expand_series(deps, view.google_event_id, utcnow())
        except CalendarError:
            log.warning("series_expand_deferred")  # lo hara la proxima sincronizacion
    log.info("event_created", event_id=event_id)
    return event_id, view


async def list_events(
    deps: Deps, start: datetime, end: datetime
) -> list[tuple[int, EventView]]:
    """Lee de Google y refresca el espejo. Devuelve (ID interno, evento)."""
    views = await deps.calendar.run(lambda gw: gw.list_events(start, end))
    with session_scope(deps.sessions) as session:
        return [
            (mirror(session, deps, view).id, view)
            for view in views
        ]


async def fetch_event(deps: Deps, event_id: int) -> EventView:
    """Trae el estado actual desde Google (no confia en el espejo)."""
    row = load_row(deps, event_id)
    try:
        view = await deps.calendar.run(lambda gw: gw.get_event(row.google_event_id))
    except EventNotFound:
        _mark_cancelled(deps, event_id)
        raise
    with session_scope(deps.sessions) as session:
        mirror(session, deps, view)
    return view


async def reschedule_event(
    deps: Deps, tg_user_id: int, event_id: int, day: date, at: time | None
) -> EventView:
    current = await fetch_event(deps, event_id)
    start, end, all_day = _bounds(deps, day, at)
    if not all_day and not current.all_day:
        end = start + (current.end_utc - current.start_utc)  # conserva la duracion
    view = await _patch(deps, event_id, current, start=start, end=end, all_day=all_day)
    _save(deps, view, "event_reschedule", tg_user_id)
    return view


async def rename_event(deps: Deps, tg_user_id: int, event_id: int, title: str) -> EventView:
    title = clean_title(title)
    current = await fetch_event(deps, event_id)
    view = await _patch(deps, event_id, current, title=title)
    _save(deps, view, "event_rename", tg_user_id)
    return view


async def _patch(deps: Deps, event_id: int, current: EventView, **changes) -> EventView:
    try:
        return await deps.calendar.run(
            lambda gw: gw.patch_event(current.google_event_id, **changes)
        )
    except EventNotFound:
        _mark_cancelled(deps, event_id)
        raise


async def delete_event(deps: Deps, tg_user_id: int, event_id: int) -> str:
    """Elimina el evento. Devuelve el titulo. Quien llama ya pidio confirmacion."""
    row = load_row(deps, event_id)
    try:
        await deps.calendar.run(lambda gw: gw.delete_event(row.google_event_id))
    except EventNotFound:
        pass  # ya estaba borrado en Google: el resultado es el mismo
    with session_scope(deps.sessions) as session:
        stored = session.get(CalendarEvent, event_id)
        stored.status = "cancelled"
        stored.synced_at = utcnow()
        rules.cancel_event_notifications(session, event_id)
        audit(
            session,
            action="event_delete",
            result="ok",
            tg_user_id=tg_user_id,
            event_id=event_id,
            detail={"title": row.title},
        )
    log.info("event_deleted", event_id=event_id)
    return row.title


async def delete_series(deps: Deps, tg_user_id: int, event_id: int) -> str:
    """Elimina un evento que se repite con TODAS sus fechas. Se puede pedir
    desde cualquiera de sus fechas. Quien llama ya pidio confirmacion."""
    row = load_row(deps, event_id)
    view = await fetch_event(deps, event_id)
    master_google_id = view.recurring_event_id or (view.google_event_id if view.rrule else None)
    if master_google_id is None:
        raise EventInputError("Ese recordatorio no se repite.")
    try:
        await deps.calendar.run(lambda gw: gw.delete_event(master_google_id))
    except EventNotFound:
        pass  # ya estaba borrada en Google
    now = utcnow()
    calendar_id = deps.settings.google_calendar_id
    with session_scope(deps.sessions) as session:
        master = session.scalar(
            select(CalendarEvent).where(
                CalendarEvent.calendar_id == calendar_id,
                CalendarEvent.google_event_id == master_google_id,
            )
        )
        # Fechas de la serie: las enlazadas y las que solo se vieron en un listado
        # (su ID de Google empieza con el de la serie).
        dates = list(
            session.scalars(
                select(CalendarEvent).where(
                    CalendarEvent.calendar_id == calendar_id,
                    CalendarEvent.google_event_id.like(master_google_id + "\\_%", escape="\\"),
                )
            )
        )
        for item in ([master] if master is not None else []) + dates:
            item.status = "cancelled"
            item.synced_at = now
            rules.cancel_event_notifications(session, item.id)
        audit(
            session,
            action="series_delete",
            result="ok",
            tg_user_id=tg_user_id,
            event_id=master.id if master is not None else event_id,
            detail={"title": row.title, "dates": len(dates)},
        )
    log.info("series_deleted", event_id=event_id)
    return row.title


async def upcoming(deps: Deps, days: int) -> list[tuple[int, EventView]]:
    """Proximos eventos. Un evento que se repite aparece una sola vez (su
    proxima fecha)."""
    tz = deps.settings.tz
    start = datetime.now(tz)
    end = datetime.combine(start.date() + timedelta(days=days), time.min, tzinfo=tz)
    unique: list[tuple[int, EventView]] = []
    seen: set[str] = set()
    for event_id, view in await list_events(deps, start, end):
        if view.recurring_event_id:
            if view.recurring_event_id in seen:
                continue
            seen.add(view.recurring_event_id)
        unique.append((event_id, view))
    return unique


@dataclass
class WipeResult:
    deleted: int
    failed: int
    backup_path: str


async def count_all(deps: Deps) -> int:
    return len(await deps.calendar.run(lambda gw: gw.list_all_raw()))


async def wipe_calendar(deps: Deps, tg_user_id: int) -> WipeResult:
    """Borra TODOS los eventos del calendario autorizado (nunca otro: el
    gateway solo conoce ese calendarId). Antes guarda una copia en JSON."""
    raws = await deps.calendar.run(lambda gw: gw.list_all_raw())
    backup = Path(deps.settings.backup_dir) / f"calendario-{utcnow():%Y%m%d-%H%M%S}.json"
    backup.parent.mkdir(parents=True, exist_ok=True)
    backup.write_text(
        json.dumps(
            {"calendar_id": deps.settings.google_calendar_id, "events": raws},
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    deleted = failed = 0
    for raw in raws:
        try:
            await deps.calendar.run(lambda gw, gid=raw["id"]: gw.delete_event(gid))
            deleted += 1
        except EventNotFound:
            deleted += 1  # ya no estaba: el resultado es el mismo
        except CalendarError:
            failed += 1
            log.warning("wipe_delete_failed")
    now = utcnow()
    with session_scope(deps.sessions) as session:
        for row in session.scalars(
            select(CalendarEvent).where(
                CalendarEvent.calendar_id == deps.settings.google_calendar_id,
                CalendarEvent.status != "cancelled",
            )
        ):
            row.status = "cancelled"
            row.synced_at = now
            rules.cancel_event_notifications(session, row.id)
        audit(
            session,
            action="calendar_wipe",
            result="ok" if not failed else "partial",
            tg_user_id=tg_user_id,
            detail={"deleted": deleted, "failed": failed, "backup": str(backup)},
        )
    log.warning("calendar_wiped", deleted=deleted, failed=failed)
    return WipeResult(deleted, failed, str(backup))
