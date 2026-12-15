from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.bot.handlers import events as handlers
from app.database.models import AuditLog, CalendarEvent, ConversationState, utcnow
from app.database.session import session_scope
from app.gcal.client import CalendarGateway
from app.gcal.errors import EventNotFound
from app.nlp.dates import DateParseError, parse_explicit_when
from app.services import conversation
from app.users.service import ensure_admin
from tests.conftest import (
    ADMIN_ID,
    edited_text,
    make_callback,
    make_context,
    make_provider,
    make_update,
    reply_of,
)
from tests.fakes import CAL_ID, FakeService

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
TODAY = date(2026, 11, 16)
STRANGER = 999


@pytest.fixture
def service():
    return FakeService()


@pytest.fixture
def ctx(settings, sessions, service):
    return make_context(settings, sessions, calendar=make_provider(settings, service))


async def create(ctx, text: str):
    ctx.args = text.split()
    update = make_update(ADMIN_ID)
    await handlers.new_command(update, ctx)
    return update


def only_event(service: FakeService) -> dict:
    assert len(service.store) == 1
    return next(iter(service.store.values()))


def mirror_rows(sessions) -> list[CalendarEvent]:
    with session_scope(sessions) as s:
        return list(s.scalars(select(CalendarEvent)))


def audit_actions(sessions) -> list[tuple[str, str]]:
    with session_scope(sessions) as s:
        return [(a.action, a.result) for a in s.scalars(select(AuditLog))]


# --- fechas explicitas ---


def test_parse_date_time_and_title():
    when, rest = parse_explicit_when("25/11 15:00 Renovar SSL", TODAY)
    assert (when.day, when.at, rest) == (date(2026, 11, 25), time(15, 0), "Renovar SSL")


def test_parse_all_day_and_relative_words():
    when, rest = parse_explicit_when("25/11 Vence licencia", TODAY)
    assert when.at is None and rest == "Vence licencia"
    assert parse_explicit_when("mañana 9:30 x", TODAY)[0].day == date(2026, 11, 17)
    assert parse_explicit_when("hoy", TODAY)[0].day == TODAY


def test_parse_date_without_year_rolls_to_next_year():
    assert parse_explicit_when("05/01 x", TODAY)[0].day == date(2027, 1, 5)
    assert parse_explicit_when("05/01/2026 x", TODAY)[0].day == date(2026, 1, 5)


def test_number_in_title_is_not_taken_as_time():
    when, rest = parse_explicit_when("25/11 3 reuniones", TODAY)
    assert when.at is None and rest == "3 reuniones"


@pytest.mark.parametrize("bad", ["", "viernes 10:00 x", "31/02 x", "25/11 25:00 x", "25/13 x"])
def test_parse_rejects_bad_input(bad):
    with pytest.raises(DateParseError):
        parse_explicit_when(bad, TODAY)


# --- crear ---


async def test_new_creates_timed_event_in_google_and_mirror(ctx, service, sessions):
    update = await create(ctx, "25/11/2099 15:00 Renovar certificado SSL")
    reply = reply_of(update)
    assert "Recordatorio creado" in reply and "Renovar certificado SSL" in reply
    assert "25/11/2099, 15:00" in reply and "Calendario: Recordatorios" in reply

    event = only_event(service)
    assert event["summary"] == "Renovar certificado SSL"
    assert event["start"] == {
        "dateTime": "2099-11-25T15:00:00-03:00",
        "timeZone": "America/Argentina/Buenos_Aires",
    }
    assert event["end"]["dateTime"] == "2099-11-25T15:30:00-03:00"
    assert all(kw["calendarId"] == CAL_ID for _, kw in service.calls)

    (row,) = mirror_rows(sessions)
    assert row.google_event_id == event["id"] and row.calendar_id == CAL_ID
    assert row.start_utc == datetime(2099, 11, 25, 18, 0, tzinfo=timezone.utc)
    assert ("event_create", "ok") in audit_actions(sessions)


