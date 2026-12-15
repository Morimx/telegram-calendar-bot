import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from app.auth.google_service_account import SCOPES, read_service_account_info
from app.bot.formatting import format_agenda
from app.bot.handlers import agenda, common
from app.gcal.client import CalendarGateway
from app.gcal.errors import (
    CalendarAuthError,
    CalendarNotAllowed,
    CalendarNotConfigured,
    CalendarUnavailable,
)
from app.gcal.events import parse_event
from tests.conftest import ADMIN_ID, make_context, make_provider, make_update, reply_of
from tests.fakes import CAL_ID, FakeService, calendar_meta

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
START = datetime(2026, 11, 16, 3, 0, tzinfo=timezone.utc)
END = datetime(2026, 11, 23, 3, 0, tzinfo=timezone.utc)

TIMED = {
    "id": "ev1",
    "summary": "Renovar certificado SSL",
    "start": {"dateTime": "2026-11-17T15:00:00-03:00"},
    "end": {"dateTime": "2026-11-17T15:30:00-03:00"},
}
ALL_DAY = {
    "id": "ev2",
    "summary": "Vence licencia ESET",
    "start": {"date": "2026-11-25"},
    "end": {"date": "2026-11-26"},
}


# --- aislamiento del calendario ---


@pytest.mark.parametrize(
    "bad_id", ["", "   ", "primary", "PRIMARY", "usuario@gmail.com", "cualquiercosa"]
)
def test_gateway_rejects_missing_or_non_secondary_id(bad_id):
    with pytest.raises((CalendarNotConfigured, CalendarNotAllowed)):
        CalendarGateway(FakeService(), bad_id, TZ)


def test_verify_rejects_read_only_share():
    service = FakeService(meta=calendar_meta(accessRole="reader"))
    with pytest.raises(CalendarNotAllowed):
        CalendarGateway(service, CAL_ID, TZ).verify()


def test_verify_reports_name_and_role():
    info = CalendarGateway(FakeService(), CAL_ID, TZ).verify()
    assert (info.name, info.access_role) == ("Recordatorios", "writer")


def test_only_scope_is_events():
    assert SCOPES == ["https://www.googleapis.com/auth/calendar.events"]


def test_every_call_uses_only_the_configured_calendar():
    service = FakeService(
        pages={
            None: {"items": [TIMED], "nextPageToken": "p2"},
            "p2": {"items": [ALL_DAY]},
        }
    )
    gateway = CalendarGateway(service, CAL_ID, TZ)
    gateway.verify()
    events = gateway.list_events(START, END)

    assert [e.google_event_id for e in events] == ["ev1", "ev2"]
    assert len(service.calls) == 3  # verify + 2 paginas
    assert all(kwargs["calendarId"] == CAL_ID for _, kwargs in service.calls)


def test_gateway_methods_do_not_accept_a_calendar_id():
    gateway = CalendarGateway(FakeService(), CAL_ID, TZ)
    with pytest.raises(TypeError):
        gateway.list_events(START, END, calendarId="primary")


# --- lectura de eventos ---


def test_parse_timed_event_to_utc():
    event = parse_event(TIMED, TZ)
    assert event.start_utc == datetime(2026, 11, 17, 18, 0, tzinfo=timezone.utc)
    assert not event.all_day


def test_parse_all_day_event_anchors_to_local_midnight():
    event = parse_event(ALL_DAY, TZ)
    assert event.all_day
    assert event.start_utc.astimezone(TZ).date().isoformat() == "2026-11-25"


def test_cancelled_events_are_skipped_and_untitled_get_a_label():
    service = FakeService(
        pages={
            None: {
                "items": [
                    {**TIMED, "id": "x", "status": "cancelled"},
                    {"id": "y", "start": {"date": "2026-11-18"}, "end": {"date": "2026-11-19"}},
                ]
            }
        }
    )
    events = CalendarGateway(service, CAL_ID, TZ).list_events(START, END)
    assert [e.title for e in events] == ["(sin título)"]


