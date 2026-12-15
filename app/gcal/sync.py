"""Sincronizacion periodica con Google Calendar.

Google es la fuente de verdad de los eventos. Cada pasada pide solo lo que
cambio desde la anterior (syncToken) y actualiza el espejo local; los avisos
se recalculan con la misma funcion que usa el bot al mover un evento, asi
que no pueden duplicarse. Las reglas de aviso y los destinatarios viven solo
en SQLite y nunca se pisan.

Eventos que se repiten: Google informa la serie y sus excepciones, no cada
fecha. Por cada serie tocada se piden sus fechas concretas dentro de una
ventana (por defecto 60 dias) y cada fecha recibe sus avisos. La ventana se
renueva sola varias veces por dia.

El token nuevo se guarda recien cuando todo se aplico: si algo falla a
mitad, la proxima pasada repite los mismos cambios (aplicarlos dos veces da
el mismo resultado).
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta

import structlog
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from telegram.error import TelegramError

from app.bot.deps import Deps
from app.database.models import CalendarEvent, ReminderRule, SyncState, utcnow
from app.database.session import session_scope
from app.gcal.errors import (
    CalendarError,
    CalendarNotConfigured,
    EventNotFound,
    SyncTokenInvalid,
)
from app.reminders import rules
from app.services.events import upsert_mirror
from app.users.service import get_by_tg_id

log = structlog.get_logger(__name__)

ROLL_EVERY = timedelta(hours=6)
LOOKBACK = timedelta(days=1)


@dataclass
class SyncResult:
    full: bool = False  # se trajo todo (primera vez o token vencido)
    updated: int = 0
    cancelled: int = 0
    series: int = 0  # series cuyas fechas se recalcularon


def _state(session: Session, calendar_id: str) -> SyncState:
    state = session.get(SyncState, calendar_id)
    if state is None:
        state = SyncState(calendar_id=calendar_id, status="never", fail_count=0, alerted=False)
        session.add(state)
        session.flush()
    return state


def _find(session: Session, calendar_id: str, google_id: str) -> CalendarEvent | None:
    return session.scalar(
        select(CalendarEvent).where(
            CalendarEvent.calendar_id == calendar_id,
            CalendarEvent.google_event_id == google_id,
        )
    )


def _cancel(session: Session, deps: Deps, row: CalendarEvent, now: datetime) -> None:
    """Evento eliminado en Google: se cancela con sus avisos (y sus fechas, si es serie)."""
    row.status = "cancelled"
    row.synced_at = now
    for instance in session.scalars(
        select(CalendarEvent).where(CalendarEvent.series_id == row.id)
    ):
        instance.status = "cancelled"
    rules.sync_event_notifications(session, row, deps.settings, now)


async def run_sync(deps: Deps, now: datetime | None = None) -> SyncResult:
    """Una pasada de sincronizacion. Ante un error de Google lo registra y lo relanza."""
    now = now or utcnow()
    calendar_id = deps.settings.google_calendar_id
    with session_scope(deps.sessions) as session:
        state = _state(session, calendar_id)
        token, last_expand = state.sync_token, state.last_expand_utc
    try:
        result = await _sync(deps, calendar_id, token, last_expand, now)
    except CalendarError as exc:
        with session_scope(deps.sessions) as session:
            state = _state(session, calendar_id)
            state.status = "error"
            state.last_error = str(exc)[:300]
            state.fail_count += 1
        log.warning("sync_failed", error=type(exc).__name__)
        raise
    log.info(
        "sync_ok", full=result.full, updated=result.updated,
        cancelled=result.cancelled, series=result.series,
    )  # fmt: skip
    return result


async def _sync(
    deps: Deps, calendar_id: str, token: str | None, last_expand: datetime | None, now: datetime
) -> SyncResult:
    try:
        items, new_token = await deps.calendar.run(lambda gw: gw.sync_events(token))
    except SyncTokenInvalid:
        # Google descarto el token: se trae todo y se compara con el espejo.
        log.warning("sync_token_invalid")
        token = None
        items, new_token = await deps.calendar.run(lambda gw: gw.sync_events(None))

    result = SyncResult(full=token is None)
    to_expand: set[str] = set()
    touched: set[int] = set()
    seen: set[str] = set()
    roll = last_expand is None or now - last_expand >= ROLL_EVERY

    def parse_all(gw) -> dict:
        parsed = {}
        for raw in items:
            if raw.get("status") == "cancelled" or raw.get("recurringEventId"):
                continue
            try:
                parsed[raw["id"]] = gw.parse(raw)
            except (KeyError, ValueError):
                # Un evento mal formado no debe trabar toda la sincronizacion.
                log.warning("sync_event_skipped")
        return parsed

    views = await deps.calendar.run(parse_all)

    with session_scope(deps.sessions) as session:
        for raw in items:
            google_id = raw["id"]
            parent = raw.get("recurringEventId")
            if parent:
                # Una fecha de una serie fue movida o borrada: se recalcula la serie.
                to_expand.add(parent)
                continue
            if raw.get("status") == "cancelled":
                row = _find(session, calendar_id, google_id)
                if row is not None and row.status != "cancelled":
                    _cancel(session, deps, row, now)
                    result.cancelled += 1
                continue
            seen.add(google_id)
            view = views.get(google_id)
            if view is None:
                continue
            row = upsert_mirror(session, calendar_id, view)
            if view.rrule:
                to_expand.add(google_id)
            else:
                # Dejo de repetirse: las fechas sueltas ya no existen.
                for instance in session.scalars(
                    select(CalendarEvent).where(CalendarEvent.series_id == row.id)
                ):
                    instance.status = "cancelled"
                    rules.cancel_event_notifications(session, instance.id)
            rules.sync_event_notifications(session, row, deps.settings, now)
            touched.add(row.id)
            result.updated += 1

        if result.full:
            # En una sincronizacion completa lo que falta fue eliminado.
            for row in session.scalars(
                select(CalendarEvent).where(
                    CalendarEvent.calendar_id == calendar_id,
                    CalendarEvent.kind != "instance",
                    CalendarEvent.status != "cancelled",
                )
            ):
                if row.google_event_id not in seen:
                    _cancel(session, deps, row, now)
                    result.cancelled += 1
        if roll:
            to_expand.update(
                session.scalars(
                    select(CalendarEvent.google_event_id).where(
                        CalendarEvent.calendar_id == calendar_id,
                        CalendarEvent.kind == "series",
                        CalendarEvent.status != "cancelled",
                    )
                )
            )

    for google_id in sorted(to_expand):
        if await expand_series(deps, google_id, now):
            result.series += 1

    with session_scope(deps.sessions) as session:
        _default_rules(session, deps, touched, now)
        state = _state(session, calendar_id)
        state.sync_token = new_token
        state.last_ok_utc = now
        state.status = "ok"
        state.last_error = None
        state.fail_count = 0
        if roll:
            state.last_expand_utc = now
    return result


async def expand_series(deps: Deps, google_id: str, now: datetime) -> bool:
    """Trae las fechas de una serie dentro de la ventana y programa sus avisos."""
    calendar_id = deps.settings.google_calendar_id
    with session_scope(deps.sessions) as session:
        master = _find(session, calendar_id, google_id)
        if master is None or master.status == "cancelled":
            return False
        master_id = master.id
    start = now - LOOKBACK
    end = now + timedelta(days=deps.settings.sync_horizon_days)
    try:
        views = await deps.calendar.run(lambda gw: gw.list_instances(google_id, start, end))
    except EventNotFound:
        with session_scope(deps.sessions) as session:
            _cancel(session, deps, session.get(CalendarEvent, master_id), now)
        return False

    with session_scope(deps.sessions) as session:
        master = session.get(CalendarEvent, master_id)
        keep: set[int] = set()
        for view in views:
            row = upsert_mirror(session, calendar_id, view)
            row.kind = "instance"
            row.series_id = master_id
            keep.add(row.id)
        session.flush()
        # Fechas que ya no vienen: fueron borradas o la serie cambio de dias.
        for row in session.scalars(
            select(CalendarEvent).where(
                CalendarEvent.series_id == master_id,
                CalendarEvent.status != "cancelled",
                CalendarEvent.start_utc >= start,
            )
        ):
            if row.id not in keep:
                row.status = "cancelled"
        rules.sync_event_notifications(session, master, deps.settings, now)
    return True


def _default_rules(session: Session, deps: Deps, event_ids: set[int], now: datetime) -> None:
    """Evento creado a mano en Google: avisos por defecto al administrador.
    Solo si el evento nunca tuvo reglas (si las quitaste, no vuelven)."""
    admin = get_by_tg_id(session, deps.settings.admin_telegram_id)
    if admin is None:
        return
    for event_id in event_ids:
        event = session.get(CalendarEvent, event_id)
        if event is None or event.status == "cancelled":
            continue
        ever = session.scalar(
            select(func.count()).select_from(ReminderRule).where(ReminderRule.event_id == event_id)
        )
        if not ever:
            rules.apply_defaults(session, event, admin.id, deps.settings, now)


# ----------------------------- bucle -----------------------------


async def _tell_admin(deps: Deps, bot, text: str) -> None:
    try:
        await bot.send_message(chat_id=deps.settings.admin_telegram_id, text=text)
    except (TelegramError, OSError):
        log.warning("sync_notice_failed")


async def sync_once_with_alerts(deps: Deps, bot) -> None:
    """Una pasada del bucle: sincroniza y avisa al admin si falla varias veces
    seguidas (una sola vez) y cuando se recupera."""
    calendar_id = deps.settings.google_calendar_id
    try:
        await run_sync(deps)
    except CalendarNotConfigured:
        return  # todavia no se configuro Google: no es una falla
    except CalendarError as exc:
        with session_scope(deps.sessions) as session:
            state = _state(session, calendar_id)
            alert = state.fail_count >= deps.settings.sync_fail_alert and not state.alerted
            fails = state.fail_count
            if alert:
                state.alerted = True
        if alert and not deps.settings.setup_mode:
            await _tell_admin(
                deps,
                bot,
                f"⚠️ No puedo sincronizar con Google Calendar ({fails} intentos seguidos).\n"
                f"{exc}\n"
                "Los avisos ya programados siguen saliendo. Los cambios hechos "
                "en Google no se ven hasta que se recupere.",
            )
        return
    with session_scope(deps.sessions) as session:
        state = _state(session, calendar_id)
        recovered, state.alerted = state.alerted, False
    if recovered:
        await _tell_admin(deps, bot, "✅ Sincronización con Google Calendar restablecida.")


async def run_sync_loop(deps: Deps, bot) -> None:
    interval = deps.settings.sync_interval_seconds
    log.info("sync_started", interval=interval)
    while True:
        try:
            await sync_once_with_alerts(deps, bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("sync_loop_error")
        await asyncio.sleep(interval)