async def test_new_creates_all_day_event(ctx, service):
    update = await create(ctx, "25/11/2099 Vence la licencia de ESET")
    assert "(todo el día)" in reply_of(update)
    event = only_event(service)
    assert event["start"] == {"date": "2099-11-25"}
    assert event["end"] == {"date": "2099-11-26"}


@pytest.mark.parametrize(
    "text, expected",
    [
        ("", "Usá: /nuevo"),
        ("pronto 10:00 Algo", "No entendí la fecha"),
        ("01/01/2020 10:00 Algo", "ya pasó"),
        ("25/11/2099 15:00", "Falta el título"),
        ("25/11/2099 15:00 " + "x" * 201, "muy largo"),
    ],
)
async def test_new_rejects_bad_input_without_touching_google(ctx, service, text, expected):
    update = await create(ctx, text)
    assert expected in reply_of(update)
    assert service.writes() == []


async def test_new_denied_to_stranger(ctx, service):
    ctx.args = "25/11/2099 15:00 Algo".split()
    update = make_update(STRANGER)
    await handlers.new_command(update, ctx)
    update.effective_message.reply_text.assert_not_awaited()
    assert service.calls == []


async def test_new_reports_google_failure_and_stores_nothing(settings, sessions):
    service = FakeService(meta=ConnectionError("sin red"))
    ctx = make_context(settings, sessions, calendar=make_provider(settings, service))
    update = await create(ctx, "25/11/2099 15:00 Algo")
    assert "No pude crear" in reply_of(update)
    assert mirror_rows(sessions) == []


def test_insert_is_idempotent_on_retry(service):
    gateway = CalendarGateway(service, CAL_ID, TZ)
    start = datetime(2099, 1, 1, 10, 0, tzinfo=TZ)
    end = start + timedelta(minutes=30)
    first = gateway.insert_event("abc123", "Uno", start, end, False)
    again = gateway.insert_event("abc123", "Uno", start, end, False)
    assert first.google_event_id == again.google_event_id
    assert len(service.store) == 1


# --- consultar ---


async def test_pending_lists_events_as_buttons(ctx, sessions):
    await create(ctx, "25/11/2099 15:00 Renovar SSL")
    # /pendientes mira 30 dias: se usa un evento cercano.
    await create(ctx, "mañana 10:00 Reunión")
    update = make_update(ADMIN_ID)
    await handlers.pending_command(update, ctx)
    markup = update.effective_message.reply_text.await_args.kwargs["reply_markup"]
    buttons = [row[0] for row in markup.inline_keyboard]
    near = {row.id for row in mirror_rows(sessions) if row.title == "Reunión"}
    assert {int(b.callback_data.split(":")[1]) for b in buttons} == near  # 2099 queda fuera
    assert all(len(b.callback_data.encode()) <= 64 for b in buttons)
    assert any("Reunión" in b.text for b in buttons)


async def test_pending_empty(ctx):
    update = make_update(ADMIN_ID)
    await handlers.pending_command(update, ctx)
    assert "No hay recordatorios" in reply_of(update)


async def test_card_shows_current_google_state(ctx, service, sessions):
    await create(ctx, "25/11/2099 15:00 Renovar SSL")
    (row,) = mirror_rows(sessions)
    only_event(service)["summary"] = "Cambiado en Google"  # cambio hecho por fuera
    update = make_callback(ADMIN_ID, f"ev:{row.id}")
    await handlers.on_event_callback(update, ctx)
    assert "Cambiado en Google" in edited_text(update)


# --- eliminar ---