def test_list_events_requires_aware_dates():
    with pytest.raises(ValueError):
        CalendarGateway(FakeService(), CAL_ID, TZ).list_events(
            datetime(2026, 1, 1), datetime(2026, 1, 2)
        )


def test_format_agenda_groups_by_day():
    text = format_agenda("Semana", [parse_event(TIMED, TZ), parse_event(ALL_DAY, TZ)], TZ)
    assert "Martes 17/11" in text and "• 15:00 — Renovar certificado SSL" in text
    assert "Miércoles 25/11" in text and "Todo el día — Vence licencia ESET" in text
    assert "No hay nada" in format_agenda("Hoy", [], TZ)


# --- clave de cuenta de servicio ---


def _write_key(path, **overrides):
    data = {
        "type": "service_account",
        "client_email": "bot@proyecto.iam.gserviceaccount.com",
        "private_key": "CLAVE-SECRETO-DE-PRUEBA",
    }
    data.update(overrides)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_key_file_ok(tmp_path):
    info = read_service_account_info(_write_key(tmp_path / "sa.json"))
    assert info["client_email"].endswith("gserviceaccount.com")


def test_key_file_missing(tmp_path):
    with pytest.raises(CalendarNotConfigured):
        read_service_account_info(tmp_path / "nope.json")


def test_key_file_invalid_never_leaks_content(tmp_path):
    cases = [
        _write_key(tmp_path / "a.json", type="authorized_user"),  # cliente OAuth
        _write_key(tmp_path / "b.json", private_key=""),
        _write_key(tmp_path / "c.json", client_email=""),
    ]
    broken = tmp_path / "d.json"
    broken.write_text("{no es json SECRETO", encoding="utf-8")
    for path in cases + [broken]:
        with pytest.raises(CalendarAuthError) as excinfo:
            read_service_account_info(path)
        assert "SECRETO" not in str(excinfo.value)


# --- provider y handlers ---


async def test_provider_maps_network_errors(settings):
    service = FakeService(meta=ConnectionError("sin red"))
    with pytest.raises(CalendarUnavailable):
        await make_provider(settings, service).run(lambda gw: gw.verify())


async def test_provider_recovers_after_reauthorization(settings):
    state = {"ready": False}

    def factory(s):
        if not state["ready"]:
            raise CalendarNotConfigured("Falta la clave.")
        return CalendarGateway(FakeService(), s.google_calendar_id, s.tz)

    provider = make_provider(settings, factory=factory)
    with pytest.raises(CalendarNotConfigured):
        await provider.run(lambda gw: gw.verify())
    state["ready"] = True
    assert (await provider.run(lambda gw: gw.verify())).name == "Recordatorios"


async def test_week_command_lists_events(settings, sessions):
    service = FakeService(pages={None: {"items": [TIMED]}})
    context = make_context(settings, sessions, calendar=make_provider(settings, service))
    update = make_update(ADMIN_ID)
    await agenda.week(update, context)
    assert "Renovar certificado SSL" in reply_of(update)


async def test_agenda_denied_to_stranger(settings, sessions):
    service = FakeService()
    context = make_context(settings, sessions, calendar=make_provider(settings, service))
    update = make_update(999)
    await agenda.today(update, context)
    update.effective_message.reply_text.assert_not_awaited()
    assert service.calls == []


async def test_agenda_reports_calendar_error(settings, sessions):
    service = FakeService(meta=calendar_meta(accessRole="reader"))
    context = make_context(settings, sessions, calendar=make_provider(settings, service))
    update = make_update(ADMIN_ID)
    await agenda.today(update, context)
    assert "No pude consultar" in reply_of(update)


async def test_status_shows_calendar_state(settings, sessions):
    ok = make_update(ADMIN_ID)
    await common.status_command(ok, make_context(settings, sessions))
    assert "Google Calendar: OK" in reply_of(ok)

    def missing(_settings):
        raise CalendarNotConfigured("Falta la clave.")

    bad = make_update(ADMIN_ID)
    await common.status_command(
        bad, make_context(settings, sessions, calendar=make_provider(settings, factory=missing))
    )
    assert "sin configurar" in reply_of(bad)
