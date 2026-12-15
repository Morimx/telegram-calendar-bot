"""Sincronizacion con Google Calendar (simulado)."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.bot.handlers import common
from app.bot.handlers import events as event_handlers
from app.bot.handlers import reminders as reminder_handlers
from app.database.models import (
    CalendarEvent,
    NotificationStatus as St,
    ReminderRule,
    Role,
    ScheduledNotification,
    SyncState,
    UserStatus,
)
from app.database.session import session_scope
from app.gcal.errors import CalendarUnavailable
from app.gcal.sync import run_sync, sync_once_with_alerts
from app.reminders.scheduler import tick
from app.users.service import ensure_admin
from tests.conftest import ADMIN_ID, make_callback, make_context, make_provider, make_update, reply_of
from tests.fakes import CAL_ID, FakeService
from tests.test_core import add_user

HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
NOW = datetime(2099, 11, 1, 12, 0, tzinfo=timezone.utc)


def timed(event_id: str, start: str, summary: str = "Mantenimiento servidor", **extra) -> dict:
    """Evento de 1 hora. start: 'AAAA-MM-DDTHH:MM' en hora de Buenos Aires."""
    begin = datetime.fromisoformat(start + ":00-03:00")
    return {
        "id": event_id,
        "summary": summary,
        "start": {"dateTime": begin.isoformat()},
        "end": {"dateTime": (begin + HOUR).isoformat()},
        "htmlLink": f"https://calendar.google.com/{event_id}",
        **extra,
    }


def occurrence(series_id: str, start: str, summary: str = "Revisar backups") -> dict:
    begin = datetime.fromisoformat(start + ":00-03:00")
    stamp = begin.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return timed(f"{series_id}_{stamp}", start, summary, recurringEventId=series_id)


@pytest.fixture
def service():
    return FakeService()


@pytest.fixture
def ctx(settings, sessions, service):
    context = make_context(settings, sessions, calendar=make_provider(settings, service))
    with session_scope(sessions) as s:
        ensure_admin(s, ADMIN_ID, ADMIN_ID, "Ana Test", "Ana")
    return context


@pytest.fixture
def deps(ctx):
    return ctx.bot_data["deps"]


def make_bot():
    counter = iter(range(1000, 9000))
    return SimpleNamespace(
        send_message=AsyncMock(side_effect=lambda **kw: SimpleNamespace(message_id=next(counter)))
    )


def rows(sessions, **filters) -> list[CalendarEvent]:
    with session_scope(sessions) as s:
        query = select(CalendarEvent).order_by(CalendarEvent.start_utc, CalendarEvent.id)
        for key, value in filters.items():
            query = query.where(getattr(CalendarEvent, key) == value)
        return list(s.scalars(query))


def notices(sessions, status: str | None = St.PENDING) -> list[ScheduledNotification]:
    with session_scope(sessions) as s:
        query = select(ScheduledNotification).order_by(ScheduledNotification.scheduled_utc)
        if status:
            query = query.where(ScheduledNotification.status == status)
        return list(s.scalars(query))


def state(sessions) -> SyncState:
    with session_scope(sessions) as s:
        return s.get(SyncState, CAL_ID)


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text + ":00-03:00").astimezone(timezone.utc)


# --- sincronizacion completa e incremental ---


async def test_first_sync_is_full_and_imports_events(deps, service, sessions):
    service.google_add(timed("a1", "2099-11-20T22:00"))
    result = await run_sync(deps, NOW)
    assert result.full and result.updated == 1
    (row,) = rows(sessions)
    assert (row.google_event_id, row.title, row.kind) == ("a1", "Mantenimiento servidor", "single")
    assert row.start_utc == utc("2099-11-20T22:00")
    saved = state(sessions)
    assert (saved.status, saved.sync_token, saved.last_ok_utc) == ("ok", "t1", NOW)


async def test_event_created_in_google_gets_default_admin_notice(deps, service, sessions):
    service.google_add(timed("a1", "2099-11-20T22:00"))
    await run_sync(deps, NOW)
    (notice,) = notices(sessions)
    assert notice.scheduled_utc == utc("2099-11-20T22:00")  # en el momento del evento
    bot = make_bot()
    await tick(deps, bot, utc("2099-11-20T22:00"))
    assert "Mantenimiento servidor" in bot.send_message.await_args.kwargs["text"]


async def test_incremental_sync_only_asks_for_changes(deps, service, sessions):
    service.google_add(timed("a1", "2099-11-20T22:00"))
    await run_sync(deps, NOW)
    service.calls.clear()
    result = await run_sync(deps, NOW + 2 * 60 * timedelta(seconds=1))
    assert not result.full and (result.updated, result.cancelled) == (0, 0)
    sync_calls = [kw for name, kw in service.calls if kw.get("singleEvents") is False]
    assert [kw["syncToken"] for kw in sync_calls] == ["t1"]
    assert all(kw["calendarId"] == CAL_ID for _, kw in service.calls)
    assert state(sessions).sync_token == "t2"


async def test_example_from_the_spec_moved_in_google_reschedules_notices(deps, service, sessions):
    """Mantenimiento viernes 22:00 -> lo paso a las 23:00 desde Google."""
    service.google_add(timed("a1", "2099-11-20T22:00"))
    await run_sync(deps, NOW)
    with session_scope(sessions) as s:
        event = s.scalar(select(CalendarEvent))
        admin = s.scalar(select(ReminderRule.user_id))
        from app.reminders import rules

        rules.add_rule(s, event, admin, 3600, deps.settings, NOW)
    before = [n.id for n in notices(sessions)]

    service.google_edit(
        "a1",
        start={"dateTime": "2099-11-20T23:00:00-03:00"},
        end={"dateTime": "2099-11-21T00:00:00-03:00"},
    )
    result = await run_sync(deps, NOW + HOUR)
    assert result.updated == 1
    after = notices(sessions)
    assert [n.id for n in after] == before  # los mismos avisos, sin duplicar
    assert [n.scheduled_utc for n in after] == [utc("2099-11-20T22:00"), utc("2099-11-20T23:00")]
    assert rows(sessions)[0].start_utc == utc("2099-11-20T23:00")


async def test_renamed_in_google_updates_title_and_keeps_rules(deps, service, sessions):
    service.google_add(timed("a1", "2099-11-20T22:00"))
    await run_sync(deps, NOW)
    service.google_edit("a1", summary="Mantenimiento del firewall")
    await run_sync(deps, NOW + HOUR)
    assert rows(sessions)[0].title == "Mantenimiento del firewall"
    assert len(notices(sessions)) == 1
    with session_scope(sessions) as s:
        assert len(list(s.scalars(select(ReminderRule)))) == 1


async def test_deleted_in_google_cancels_notices(deps, service, sessions):
    service.google_add(timed("a1", "2099-11-20T22:00"))
    await run_sync(deps, NOW)
    service.google_delete("a1")
    result = await run_sync(deps, NOW + HOUR)
    assert result.cancelled == 1
    assert rows(sessions)[0].status == "cancelled"
    assert notices(sessions) == [] and len(notices(sessions, St.CANCELLED)) == 1
    bot = make_bot()
    await tick(deps, bot, utc("2099-11-20T22:00"))
    bot.send_message.assert_not_awaited()


async def test_sync_is_idempotent(deps, service, sessions):
    service.google_add(timed("a1", "2099-11-20T22:00"))
    await run_sync(deps, NOW)
    change = dict(service.store["a1"], summary="Otro nombre")
    for _ in range(3):  # el mismo cambio llega varias veces
        service.changes.append(dict(change))
        await run_sync(deps, NOW + HOUR)
    assert len(rows(sessions)) == 1 and len(notices(sessions, None)) == 1


async def test_rules_removed_by_admin_do_not_come_back(deps, service, sessions):
    service.google_add(timed("a1", "2099-11-20T22:00"))
    await run_sync(deps, NOW)
    with session_scope(sessions) as s:
        from app.reminders import rules

        rules.remove_rule(s, s.scalar(select(ReminderRule)))
    service.google_edit("a1", summary="Editado")
    await run_sync(deps, NOW + HOUR)
    assert notices(sessions) == []


# --- token vencido y errores ---


async def test_expired_token_triggers_full_resync_and_detects_deletions(deps, service, sessions):
    service.google_add(timed("a1", "2099-11-20T22:00"))
    service.google_add(timed("a2", "2099-11-21T10:00", "Reunión"))
    await run_sync(deps, NOW)
    # Mientras el token esta vencido: se borra a1 y cambia a2, sin aviso incremental.
    service.store.pop("a1")
    service.store["a2"]["summary"] = "Reunión movida"
    service.changes.clear()
    service.token = "t99"  # el token guardado (t1) ya no sirve -> 410

    result = await run_sync(deps, NOW + HOUR)
    assert result.full and result.cancelled == 1
    by_id = {r.google_event_id: r for r in rows(sessions)}
    assert by_id["a1"].status == "cancelled" and by_id["a2"].title == "Reunión movida"
    assert state(sessions).sync_token == "t100"
    assert [n.event_id for n in notices(sessions)] == [by_id["a2"].id]


async def test_failure_keeps_token_and_recovers(settings, sessions, service):
    good = make_context(settings, sessions, calendar=make_provider(settings, service)).bot_data["deps"]
    with session_scope(sessions) as s:
        ensure_admin(s, ADMIN_ID, ADMIN_ID, "Ana Test", "Ana")
    service.google_add(timed("a1", "2099-11-20T22:00"))
    await run_sync(good, NOW)

    broken_service = FakeService(meta=ConnectionError("sin red"))
    broken = make_context(
        settings, sessions, calendar=make_provider(settings, broken_service)
    ).bot_data["deps"]
    with pytest.raises(CalendarUnavailable):
        await run_sync(broken, NOW + HOUR)
    saved = state(sessions)
    assert (saved.status, saved.fail_count, saved.sync_token) == ("error", 1, "t1")
    assert saved.last_ok_utc == NOW and "conexión" in saved.last_error

    service.google_edit("a1", summary="Cambio hecho durante el corte")
    await run_sync(good, NOW + 2 * HOUR)  # vuelve la red: no se perdio el cambio
    assert rows(sessions)[0].title == "Cambio hecho durante el corte"
    assert (state(sessions).status, state(sessions).fail_count) == ("ok", 0)


async def test_admin_is_alerted_once_and_told_when_it_recovers(settings, sessions, service):
    with session_scope(sessions) as s:
        ensure_admin(s, ADMIN_ID, ADMIN_ID, "Ana Test", "Ana")
    broken = make_context(
        settings, sessions, calendar=make_provider(settings, FakeService(meta=ConnectionError("x")))
    ).bot_data["deps"]
    bot = make_bot()
    for _ in range(5):
        await sync_once_with_alerts(broken, bot)
    assert bot.send_message.await_count == 1  # al tercer fallo, una sola vez
    alert = bot.send_message.await_args.kwargs
    assert alert["chat_id"] == ADMIN_ID and "No puedo sincronizar" in alert["text"]

    good = make_context(settings, sessions, calendar=make_provider(settings, service)).bot_data["deps"]
    await sync_once_with_alerts(good, bot)
    assert "restablecida" in bot.send_message.await_args.kwargs["text"]
    await sync_once_with_alerts(good, bot)
    assert bot.send_message.await_count == 2


async def test_malformed_event_does_not_block_the_rest(deps, service, sessions):
    service.google_add({"id": "roto", "summary": "Sin fechas"})
    service.google_add(timed("a1", "2099-11-20T22:00"))
    result = await run_sync(deps, NOW)
    assert result.updated == 1 and [r.google_event_id for r in rows(sessions)] == ["a1"]
    assert state(sessions).status == "ok"


# --- eventos que se repiten ---


def weekly(service: FakeService, starts: list[str]) -> None:
    service.google_add(
        timed("s1", starts[0], "Revisar backups", recurrence=["RRULE:FREQ=WEEKLY;BYDAY=MO"])
    )
    service.series["s1"] = [occurrence("s1", start) for start in starts]


MONDAYS = ["2099-11-02T09:00", "2099-11-09T09:00", "2099-11-16T09:00"]


async def test_series_gets_one_notice_per_date(deps, service, sessions):
    weekly(service, MONDAYS)
    result = await run_sync(deps, NOW)
    assert result.series == 1
    (master,) = rows(sessions, kind="series")
    dates = rows(sessions, kind="instance")
    assert [d.start_utc for d in dates] == [utc(m) for m in MONDAYS]
    assert all(d.series_id == master.id for d in dates)
    # Una sola regla (en la serie) y un aviso por cada lunes.
    with session_scope(sessions) as s:
        (rule,) = s.scalars(select(ReminderRule))
        assert rule.event_id == master.id
    assert [n.scheduled_utc for n in notices(sessions)] == [utc(m) for m in MONDAYS]
    assert {n.event_id for n in notices(sessions)} == {d.id for d in dates}

    bot = make_bot()
    for monday in MONDAYS:
        await tick(deps, bot, utc(monday))
    assert bot.send_message.await_count == 3


async def test_rule_added_on_one_date_applies_to_the_whole_series(ctx, deps, service, sessions):
    weekly(service, MONDAYS)
    await run_sync(deps, NOW)
    second = rows(sessions, kind="instance")[1]
    update = make_callback(ADMIN_ID, f"rl:{second.id}:3600")
    await reminder_handlers.on_rule_callback(update, ctx)
    update.callback_query.answer.assert_awaited_once_with("Listo: 1 hora antes.")
    hour_before = sorted(n.scheduled_utc for n in notices(sessions) if n.scheduled_utc.minute == 0 and n.scheduled_utc.hour == 11)
    assert hour_before == [utc(m) - HOUR for m in MONDAYS]
    assert len(notices(sessions)) == 6
    with session_scope(sessions) as s:
        master = s.scalar(select(CalendarEvent.id).where(CalendarEvent.kind == "series"))
        assert {r.event_id for r in s.scalars(select(ReminderRule))} == {master}


async def test_one_date_moved_in_google_only_moves_that_notice(deps, service, sessions):
    weekly(service, MONDAYS)
    await run_sync(deps, NOW)
    ids_before = sorted(n.id for n in notices(sessions))
    # Excepcion: el lunes 9 pasa al martes 10 a las 15.
    moved = occurrence("s1", "2099-11-09T09:00")
    moved["start"] = {"dateTime": "2099-11-10T15:00:00-03:00"}
    moved["end"] = {"dateTime": "2099-11-10T16:00:00-03:00"}
    service.series["s1"][1] = moved
    service.changes.append(dict(moved))

    result = await run_sync(deps, NOW + HOUR)
    assert result.series == 1
    times = [n.scheduled_utc for n in notices(sessions)]
    assert times == [utc("2099-11-02T09:00"), utc("2099-11-10T15:00"), utc("2099-11-16T09:00")]
    assert sorted(n.id for n in notices(sessions)) == ids_before  # sin duplicados


async def test_one_date_deleted_in_google_cancels_only_that_notice(deps, service, sessions):
    weekly(service, MONDAYS)
    await run_sync(deps, NOW)
    gone = service.series["s1"].pop(1)
    service.changes.append({"id": gone["id"], "status": "cancelled", "recurringEventId": "s1"})
    await run_sync(deps, NOW + HOUR)
    assert [n.scheduled_utc for n in notices(sessions)] == [utc(MONDAYS[0]), utc(MONDAYS[2])]
    cancelled = [r for r in rows(sessions, kind="instance") if r.status == "cancelled"]
    assert [r.start_utc for r in cancelled] == [utc(MONDAYS[1])]


async def test_series_time_changed_in_google_moves_every_notice(deps, service, sessions):
    weekly(service, MONDAYS)
    await run_sync(deps, NOW)
    new = [m.replace("T09:00", "T10:30") for m in MONDAYS]
    service.series["s1"] = [occurrence("s1", start) for start in new]
    service.google_edit(
        "s1",
        start={"dateTime": "2099-11-02T10:30:00-03:00"},
        end={"dateTime": "2099-11-02T11:30:00-03:00"},
    )
    await run_sync(deps, NOW + HOUR)
    assert [n.scheduled_utc for n in notices(sessions)] == [utc(m) for m in new]
    # Google da IDs nuevos a las fechas: los avisos viejos se cancelan, no quedan dobles.
    assert len(notices(sessions, St.CANCELLED)) == 3


async def test_series_deleted_in_google_cancels_everything(deps, service, sessions):
    weekly(service, MONDAYS)
    await run_sync(deps, NOW)
    service.google_delete("s1")
    await run_sync(deps, NOW + HOUR)
    assert notices(sessions) == []
    assert {r.status for r in rows(sessions)} == {"cancelled"}


async def test_window_rolls_forward_to_pick_up_new_dates(deps, service, sessions):
    weekly(service, MONDAYS[:2])
    await run_sync(deps, NOW)
    assert len(notices(sessions)) == 2
    service.series["s1"].append(occurrence("s1", MONDAYS[2]))  # entra en la ventana
    await run_sync(deps, NOW + HOUR)  # todavia no toca renovar
    assert len(notices(sessions)) == 2
    result = await run_sync(deps, NOW + 7 * HOUR)
    assert result.series == 1 and len(notices(sessions)) == 3


async def test_recipient_notices_follow_the_series(ctx, deps, service, sessions):
    with session_scope(sessions) as s:
        juan = add_user(s, 222, Role.RECIPIENT, UserStatus.ACTIVE, "Juan").id
    weekly(service, MONDAYS)
    await run_sync(deps, NOW)
    first = rows(sessions, kind="instance")[0]
    await reminder_handlers.on_rule_callback(make_callback(ADMIN_ID, f"rl:{first.id}:1800:{juan}"), ctx)
    mine = [n for n in notices(sessions) if n.user_id == juan]
    assert [n.scheduled_utc for n in mine] == [utc(m) - timedelta(minutes=30) for m in MONDAYS]

    # "Desactivar mis avisos" desde un aviso apaga toda la serie para esa persona.
    bot = make_bot()
    await tick(deps, bot, utc(MONDAYS[0]) - timedelta(minutes=30))
    sent = [n for n in notices(sessions, St.SENT) if n.user_id == juan]
    await reminder_handlers.on_notification_callback(make_callback(222, f"off:{sent[0].id}"), ctx)
    assert [n for n in notices(sessions) if n.user_id == juan] == []
    assert len([n for n in notices(sessions) if n.user_id != juan]) == 3  # el admin sigue


async def test_recurring_event_created_from_the_bot_is_expanded_right_away(ctx, deps, service, sessions):
    original_insert = service.insert

    def insert(**kwargs):
        request = original_insert(**kwargs)
        body = kwargs["body"]
        start = datetime.fromisoformat(body["start"]["dateTime"])
        service.series[body["id"]] = [
            {
                **{k: v for k, v in service.store[body["id"]].items() if k != "recurrence"},
                "id": f"{body['id']}_{i}",
                "recurringEventId": body["id"],
                "start": {"dateTime": (start + timedelta(weeks=i)).isoformat()},
                "end": {"dateTime": (start + timedelta(weeks=i, minutes=30)).isoformat()},
            }
            for i in range(4)
        ]
        return request

    service.insert = insert
    update = make_update(ADMIN_ID, text="Todos los lunes a las 9 recordame revisar los backups")
    await event_handlers.on_text(update, ctx)
    reply = reply_of(update)
    assert "Se repite: todos los lunes" in reply and "primera fecha" not in reply
    assert len(rows(sessions, kind="instance")) == 4
    assert len(notices(sessions)) == 4  # un aviso por cada lunes, no uno solo


# --- comandos ---


async def test_sync_command_and_status(ctx, service, sessions):
    never = make_update(ADMIN_ID)
    await common.status_command(never, ctx)
    assert "Sincronización: todavía no corrió" in reply_of(never)

    service.google_add(timed("a1", "2099-11-20T22:00"))
    update = make_update(ADMIN_ID)
    await common.sync_command(update, ctx)
    assert "Sincronización completa lista" in reply_of(update) and "Actualizados: 1" in reply_of(update)

    status = make_update(ADMIN_ID)
    await common.status_command(status, ctx)
    assert "Sincronización: OK (última:" in reply_of(status)


async def test_sync_command_denied_to_others(ctx, service, sessions):
    with session_scope(sessions) as s:
        add_user(s, 222, Role.RECIPIENT, UserStatus.ACTIVE, "Juan")
    for tg_id in (222, 999):
        update = make_update(tg_id)
        await common.sync_command(update, ctx)
        update.effective_message.reply_text.assert_not_awaited()
    assert service.calls == []


async def test_sync_command_reports_errors(settings, sessions):
    with session_scope(sessions) as s:
        ensure_admin(s, ADMIN_ID, ADMIN_ID, "Ana Test", "Ana")
    ctx = make_context(
        settings, sessions, calendar=make_provider(settings, FakeService(meta=ConnectionError("x")))
    )
    update = make_update(ADMIN_ID)
    await common.sync_command(update, ctx)
    assert "No pude sincronizar" in reply_of(update)
    status = make_update(ADMIN_ID)
    await common.status_command(status, ctx)
    assert "Sincronización: ERROR, 1 intento(s)" in reply_of(status)


# --- series desde el bot: eliminar completa y listar agrupada ---


async def test_delete_offers_one_date_or_whole_series(ctx, deps, service, sessions):
    weekly(service, MONDAYS)
    await run_sync(deps, NOW)
    second = rows(sessions, kind="instance")[1]
    ask = make_callback(ADMIN_ID, f"del:{second.id}")
    # La ficha se lee de Google: el simulador necesita conocer esa fecha.
    service.store[second.google_event_id] = dict(service.series["s1"][1])
    await event_handlers.on_event_callback(ask, ctx)
    call = ask.callback_query.edit_message_text.await_args
    assert "se repite. ¿Qué elimino?" in call.args[0]
    data = [b.callback_data for row in call.kwargs["reply_markup"].inline_keyboard for b in row]
    assert data == [f"delok:{second.id}", f"delser:{second.id}", f"ev:{second.id}"]
    assert "s1" in service.store and len(notices(sessions)) == 3  # nada borrado todavia


async def test_delete_whole_series_from_any_date(ctx, deps, service, sessions):
    weekly(service, MONDAYS)
    service.google_add(timed("a1", "2099-11-20T22:00"))
    await run_sync(deps, NOW)
    second = rows(sessions, kind="instance")[1]
    service.store[second.google_event_id] = dict(service.series["s1"][1])

    done = make_callback(ADMIN_ID, f"delser:{second.id}")
    await event_handlers.on_event_callback(done, ctx)
    assert "Serie eliminada: Revisar backups" in done.callback_query.edit_message_text.await_args.args[0]
    assert "s1" not in service.store  # borrada en Google (la serie, no una fecha)
    deleted = [kw["eventId"] for name, kw in service.calls if name == "events.delete"]
    assert deleted == ["s1"]
    series_rows = [r for r in rows(sessions) if r.google_event_id.startswith("s1")]
    assert {r.status for r in series_rows} == {"cancelled"} and len(series_rows) == 4
    # Solo queda el aviso del evento que no era de la serie.
    assert [n.scheduled_utc for n in notices(sessions)] == [utc("2099-11-20T22:00")]
    bot = make_bot()
    for monday in MONDAYS:
        await tick(deps, bot, utc(monday))
    bot.send_message.assert_not_awaited()


async def test_delete_one_date_keeps_the_rest_of_the_series(ctx, deps, service, sessions):
    weekly(service, MONDAYS)
    await run_sync(deps, NOW)
    second = rows(sessions, kind="instance")[1]
    service.store[second.google_event_id] = dict(service.series["s1"][1])
    await event_handlers.on_event_callback(make_callback(ADMIN_ID, f"delok:{second.id}"), ctx)
    assert "s1" in service.store
    assert [n.scheduled_utc for n in notices(sessions)] == [utc(MONDAYS[0]), utc(MONDAYS[2])]


async def test_series_delete_button_on_a_single_event_is_refused(ctx, deps, service, sessions):
    service.google_add(timed("a1", "2099-11-20T22:00"))
    await run_sync(deps, NOW)
    (row,) = rows(sessions)
    update = make_callback(ADMIN_ID, f"delser:{row.id}")
    await event_handlers.on_event_callback(update, ctx)
    assert "no se repite" in update.callback_query.edit_message_text.await_args.args[0]
    assert "a1" in service.store


async def test_series_delete_denied_to_non_admin(ctx, deps, service, sessions):
    with session_scope(sessions) as s:
        add_user(s, 222, Role.RECIPIENT, UserStatus.ACTIVE, "Juan")
    weekly(service, MONDAYS)
    await run_sync(deps, NOW)
    first = rows(sessions, kind="instance")[0]
    for tg_id in (222, 999):
        update = make_callback(tg_id, f"delser:{first.id}")
        await event_handlers.on_event_callback(update, ctx)
        update.callback_query.answer.assert_awaited_once_with("No autorizado.", show_alert=True)
    assert "s1" in service.store


async def test_pending_shows_a_series_as_one_line(ctx, deps, service, sessions):
    now = datetime.now(timezone.utc)
    base = (now + timedelta(days=1)).astimezone(timezone(timedelta(hours=-3)))
    starts = [(base + timedelta(days=i)).strftime("%Y-%m-%dT09:00") for i in range(5)]
    service.google_add(
        timed("s1", starts[0], "Revisar backups", recurrence=["RRULE:FREQ=DAILY"])
    )
    dates = [occurrence("s1", start) for start in starts]
    service.series["s1"] = dates
    service.google_add(timed("a1", starts[1].replace("T09:00", "T15:00"), "Reunión única"))
    # /pendientes lista con las repeticiones expandidas, como hace Google.
    listing = {None: {"items": [dates[0], service.store["a1"], *dates[1:]]}}
    original_list = service.list

    def list_(**kwargs):
        if kwargs.get("singleEvents") is True:
            service.calls.append(("events.list", kwargs))
            from tests.fakes import FakeRequest

            return FakeRequest({**service.meta, **listing[None]})
        return original_list(**kwargs)

    service.list = list_
    update = make_update(ADMIN_ID)
    await event_handlers.pending_command(update, ctx)
    call = update.effective_message.reply_text.await_args
    labels = [row[0].text for row in call.kwargs["reply_markup"].inline_keyboard]
    assert len(labels) == 2  # 5 fechas de la serie -> una sola linea
    assert labels[0].endswith("(serie)") and "Revisar backups" in labels[0]
    assert "Reunión única" in labels[1] and "(serie)" not in labels[1]
    assert all(len(label) <= 40 for label in labels)
    assert "se repiten" in call.args[0]