async def test_delete_needs_confirmation(ctx, service, sessions):
    await create(ctx, "25/11/2099 15:00 Renovar SSL")
    (row,) = mirror_rows(sessions)

    ask = make_callback(ADMIN_ID, f"del:{row.id}")
    await handlers.on_event_callback(ask, ctx)
    assert "¿Eliminar este recordatorio?" in edited_text(ask)
    assert len(service.store) == 1  # todavia no se borro nada
    assert "events.delete" not in service.writes()

    confirm = make_callback(ADMIN_ID, f"delok:{row.id}")
    await handlers.on_event_callback(confirm, ctx)
    assert "Eliminado: Renovar SSL" in edited_text(confirm)
    assert service.store == {}
    assert mirror_rows(sessions)[0].status == "cancelled"
    assert ("event_delete", "ok") in audit_actions(sessions)


async def test_delete_twice_is_harmless(ctx, service, sessions):
    await create(ctx, "25/11/2099 15:00 Renovar SSL")
    (row,) = mirror_rows(sessions)
    await handlers.on_event_callback(make_callback(ADMIN_ID, f"delok:{row.id}"), ctx)
    again = make_callback(ADMIN_ID, f"delok:{row.id}")
    await handlers.on_event_callback(again, ctx)
    assert "ya no existe" in edited_text(again)


async def test_callbacks_denied_to_stranger(ctx, service, sessions):
    await create(ctx, "25/11/2099 15:00 Renovar SSL")
    (row,) = mirror_rows(sessions)
    update = make_callback(STRANGER, f"delok:{row.id}")
    await handlers.on_event_callback(update, ctx)
    update.callback_query.answer.assert_awaited_once_with("No autorizado.", show_alert=True)
    assert len(service.store) == 1


@pytest.mark.parametrize("data", ["delok:abc", "delok:", "zz:1", "delok:1;drop", "ev:99999"])
async def test_malformed_or_unknown_callbacks_change_nothing(ctx, service, sessions, data):
    await create(ctx, "25/11/2099 15:00 Renovar SSL")
    await handlers.on_event_callback(make_callback(ADMIN_ID, data), ctx)
    assert len(service.store) == 1
    assert mirror_rows(sessions)[0].status == "confirmed"


async def test_event_from_another_calendar_is_never_touched(ctx, service, sessions):
    with session_scope(sessions) as s:
        foreign = CalendarEvent(
            calendar_id="otro@group.calendar.google.com",
            google_event_id="x1",
            kind="single",
            start_utc=utcnow(),
            end_utc=utcnow(),
            all_day=False,
            title="Ajeno",
            status="confirmed",
        )
        s.add(foreign)
        s.flush()
        foreign_id = foreign.id
    update = make_callback(ADMIN_ID, f"delok:{foreign_id}")
    await handlers.on_event_callback(update, ctx)
    assert "ya no existe" in edited_text(update)
    assert service.writes() == []


async def test_event_deleted_in_google_is_detected(ctx, service, sessions):
    await create(ctx, "25/11/2099 15:00 Renovar SSL")
    (row,) = mirror_rows(sessions)
    service.store.clear()  # borrado desde Google Calendar
    update = make_callback(ADMIN_ID, f"ev:{row.id}")
    await handlers.on_event_callback(update, ctx)
    assert "ya no existe" in edited_text(update)
    assert mirror_rows(sessions)[0].status == "cancelled"


# --- modificar ---


async def ask_change(ctx, action: str, event_id: int):
    update = make_callback(ADMIN_ID, f"{action}:{event_id}")
    await handlers.on_event_callback(update, ctx)
    return update


async def say(ctx, text: str):
    update = make_update(ADMIN_ID, text=text)
    await handlers.on_text(update, ctx)
    return update


def states(sessions) -> list[ConversationState]:
    with session_scope(sessions) as s:
        return list(s.scalars(select(ConversationState)))


async def test_reschedule_keeps_duration(ctx, service, sessions):
    await create(ctx, "25/11/2099 15:00 Renovar SSL")
    (row,) = mirror_rows(sessions)
    only_event(service)["end"]["dateTime"] = "2099-11-25T17:00:00-03:00"  # dura 2 h

    ask = await ask_change(ctx, "mv", row.id)
    assert "Enviá la nueva fecha" in reply_of(ask)
    assert states(sessions)[0].kind == conversation.AWAIT_DATETIME

    done = await say(ctx, "26/11/2099 16:00")
    assert "Recordatorio actualizado" in reply_of(done) and "26/11/2099, 16:00" in reply_of(done)
    event = only_event(service)
    assert event["start"]["dateTime"] == "2099-11-26T16:00:00-03:00"
    assert event["end"]["dateTime"] == "2099-11-26T18:00:00-03:00"
    assert states(sessions) == []
    assert mirror_rows(sessions)[0].start_utc == datetime(2099, 11, 26, 19, 0, tzinfo=timezone.utc)
    assert ("event_reschedule", "ok") in audit_actions(sessions)


async def test_reschedule_timed_to_all_day_clears_time(ctx, service, sessions):
    await create(ctx, "25/11/2099 15:00 Renovar SSL")
    (row,) = mirror_rows(sessions)
    await ask_change(ctx, "mv", row.id)
    await say(ctx, "27/11/2099")
    event = only_event(service)
    assert event["start"] == {"date": "2099-11-27"}
    assert event["end"] == {"date": "2099-11-28"}


async def test_reschedule_bad_input_keeps_waiting_and_cancel_clears(ctx, service, sessions):
    await create(ctx, "25/11/2099 15:00 Renovar SSL")
    (row,) = mirror_rows(sessions)
    await ask_change(ctx, "mv", row.id)

    for bad in ["no sé", "01/01/2020 10:00", "26/11/2099 16:00 y algo más"]:
        assert "Probá de nuevo" in reply_of(await say(ctx, bad))
        assert len(states(sessions)) == 1
    assert only_event(service)["start"]["dateTime"] == "2099-11-25T15:00:00-03:00"

    assert "no cambié nada" in reply_of(await say(ctx, "cancelar"))
    assert states(sessions) == []


async def test_rename(ctx, service, sessions):
    await create(ctx, "25/11/2099 15:00 Renovar SSL")
    (row,) = mirror_rows(sessions)
    await ask_change(ctx, "rn", row.id)
    done = await say(ctx, "Renovar certificado wildcard")
    assert "Renovar certificado wildcard" in reply_of(done)
    assert only_event(service)["summary"] == "Renovar certificado wildcard"
    assert only_event(service)["start"]["dateTime"] == "2099-11-25T15:00:00-03:00"
    assert states(sessions) == []


async def test_change_on_event_deleted_meanwhile(ctx, service, sessions):
    await create(ctx, "25/11/2099 15:00 Renovar SSL")
    (row,) = mirror_rows(sessions)
    await ask_change(ctx, "mv", row.id)
    service.store.clear()
    assert "ya no existe" in reply_of(await say(ctx, "26/11/2099 16:00"))
    assert states(sessions) == []


async def test_text_that_is_not_understood_gets_help_and_changes_nothing(ctx, service):
    assert "No entendí" in reply_of(await say(ctx, "hola"))
    assert service.writes() == []


def test_conversation_state_expires(sessions):
    with session_scope(sessions) as s:
        user_id = ensure_admin(s, ADMIN_ID, 1, "Ana", "Ana").id
        conversation.set_state(s, user_id, conversation.AWAIT_TITLE)
    later = utcnow() + conversation.TTL + timedelta(seconds=1)
    with session_scope(sessions) as s:
        assert conversation.get_state(s, user_id) is not None
        assert conversation.get_state(s, user_id, now=later) is None
    assert states(sessions) == []


def test_gateway_reports_missing_event(service):
    gateway = CalendarGateway(service, CAL_ID, TZ)
    with pytest.raises(EventNotFound):
        gateway.get_event("nope")
    with pytest.raises(EventNotFound):
        gateway.delete_event("nope")
